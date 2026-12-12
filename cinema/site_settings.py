"""The site's one administrator, kept in `<DATA_DIR>/site-settings.json`.

A site is unclaimed until someone proves they can reach the server by entering the setup
code, which is only ever shown in the app log (and by install.sh, which reads it here
with `python -m cinema.site_settings`). "Forgot password" issues a new code without
unclaiming the site; the old password works until the new code sets another one.
The administrator is unrelated to room codes and `watch_session` (ADR 0005).
"""
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from pathlib import Path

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


if __name__ == '__main__':
    # install.sh: print the setup code while the site is unclaimed, nothing otherwise.
    settings = SiteSettings(os.environ.get('DATA_DIR', '/data'), '')
    if not settings.claimed and settings.setup_code:
        print(settings.setup_code)
