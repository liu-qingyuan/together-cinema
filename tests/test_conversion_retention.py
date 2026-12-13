"""Retention of conversion cache data (GLOSSARY: 缓存数据): job records and the sources that
failed jobs leave in `incoming/`. User data next to them is never touched."""
import tempfile
import time
import unittest
from pathlib import Path

from cinema.conversion import (FAILED_SOURCE_SECONDS, KEEP_JOBS, list_jobs, retain, work_once,
                               write_job)
from cinema.danmaku import DanmakuStore
from tests.test_locale import load_messages

DAY = 86400


def job(ident, status, created_at, **extra):
    return {'id': ident, 'name': ident + '.mkv', 'bytes': 1, 'status': status, 'progress': 0, 'mode': None,
            'created_at': created_at, 'output': None, 'error': None, **extra}


class ConversionRetentionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.incoming = self.root / 'incoming'
        self.incoming.mkdir()

    def source(self, ident):
        path = self.incoming / (ident + '.mkv')
        path.write_bytes(b'source')
        return path

    def user_data(self):
        """Films, subtitles (incl. PGS), member danmaku and the network library."""
        files = [self.root / 'media' / 'film.mp4', self.root / 'subtitles' / 'film.mp4' / 'manifest.json',
                 self.root / 'subtitles' / 'film.mp4' / 'pgs.sup', self.root / 'page-subtitles' / 'abc' / 'x.vtt',
                 self.root / 'network-library.sqlite3', self.incoming / 'keep.txt']
        for path in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'user')
        DanmakuStore(self.root).add('film.mp4', '成员', 1, room='TEST')
        return files

    def assert_user_data_kept(self, files):
        for path in files:
            self.assertEqual(path.read_bytes(), b'user', path)
        self.assertEqual([row['text'] for row in DanmakuStore(self.root).list('film.mp4', 'TEST')], ['成员'])

    def test_failed_source_is_removed_after_seven_days(self):
        files = self.user_data()
        now = 1_000_000_000.0
        write_job(self.root, job('a' * 16, 'failed', now - 30 * DAY, failed_at=now - FAILED_SOURCE_SECONDS))
        write_job(self.root, job('b' * 16, 'failed', now - 30 * DAY, failed_at=now - FAILED_SOURCE_SECONDS - 1))
        write_job(self.root, job('c' * 16, 'queued', now - 30 * DAY))
        kept, removed, queued = self.source('a' * 16), self.source('b' * 16), self.source('c' * 16)
        retain(self.root, now)
        self.assertTrue(kept.exists())  # exactly 7 days: still kept
        self.assertFalse(removed.exists())
        self.assertTrue(queued.exists())
        jobs = {j['id']: j for j in list_jobs(self.root)}
        self.assertEqual(jobs['a' * 16]['status'], 'failed')
        # Shown like a member's cleanup: the job leaves the processing panel.
        self.assertEqual(jobs['b' * 16]['status'], 'cancelled')
        self.assertEqual(jobs['c' * 16]['status'], 'queued')
        self.assert_user_data_kept(files)

    def test_failed_job_without_failure_time_counts_from_upload(self):
        now = 1_000_000_000.0
        write_job(self.root, job('d' * 16, 'failed', now - FAILED_SOURCE_SECONDS - 1))
        source = self.source('d' * 16)
        retain(self.root, now)
        self.assertFalse(source.exists())

    def test_a_failed_job_records_when_it_failed(self):
        write_job(self.root, job('e' * 16, 'queued', time.time()))  # its source is missing
        before = time.time()
        work_once(self.root, reserve=0)
        failed = list_jobs(self.root)[0]
        self.assertEqual(failed['status'], 'failed')
        self.assertGreaterEqual(failed['failed_at'], before)

    def test_only_the_newest_50_job_records_are_kept(self):
        files = self.user_data()
        now = 1_000_000_000.0
        statuses = ['done', 'cancelled']
        for i in range(KEEP_JOBS + 5):
            write_job(self.root, job('%016x' % i, statuses[i % 2], now - i))
        retain(self.root, now)
        self.assertEqual([j['id'] for j in list_jobs(self.root)], ['%016x' % i for i in range(KEEP_JOBS)])
        self.assertEqual(len(list((self.root / 'conversions').glob('*.json'))), KEEP_JOBS)
        self.assert_user_data_kept(files)

    def test_old_records_that_still_own_a_source_are_not_dropped(self):
        now = 1_000_000_000.0
        for i in range(KEEP_JOBS):
            write_job(self.root, job('%016x' % i, 'done', now - i))
        write_job(self.root, job('f' * 16, 'failed', now - 100, failed_at=now - 100))
        write_job(self.root, job('9' * 16, 'queued', now - 101))
        retain(self.root, now)
        self.assertEqual({j['id'] for j in list_jobs(self.root)} - {'%016x' % i for i in range(KEEP_JOBS)},
                         {'f' * 16, '9' * 16})

    def test_failure_notice_states_the_seven_day_limit(self):
        notice = load_messages()['error.conversion_failed']
        self.assertIn('7 天', notice['zh-CN'])
        self.assertIn('7 days', notice['en'])
        self.assertEqual(FAILED_SOURCE_SECONDS, 7 * DAY)


if __name__ == '__main__':
    unittest.main()
