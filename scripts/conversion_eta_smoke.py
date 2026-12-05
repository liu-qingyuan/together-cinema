"""Opt-in: python -m scripts.conversion_eta_smoke [--artifacts DIR].

Requires optional Playwright + local Chrome. Starts a loopback-only app on a temporary data
directory seeded with synthetic conversion job records (one finished 720p transcode as speed
history, one running, two queued), so the real `/api/conversions` computes the estimates and
the browser renders the video-processing panel in Chinese and English. No converter runs;
`verified` rows are not covered because the watch commit loop settles them within a second.
"""
import argparse
import asyncio
import json
import tempfile
import time
from pathlib import Path

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
from cinema.conversion import write_job
from cinema.server import create_app

NOW = time.time()


def job(ident, name, kind, quality, status, created, **fields):
    return {'id': ident, 'name': name, 'kind': kind, 'quality': quality, 'status': status, 'progress': 0,
            'mode': None, 'media_duration': None, 'created_at': NOW - created, 'output': None, 'error': None,
            **fields}


JOBS = [
    # 100 s of film in 50 s: the 720p history speed is 2x; 1080p has no history.
    job('history', 'old.webm', 'universal', '720p', 'done', 900, mode='transcode', media_duration=100,
        started_at=NOW - 800, finished_at=NOW - 750, speed=2.0),
    # 600 s film, 40% done at 2x: 360 s of film left, about 3 minutes.
    job('running', '晚安.webm', 'universal', '720p', 'running', 300, mode='transcode', progress=40,
        media_duration=600, started_at=NOW - 120, speed=2.0),
    # An MKV upload is read only when it starts, so its own time is unknown.
    job('upload', '假期.mkv', 'upload', '720p', 'queued', 200),
    job('later', '星空.mp4', 'universal', '1080p', 'queued', 100, media_duration=300),
]
# Newest first, as the panel lists them.
EXPECTED = {
    'zh-CN': [['星空.mp4', '转为通用版本 · 1080p · 等待处理', '前面还有 2 个'],
              ['假期.mkv', '上传处理 · 等待处理', '前面还有 1 个，约 00:03:00 后开始'],
              ['晚安.webm', '转为通用版本 · 720p · 处理中', '40% · 预计剩余 00:03:00']],
    'en': [['星空.mp4', 'Universal version · 1080p · Queued', '2 ahead in the queue'],
           ['假期.mkv', 'Upload processing · Queued', '1 ahead in the queue, starts in about 00:03:00'],
           ['晚安.webm', 'Universal version · 720p · Processing', '40% · About 00:03:00 left']],
}


async def panel(browser, server, language, errors, artifacts):
    context = await browser.new_context(locale=language)
    await context.add_init_script(f"localStorage.setItem('watchLanguage', {json.dumps(language)})")
    page = await context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))
    await page.goto(str(server.make_url('/?room=ETA26')))
    await page.locator('[role=tab][aria-controls=tab-library]').click()
    rows = page.locator('#conversions .conversion-job')
    await expect(rows).to_have_count(3)
    texts = [await row.locator(':scope > :is(.conversion-name, small)').all_inner_texts()
             for row in await rows.all()]
    assert texts == EXPECTED[language], texts
    assert await rows.evaluate_all('rows => rows.every(row => !row.hasAttribute("style") &&'
                                   ' [...row.querySelectorAll("*")].every(el => !el.hasAttribute("style")))')
    assert await rows.last.locator('progress').evaluate('bar => bar.value') == 40
    radius = await rows.first.evaluate('row => getComputedStyle(row).borderRadius')
    assert radius == '17px', radius  # --inset-radius
    if artifacts:
        artifacts.mkdir(parents=True, exist_ok=True)
        await page.locator('#conversionPanel').screenshot(path=artifacts / f'conversion-eta-{language}.png')
    await context.close()
    return texts


async def run(args):
    with tempfile.TemporaryDirectory(prefix='cinema-eta-') as directory:
        root = Path(directory)
        app = create_app(root, 'eta-synthetic-secret', secure=False)
        for record in JOBS:
            write_job(root, record)
        async with TestServer(app, host='127.0.0.1') as server, async_playwright() as playwright:
            browser = await playwright.chromium.launch(channel='chrome')
            errors, evidence = [], {}
            try:
                for language in EXPECTED:
                    evidence[language] = await panel(browser, server, language, errors, args.artifacts)
                assert not errors, errors
                print(json.dumps({'chrome': browser.version, 'panel': evidence, 'browser_errors': errors,
                                  'not_verified': ['verified row in the browser', 'Safari / mobile browsers']},
                                 ensure_ascii=False, indent=2))
            finally:
                await browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifacts', type=Path)
    asyncio.run(run(parser.parse_args()))
