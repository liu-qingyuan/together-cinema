"""Opt-in: python -m scripts.admin_smoke [--output evidence.json].

Uses Chrome/Playwright against a loopback-only app on a temporary data directory.
In Chinese and in English: the setup wizard with the logged setup code (skipping its subtitle
search and voice steps), sign-out, a wrong password, sign-in, and a forgotten password replaced
with a new code; signed in, the read-only deployment status (#79), with no secret on the page,
and the disk reserve edited in GiB (refused, saved over `.env`, restored).
Then (#78) the wizard filling in and testing subtitle search against the local OpenSubtitles fake
and voice, and a room finding the search in subtitle matching (needs ffmpeg).
"""
import argparse
import asyncio
import json
import logging
import os
import re
import subprocess
import tempfile
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from cinema.server import create_app
from tests import fake_opensubtitles
from tests.fake_opensubtitles import FakeOpenSubtitles, result

COPY = {
    'zh-CN': {'wizard': '设置向导', 'login': '管理员登录', 'reset': '设置新密码', 'signed_in': '管理员已登录',
              'wrong_code': '设置码无效', 'short': '至少 8 位', 'mismatch': '不一致', 'wrong_password': '密码错误',
              'subtitles_step': '第 3 步：字幕搜索（可跳过）', 'voice_step': '第 4 步：语音（可跳过）',
              'status': '部署状态', 'off': '未启用', 'on': '已启用', 'network_off': '未启用（解析服务未运行）',
              'converter': '内存 384m，CPU 0.25 核', 'https_how': './install.sh --domain <域名>',
              'converter_how': '在服务器上运行 ./install.sh --converter，回车保留当前值', 'env': '当前值来自 .env', 'web': '当前值由网页保存',
              'saved': '已保存，立即生效。', 'restored': '已恢复为 .env 默认。', 'reserve_invalid': '0～1024 之间的数字（GiB）'},
    'en': {'wizard': 'Setup wizard', 'login': 'Administrator sign-in', 'reset': 'Set a new password',
           'signed_in': 'Signed in as administrator', 'wrong_code': 'setup code is invalid',
           'short': 'at least 8 characters', 'mismatch': 'do not match', 'wrong_password': 'Wrong password',
           'subtitles_step': 'Step 3: Subtitle search (optional)', 'voice_step': 'Step 4: Voice (optional)',
           'status': 'Deployment status', 'off': 'Off', 'on': 'On', 'network_off': 'Off (the extractor is not running)',
           'converter': 'Memory 384m, 0.25 CPU', 'https_how': './install.sh --domain <domain>',
           'converter_how': 'run ./install.sh --converter on the server and press Enter to keep a value', 'env': 'From .env', 'web': 'Saved on this page',
           'saved': 'Saved. It takes effect now.', 'restored': 'Restored the .env default.',
           'reserve_invalid': 'a number of GiB from 0 to 1024'},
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
    await expect(page.locator('#statusConverter')).to_have_text(text['converter'])
    await expect(page.locator('#deployStatus')).to_contain_text(text['https_how'])
    await expect(page.locator('#deployStatus')).to_contain_text(text['converter_how'])
    await expect(page.locator('#deployStatus')).not_to_contain_text('RESERVE_BYTES')  # editable now, not status
    for command in ['./install.sh --network', './install.sh --danmaku', 'docs/deployment.md',
                    'CONVERTER_MEMORY', 'CONVERTER_CPUS']:
        await expect(page.locator('#deployStatus')).to_contain_text(command)
    html = await page.content()
    for secret in [DANMU_TOKEN, 'danmu:9321', 'admin-smoke-synthetic-secret']:
        assert secret not in html, secret


async def edit_reserve(page, text, screenshot=None):
    """The disk reserve in GiB: `.env`'s 3 GiB, refused text, 0.5 GiB saved over it, then restored."""
    source, status = page.locator('#reserveSize + .source span'), page.locator('#reserveStatus')
    reset = page.locator('#reserveSize + .source button')
    await expect(page.locator('#reserveSize')).to_have_value('3')
    await expect(source).to_have_text(text['env'])
    await expect(reset).to_be_hidden()
    for typed in ['abc', '-1', '2000']:
        await page.fill('#reserveSize', typed)
        await page.click('#reserveForm [data-save]')
        await expect(status).to_contain_text(text['reserve_invalid'])
    await page.fill('#reserveSize', '0.5')
    await page.click('#reserveForm [data-save]')
    await expect(status).to_have_text(text['saved'])
    await expect(source).to_have_text(text['web'])
    await expect(page.locator('#reserveSize')).to_have_value('0.5')
    saved = await page.evaluate("fetch('/api/admin/settings').then(r => r.json()).then(s => s.reserve_bytes)")
    assert saved == {'value': str(1024**3 // 2), 'source': 'web'}, saved
    if screenshot:
        await page.screenshot(path=str(screenshot), full_page=True)
    await reset.click()
    await expect(status).to_have_text(text['restored'])
    await expect(page.locator('#reserveSize')).to_have_value('3')
    await expect(source).to_have_text(text['env'])
    return saved


class Codes(logging.Handler):
    """The setup codes the app writes to its log, as `docker compose logs watch` would show."""

    def __init__(self):
        super().__init__()
        self.codes = []

    def emit(self, record):
        self.codes += re.findall(r'setup code: (\S+)', record.getMessage())


async def walk(browser, language, errors, screenshot=None):
    log, codes = logging.getLogger('cinema'), Codes()
    log.addHandler(codes)
    log.setLevel(logging.INFO)
    text = COPY[language]
    with tempfile.TemporaryDirectory(prefix='cinema-admin-') as directory:
        # Kept for the server's whole life: site settings read their `.env` defaults on every use.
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
                # #78: the wizard's subtitle search and voice steps can both be skipped.
                await expect(page.locator('#subtitlesForm .wizard-only')).to_have_text(text['subtitles_step'])
                await expect(page.locator('#voiceForm')).to_be_hidden()
                await expect(page.locator('#deployStatus')).to_be_hidden()
                await page.click('#wizardSkip')
                await expect(page.locator('#voiceForm .wizard-only')).to_have_text(text['voice_step'])
                await expect(page.locator('#subtitlesForm')).to_be_hidden()
                await page.click('#wizardSkip')
                await expect(page.locator('#settingsView h2')).to_have_text(text['signed_in'])
                await expect(page.locator('#subtitlesForm')).to_be_visible()
                await expect(page.locator('#voiceForm')).to_be_visible()
                await expect(page.locator('#wizardSkip')).to_be_hidden()
                await check_status(page, text)
                saved = await edit_reserve(page, text, screenshot if language == 'zh-CN' else None)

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
            'wizard_subtitle_and_voice_steps_skipped': True,
            'sign_out_wrong_password_sign_in': 'passed', 'forgot_keeps_old_password_until_new_code': 'passed',
            'deployment_status_read_only_without_secrets': 'passed',
            'reserve_saved_then_restored': saved}


async def subtitle_search(browser, errors):
    """#78 (S2): from the logged setup code through the wizard, fill in and test OpenSubtitles (the
    local fake), refuse a malformed TURN address, save, then find the search in a room's subtitle
    matching, with no restart."""
    log, codes = logging.getLogger('cinema'), Codes()
    log.addHandler(codes)
    log.setLevel(logging.INFO)
    fake = FakeOpenSubtitles()
    fake.by_query = {'film': [result(7801, 'Film.2026.WEB', 'en', text='Hello from OpenSubtitles')]}
    with tempfile.TemporaryDirectory(prefix='cinema-admin-subtitles-') as directory:
        async with TestServer(fake.app, host='127.0.0.1') as fake_server:
            # `.env` names only the service's address: subtitle search is off until the wizard.
            with mock.patch.dict(os.environ, {'OPENSUBTITLES_API_URL': fake.base_url(fake_server)}):
                app = create_app(Path(directory), 'admin-smoke-synthetic-secret', secure=False)
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=10', '-t', '10',
                            '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                            str(Path(directory) / 'media' / 'Film.mp4')], check=True, capture_output=True)
            async with TestServer(app, host='127.0.0.1') as server:
                context = await browser.new_context(locale='zh-CN')
                await context.add_init_script("localStorage.setItem('watchLanguage', 'zh-CN')")
                page = await context.new_page()
                page.on('pageerror', lambda error: errors.append(str(error)))
                await page.goto(str(server.make_url('/admin')))
                await page.fill('#setupCode', codes.codes[0])
                await page.fill('#setupPassword', 'first-password')
                await page.fill('#setupConfirm', 'first-password')
                await page.click('#setupSubmit')
                await expect(page.locator('#subtitlesForm')).to_be_visible()
                await expect(page.locator('#subtitlesUsername + .source span')).to_have_text('未设置')
                await page.fill('#subtitlesApiKey', fake_opensubtitles.API_KEY)
                await page.fill('#subtitlesUsername', fake_opensubtitles.USERNAME)
                await page.fill('#subtitlesPassword', 'not-the-password')
                await page.click('#subtitlesTest')
                await expect(page.locator('#subtitlesStatus')).to_contain_text('invalid username/password')
                await page.fill('#subtitlesPassword', fake_opensubtitles.PASSWORD)
                await page.click('#subtitlesTest')
                await expect(page.locator('#subtitlesStatus')).to_have_text('登录成功，今日剩余 20 次。测试不会保存。')
                tested = await page.locator('#subtitlesStatus').inner_text()
                await page.click('#subtitlesForm [data-save]')
                await expect(page.locator('#voiceForm')).to_be_visible()
                await page.fill('#voiceUrls', 'https://turn.example.org')
                await page.fill('#voiceSecret', 'admin-smoke-turn-secret')
                await page.click('#voiceForm [data-save]')
                await expect(page.locator('#voiceStatus')).to_contain_text('https://turn.example.org')
                refused = await page.locator('#voiceStatus').inner_text()
                await page.fill('#voiceUrls', 'turn:turn.example.org:3478?transport=udp')
                await page.click('#voiceForm [data-save]')
                await expect(page.locator('#settingsView h2')).to_have_text('管理员已登录')
                await expect(page.locator('#subtitlesPassword + .source span')).to_have_text('已设置（网页保存）')
                await expect(page.locator('#subtitlesPassword')).to_have_value('')
                await expect(page.locator('#voiceUrls + .source span')).to_have_text('当前值由网页保存')
                assert '/download' not in [path for path, _, _ in fake.requests]

                await page.goto(str(server.make_url('/?room=ADM1')))
                await expect(page.locator('#connection')).to_contain_text('在线')
                await page.get_by_role('tab', name='片库', exact=True).click()
                await page.locator('#subtitleMatch summary').click()
                await page.locator('#library').get_by_role('button', name=re.compile('Film')).click()
                await expect(page.locator('#subtitleSearchPanel')).to_be_visible()
                await expect(page.locator('#subtitleQuota')).to_have_text('今日剩余下载次数：20')
                await page.fill('#subtitleKeyword', 'Film')
                await page.click('#subtitleSearchButton')
                await expect(page.locator('#subtitleResults button')).to_contain_text('Film.2026.WEB')
                voice = await page.evaluate("fetch('/api/voice-config').then(r => r.json())")
                assert voice['enabled'] and voice['iceServers'][0]['urls'] == ['turn:turn.example.org:3478?transport=udp']
                await context.close()
    log.removeHandler(codes)
    return {'test_refused_then_signed_in': tested, 'malformed_turn_refused': refused,
            'room_search_after_save': 'Film.2026.WEB', 'voice_config_after_save': voice['iceServers'][0]['urls'],
            'downloads_during_setup': 0}


async def run(args):
    errors = []
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel='chrome')
        try:
            result = {language: await walk(browser, language, errors, args.screenshot) for language in COPY}
            result['subtitle_search_and_voice'] = await subtitle_search(browser, errors)
        finally:
            await browser.close()
    assert not errors, errors
    result['browser_errors'] = errors
    result['not_verified'] = ['docker compose logs output', 'install.sh against real Docker', 'HTTPS deployment',
                              'the real OpenSubtitles service', 'a real TURN server']
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--screenshot', type=Path, help='save the signed-in Chinese page with a saved reserve')
    asyncio.run(run(parser.parse_args()))
