import contextlib, io, subprocess, tempfile, unittest
from pathlib import Path
from scripts import release_notes as notes

CHANGELOG = """# Changelog

## 0.3.0 — subtitles and site settings

- Subtitle matching.
- Site settings at /admin.

## 0.2.0 — room scenery and screening journal

- Full-screen scenery opening.

## Initial source distribution

- Standalone Compose build.
"""

BILINGUAL = """# Changelog

## 0.3.0 — 字幕与站点设置 / subtitles and site settings

### 中文

- 字幕匹配。

### English

- Subtitle matching.

## 0.2.0 — room scenery and screening journal

- Full-screen scenery opening.
"""


class ReleaseForTag(unittest.TestCase):
    def test_matching_tag_gives_title_and_newest_section_only(self):
        title, body = notes.release_for_tag('v0.3.0', CHANGELOG)
        self.assertEqual(title, 'Together Cinema 0.3.0 · subtitles and site settings')
        self.assertEqual(body, '- Subtitle matching.\n- Site settings at /admin.\n')

    def test_tag_of_an_older_section_is_refused(self):
        with self.assertRaisesRegex(notes.ReleaseError, 'v0.2.0 does not match .* 0.3.0'):
            notes.release_for_tag('v0.2.0', CHANGELOG)

    def test_tag_without_a_section_is_refused(self):
        with self.assertRaisesRegex(notes.ReleaseError, 'v0.4.0 does not match'):
            notes.release_for_tag('v0.4.0', CHANGELOG)

    def test_tag_must_be_plain_semver(self):
        for tag in ['0.3.0', 'v0.3', 'v0.3.0-rc1', 'release-0.3.0']:
            with self.subTest(tag=tag), self.assertRaisesRegex(notes.ReleaseError, 'not vX.Y.Z'):
                notes.release_for_tag(tag, CHANGELOG)

    def test_changelog_without_version_sections_is_refused(self):
        with self.assertRaisesRegex(notes.ReleaseError, 'no "## X.Y.Z'):
            notes.release_for_tag('v0.3.0', '# Changelog\n\n## Initial source distribution\n\n- x\n')

    def test_heading_needs_a_subtitle(self):
        with self.assertRaisesRegex(notes.ReleaseError, 'needs a subtitle'):
            notes.release_for_tag('v0.3.0', '## 0.3.0\n\n- x\n')

    def test_empty_section_is_refused(self):
        with self.assertRaisesRegex(notes.ReleaseError, 'section 0.3.0 is empty'):
            notes.release_for_tag('v0.3.0', '## 0.3.0 — empty\n\n## 0.2.0 — old\n\n- x\n')

    def test_bilingual_section_gives_both_subtitles_and_both_language_blocks(self):
        title, body = notes.release_for_tag('v0.3.0', BILINGUAL)
        self.assertEqual(title, 'Together Cinema 0.3.0 · 字幕与站点设置 / subtitles and site settings')
        self.assertEqual(body, '### 中文\n\n- 字幕匹配。\n\n### English\n\n- Subtitle matching.\n')

    def test_bilingual_section_missing_a_language_block_is_refused(self):
        for missing, rest in [('English', '### 中文\n\n- 字幕匹配。\n'),
                              ('中文', '### English\n\n- Subtitle matching.\n')]:
            changelog = '## 0.3.0 — 字幕与站点设置 / subtitles and site settings\n\n' + rest
            with self.subTest(missing=missing), \
                    self.assertRaisesRegex(notes.ReleaseError, f'0.3.0 needs a "### {missing}" block'):
                notes.release_for_tag('v0.3.0', changelog)

    def test_bilingual_section_with_an_empty_language_block_is_refused(self):
        changelog = '## 0.3.0 — 字幕 / subtitles\n\n### 中文\n\n### English\n\n- Subtitle matching.\n'
        with self.assertRaisesRegex(notes.ReleaseError, '"### 中文" block of 0.3.0 is empty'):
            notes.release_for_tag('v0.3.0', changelog)

    def test_chinese_block_comes_first(self):
        changelog = '## 0.3.0 — 字幕 / subtitles\n\n### English\n\n- Subtitles.\n\n### 中文\n\n- 字幕。\n'
        with self.assertRaisesRegex(notes.ReleaseError, '"### 中文" before "### English"'):
            notes.release_for_tag('v0.3.0', changelog)

    def test_language_blocks_need_a_bilingual_subtitle(self):
        changelog = '## 0.3.0 — subtitles\n\n### 中文\n\n- 字幕。\n\n### English\n\n- Subtitles.\n'
        with self.assertRaisesRegex(notes.ReleaseError, 'needs "中文副标题 / English subtitle"'):
            notes.release_for_tag('v0.3.0', changelog)

    def test_repository_changelog_has_a_releasable_newest_section(self):
        version, subtitle, body = notes.newest_section((notes.ROOT / 'CHANGELOG.md').read_text(encoding='utf-8'))
        self.assertTrue(subtitle and body)
        self.assertIn(' / ', subtitle, 'new releases are bilingual')
        notes.release_for_tag('v' + version, (notes.ROOT / 'CHANGELOG.md').read_text(encoding='utf-8'))


class OnMain(unittest.TestCase):
    def git(self, *args):
        return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                               '-c', 'commit.gpgsign=false', *args],
                              cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.git('init', '-q', '-b', 'main')
        (self.repo / 'CHANGELOG.md').write_text(CHANGELOG, encoding='utf-8')
        self.git('add', 'CHANGELOG.md')
        self.git('commit', '-qm', 'release')
        self.git('switch', '-qc', 'side')
        self.git('commit', '-q', '--allow-empty', '-m', 'unmerged')
        self.side = self.git('rev-parse', 'HEAD')

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = notes.main(['v0.3.0', '--changelog', str(self.repo / 'CHANGELOG.md'), *args])
        return code, out.getvalue(), err.getvalue()

    def test_reachability(self):
        self.assertTrue(notes.on_branch('main', 'side', cwd=self.repo))
        self.assertFalse(notes.on_branch(self.side, 'main', cwd=self.repo))
        with self.assertRaisesRegex(notes.ReleaseError, 'cannot compare'):
            notes.on_branch('HEAD', 'origin/missing', cwd=self.repo)

    def test_cli_refuses_a_commit_not_on_main(self):
        code, out, err = self.run_cli('--main-ref', 'main')
        self.assertEqual((code, out), (1, ''))
        self.assertIn('not on main', err)

    def test_cli_writes_notes_and_prints_title_for_a_commit_on_main(self):
        self.git('switch', '-q', 'main')
        notes_file = self.repo / 'notes.md'
        code, out, _ = self.run_cli('--main-ref', 'main', '--notes-file', str(notes_file))
        self.assertEqual((code, out), (0, 'Together Cinema 0.3.0 · subtitles and site settings\n'))
        self.assertEqual(notes_file.read_text(encoding='utf-8'), '- Subtitle matching.\n- Site settings at /admin.\n')


if __name__ == '__main__':
    unittest.main()
