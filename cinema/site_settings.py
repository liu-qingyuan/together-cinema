"""The site's one administrator, kept in `<DATA_DIR>/site-settings.json`.

A site is unclaimed until someone proves they can reach the server by entering the setup
code, which is only ever shown in the app log (and by install.sh, which reads it here
with `python -m cinema.site_settings`). "Forgot password" issues a new code without
unclaiming the site; the old password works until the new code sets another one.
The administrator is unrelated to room codes and `watch_session` (ADR 0005).

The same file keeps the subtitle search, voice and disk reserve settings saved at /admin;
`SettingsResolver` answers each one from there, else from the environment (`.env`), with its source.
The converter, a separate process sharing `/data`, reads the disk reserve from this file per job.
"""
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from pathlib import Path
from typing import NamedTuple

log = logging.getLogger(__name__)
SESSION_SECONDS = 7 * 86400
MIN_PASSWORD = 8
CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'  # no 0/O or 1/I to misread from a log


class Rejected(ValueError):
    """A setup the owner must correct; `code` is the X-Cinema-Error identifier."""

    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


def comparable(code):
    """A setup code as typed or as stored, ignoring case, spaces and dashes."""
    return ''.join(code.split()).replace('-', '').upper().encode()


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1).hex()


class SiteSettings:
    def __init__(self, data_dir, secret):
        """`secret` (WATCH_PASSWORD) and the password hash together sign admin sessions,
        so a new password ends every older session."""
        self.path = Path(data_dir) / 'site-settings.json'
        self.secret = secret
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {}

    @property
    def claimed(self):
        return 'password' in self.data

    @property
    def setup_code(self):
        return self.data.get('setup_code')

    def announce(self):
        """At startup: give an unclaimed site a setup code, and log any pending code again."""
        if not self.claimed and not self.setup_code:
            self.new_setup_code()
        elif self.setup_code:
            self.log_code()

    def new_setup_code(self):
        """Replace the setup code (first claim or forgotten password) and log it."""
        self.data['setup_code'] = '-'.join(
            ''.join(secrets.choice(CODE_ALPHABET) for _ in range(4)) for _ in range(3))
        self.save()
        self.log_code()

    def log_code(self):
        log.info('Site settings setup code: %s (one-time; enter it at /admin)', self.setup_code)

    def claim(self, code, password):
        """Set the administrator password with the current setup code, which is then used up."""
        if (not isinstance(code, str) or not self.setup_code or
                not hmac.compare_digest(comparable(code), comparable(self.setup_code))):
            raise Rejected('setup_code_invalid', '设置码无效')
        if not isinstance(password, str) or len(password) < MIN_PASSWORD:
            raise Rejected('admin_password_short', '管理员密码至少 8 位')
        salt = secrets.token_bytes(16)
        self.data['password'] = {'salt': salt.hex(), 'scrypt': password_hash(password, salt)}
        del self.data['setup_code']
        self.save()

    def verify(self, password):
        stored = self.data.get('password')
        return bool(stored) and isinstance(password, str) and hmac.compare_digest(
            password_hash(password, bytes.fromhex(stored['salt'])).encode(), stored['scrypt'].encode())

    def session(self):
        """A new admin session cookie value, valid for `SESSION_SECONDS`."""
        expiry = str(int(time.time()) + SESSION_SECONDS)
        return expiry + '.' + self.sign(expiry)

    def valid_session(self, token):
        expiry, _, mac = token.partition('.')
        return (self.claimed and expiry.isascii() and expiry.isdigit() and int(expiry) > time.time() and
                hmac.compare_digest(mac.encode(), self.sign(expiry).encode()))

    def sign(self, expiry):
        key = hashlib.sha256(
            ('admin-session:' + self.secret + ':' + self.data['password']['scrypt']).encode()).digest()
        return hmac.new(key, expiry.encode(), hashlib.sha256).hexdigest()

    def save(self):
        temporary = self.path.with_name(self.path.name + '.tmp')
        with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as file:
            json.dump(self.data, file)
        os.replace(temporary, self.path)


# The settings the administrator can change at /admin, each defaulting to its environment variable.
ENVIRONMENT = {'opensubtitles_api_key': 'OPENSUBTITLES_API_KEY', 'opensubtitles_username': 'OPENSUBTITLES_USERNAME',
               'opensubtitles_password': 'OPENSUBTITLES_PASSWORD',
               'turn_urls': 'WATCH_TURN_URLS', 'turn_secret': 'WATCH_TURN_SECRET', 'reserve_bytes': 'RESERVE_BYTES'}
# Used when the environment leaves a setting out (Compose always passes RESERVE_BYTES).
DEFAULTS = {'reserve_bytes': str(2 * 1024**3)}
MAX_RESERVE = 1024 * 1024**3  # 1 TiB
# Never answered in plain text; saving one blank keeps it.
SECRETS = {'opensubtitles_api_key', 'opensubtitles_password', 'turn_secret'}
MAX_VALUE = 500
TURN_URL = re.compile(r'(turns?|stuns?):(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+)(:(\d{1,5}))?(\?transport=(udp|tcp))?')


def reserve_text(text):
    """Free disk space to keep, in whole bytes from 0 to MAX_RESERVE (the page converts GiB)."""
    if not (text.isascii() and text.isdigit()) or int(text) > MAX_RESERVE:
        raise Rejected('reserve_invalid', '磁盘预留须为 0～1024 GiB')
    return str(int(text))


class Setting(NamedTuple):
    value: str
    source: str  # 'env' (.env, through Compose) or 'web' (saved at /admin)


def turn_urls(text):
    """TURN / STUN addresses, comma separated, tidied; Rejected naming the first malformed one."""
    urls = [url.strip() for url in text.split(',') if url.strip()]
    for url in urls:
        match = TURN_URL.fullmatch(url)
        if not match or match[4] and not 0 < int(match[4]) < 65536:
            raise Rejected('turn_urls_invalid', url)  # the page explains the format and shows the address
    return ','.join(urls)


class SettingsResolver:
    """The settings of ENVIRONMENT: a value saved at /admin wins over the environment's, and
    resetting it returns to the environment. Users resolve a value on every use (or reconfigure
    after `save` / `reset`), so a change applies without a restart."""

    def __init__(self, store, environ):
        self.store, self.environ = store, environ

    def resolve(self, name):
        saved = self.store.data.get('values', {})
        if name in saved:
            return Setting(saved[name], 'web')
        return Setting(self.environ.get(ENVIRONMENT[name]) or DEFAULTS.get(name, ''), 'env')

    def reserve(self):
        """The disk reserve in effect, in bytes."""
        return int(self.resolve('reserve_bytes').value)

    def save(self, values):
        """Saves `{name: text}` at once, after checking every one. A blank secret keeps its value, and
        a value equal to the one in effect is not saved again (an `.env` value stays `env`)."""
        if not values.keys() <= ENVIRONMENT.keys() or not all(
                isinstance(value, str) and len(value) <= MAX_VALUE for value in values.values()):
            raise Rejected('setting_invalid', '无效设置')
        if 'turn_urls' in values:
            values = {**values, 'turn_urls': turn_urls(values['turn_urls'])}
        if 'reserve_bytes' in values:
            values = {**values, 'reserve_bytes': reserve_text(values['reserve_bytes'])}
        saved = self.store.data.setdefault('values', {})
        for name, value in values.items():
            if not (name in SECRETS and value == '') and value != self.resolve(name).value:
                saved[name] = value
        self.store.save()

    def reset(self, name):
        """Back to the environment's value (`.env` default)."""
        self.store.data.get('values', {}).pop(name, None)
        self.store.save()

    def shown(self):
        """Every setting as /admin shows it: its source, and its value unless it is a secret."""
        shown = {}
        for name in ENVIRONMENT:
            value, source = self.resolve(name)
            shown[name] = {'set': bool(value), 'source': source} if name in SECRETS else {'value': value, 'source': source}
        return shown


def reserve(data_dir, environ):
    """The disk reserve in effect, read afresh from `<data_dir>/site-settings.json`: for the
    converter, which shares the data volume but not the app's memory."""
    return SettingsResolver(SiteSettings(data_dir, ''), environ).reserve()


if __name__ == '__main__':
    # install.sh: print the setup code while the site is unclaimed, nothing otherwise.
    settings = SiteSettings(os.environ.get('DATA_DIR', '/data'), '')
    if not settings.claimed and settings.setup_code:
        print(settings.setup_code)
