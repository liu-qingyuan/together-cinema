"""Opt-in: python -m scripts.admin_smoke [--output evidence.json].

Uses Chrome/Playwright against a loopback-only app on a temporary data directory.
In Chinese and in English: the setup wizard with the logged setup code, sign-out,
a wrong password, sign-in, and a forgotten password replaced with a new code; signed in,
the read-only deployment status, with no secret on the page.
"""
import argparse
import asyncio
import json
import logging
import os
import re
import tempfile
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from cinema.server import create_app

COPY = {
    'zh-CN': {'wizard': '设置向导', 'login': '管理员登录', 'reset': '设置新密码', 'signed_in': '管理员已登录',
              'wrong_code': '设置码无效', 'short': '至少 8 位', 'mismatch': '不一致', 'wrong_password': '密码错误',
              'status': '部署状态', 'off': '未启用', 'on': '已启用', 'network_off': '未启用（解析服务未运行）',
              'reserve': '3 GiB', 'converter': '内存 384m，CPU 0.25 核', 'https_how': './install.sh --domain <域名>'},
    'en': {'wizard': 'Setup wizard', 'login': 'Administrator sign-in', 'reset': 'Set a new password',
           'signed_in': 'Signed in as administrator', 'wrong_code': 'setup code is invalid',
           'short': 'at least 8 characters', 'mismatch': 'do not match', 'wrong_password': 'Wrong password',
           'status': 'Deployment status', 'off': 'Off', 'on': 'On', 'network_off': 'Off (the extractor is not running)',
           'reserve': '3 GiB', 'converter': 'Memory 384m, 0.25 CPU', 'https_how': './install.sh --domain <domain>'},
}

DANMU_TOKEN = 'd' * 64
# Deployment settings as Compose would pass them: external danmaku on (a token-bearing address),
# no extractor running, a 3 GiB reserve and the default conversion limits.
DEPLOYMENT = {'WATCH_EXTRACTOR_URL': 'http://127.0.0.1:1', 'WATCH_DANMU_API_URL': 'http://danmu:9321/' + DANMU_TOKEN,
              'RESERVE_BYTES': str(3 * 1024**3), 'CONVERTER_MEMORY': '384m', 'CONVERTER_CPUS': '0.25'}


async def check_status(page, text):
    """The read-only deployment status, its server commands, and no secret anywhere on the page."""
    await expect(page.locator('#deployStatus h3')).to_have_text(text['status'])
    await expect(page.locator('#statusHttps')).to_have_text(text['off'])
    await expect(page.locator('#statusNetwork')).to_have_text(text['network_off'])
    await expect(page.locator('#statusDanmaku')).to_have_text(text['on'])
    await expect(page.locator('#statusReserve')).to_have_text(text['reserve'])
    await expect(page.locator('#statusConverter')).to_have_text(text['converter'])
    await expect(page.locator('#deployStatus')).to_contain_text(text['https_how'])
    for command in ['./install.sh --network', './install.sh --danmaku', 'docs/deployment.md', 'RESERVE_BYTES',
                    'CONVERTER_MEMORY', 'CONVERTER_CPUS']:
        await expect(page.locator('#deployStatus')).to_contain_text(command)
    html = await page.content()
    for secret in [DANMU_TOKEN, 'danmu:9321', 'admin-smoke-synthetic-secret']:
        assert secret not in html, secret


class Codes(logging.Handler):
    """The setup codes the app writes to its log, as `docker compose logs watch` would show."""

    def __init__(self):
        super().__init__()
        self.codes = []

    def emit(self, record):
        self.codes += re.findall(r'setup code: (\S+)', record.getMessage())


async def walk(browser, language, errors):
    log, codes = logging.getLogger('cinema'), Codes()
    log.addHandler(codes)
    log.setLevel(logging.INFO)
    text = COPY[language]
    with tempfile.TemporaryDirectory(prefix='cinema-admin-') as directory:
        with mock.patch.dict(os.environ, DEPLOYMENT):
            app = create_app(Path(directory), 'admin-smoke-synthetic-secret', secure=False)
        async with TestServer(app, host='127.0.0.1') as server:
            context = await browser.new_context(locale=language)
            await context.add_init_script(f"localStorage.setItem('watchLanguage', '{language}')")
            page = await context.new_page()
            page.on('pageerror', lambda error: errors.append(str(error)))
            await page.goto(str(server.make_url('/admin')))
            await expect(page.locator('#setupView h2')).to_have_text(text['wizard'])
            assert await page.evaluate('document.documentElement.lang') == language

            async def setup(code, password, confirm=None):
                await page.fill('#setupCode', code)
                await page.fill('#setupPassword', password)
                await page.fill('#setupConfirm', confirm or password)
                await page.click('#setupSubmit')

            await setup('ZZZZ-ZZZZ-ZZZZ', 'first-password')
            await expect(page.locator('#setupError')).to_contain_text(text['wrong_code'])
            await setup(codes.codes[0], 'first-password', 'other-password')
            await expect(page.locator('#setupError')).to_contain_text(text['mismatch'])
            # Past the browser's own minlength check, the server still refuses a short password.
            await page.evaluate("document.querySelector('#setupForm').noValidate=true")
            await setup(codes.codes[0], 'short')
            await expect(page.locator('#setupError')).to_contain_text(text['short'])
            await setup(codes.codes[0].lower(), 'first-password')
            await expect(page.locator('#settingsView h2')).to_have_text(text['signed_in'])
            await check_status(page, text)

            await page.reload()
            await expect(page.locator('#settingsView')).to_be_visible()
            await page.click('#signOut')
            await expect(page.locator('#loginView h2')).to_have_text(text['login'])
            await page.reload()
            await expect(page.locator('#loginView')).to_be_visible()
            await page.fill('#loginPassword', 'wrong-password')
            await page.click('#loginSubmit')
            await expect(page.locator('#loginError')).to_contain_text(text['wrong_password'])
            await page.fill('#loginPassword', 'first-password')
            await page.click('#loginSubmit')
            await expect(page.locator('#settingsView')).to_be_visible()

            await page.click('#signOut')
            await page.click('#forgot')
            await expect(page.locator('#setupView h2')).to_have_text(text['reset'])
            assert len(codes.codes) == 2
            await page.click('#backToLogin')
            await page.fill('#loginPassword', 'first-password')  # still valid until the new code is used
            await page.click('#loginSubmit')
            await expect(page.locator('#settingsView')).to_be_visible()
            await page.click('#signOut')
            await page.click('#forgot')
            await setup(codes.codes[2], 'second-password')
            await expect(page.locator('#settingsView')).to_be_visible()
            await page.click('#signOut')
            await page.fill('#loginPassword', 'first-password')
            await page.click('#loginSubmit')
            await expect(page.locator('#loginError')).to_contain_text(text['wrong_password'])
            await page.fill('#loginPassword', 'second-password')
            await page.click('#loginSubmit')
            await expect(page.locator('#settingsView')).to_be_visible()
            other = 'en' if language == 'zh-CN' else 'zh-CN'
            await page.select_option('#interfaceLanguage', other)
            await expect(page.locator('#settingsView h2')).to_have_text(COPY[other]['signed_in'])
            await check_status(page, COPY[other])
            await context.close()
    log.removeHandler(codes)
    return {'wizard_wrong_code_mismatch_short': 'rejected', 'claimed_and_signed_in': True,
            'sign_out_wrong_password_sign_in': 'passed', 'forgot_keeps_old_password_until_new_code': 'passed',
            'deployment_status_read_only_without_secrets': 'passed'}


async def run(args):
    errors = []
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel='chrome')
        try:
            result = {language: await walk(browser, language, errors) for language in COPY}
        finally:
            await browser.close()
    assert not errors, errors
    result['browser_errors'] = errors
    result['not_verified'] = ['docker compose logs output', 'install.sh against real Docker', 'HTTPS deployment']
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    asyncio.run(run(parser.parse_args()))
