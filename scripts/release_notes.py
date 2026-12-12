#!/usr/bin/env python3
"""Check a release tag against CHANGELOG.md and print its GitHub Release title and notes.

    python3 scripts/release_notes.py v0.3.0 [--main-ref origin/main] [--notes-file notes.md]

The tag must be vX.Y.Z and equal the newest `## X.Y.Z — subtitle` heading. With
--main-ref the checked-out commit must also be reachable from that ref. Prints
the title (`Together Cinema X.Y.Z · subtitle`), then the section body as the
notes unless --notes-file is given.

A bilingual section has the subtitle `中文副标题 / English subtitle` and a
`### 中文` block followed by an `### English` block, both non-empty; the title
keeps both subtitles and the notes keep both blocks. A section with either a
two-part subtitle or a language block must have all of them. Older sections
with one subtitle and no language blocks stay valid.
"""
from pathlib import Path
import argparse, re, subprocess, sys

ROOT = Path(__file__).resolve().parents[1]
TAG = re.compile(r'v(\d+\.\d+\.\d+)')
VERSION_HEADING = re.compile(r'## (\d+\.\d+\.\d+)(?:\s+—\s+(.*\S))?\s*$')
LANGUAGES = ('中文', 'English')
LANGUAGE_HEADING = re.compile(r'### (%s)\s*$' % '|'.join(LANGUAGES))


class ReleaseError(Exception):
    pass


def newest_section(changelog):
    """Return (version, subtitle, body) of the first `## X.Y.Z — subtitle` section."""
    lines = changelog.splitlines()
    for start, line in enumerate(lines):
        match = VERSION_HEADING.match(line)
        if not match:
            continue
        version, subtitle = match.groups()
        if not subtitle:
            raise ReleaseError(f'CHANGELOG heading for {version} needs a subtitle: "## {version} — ..."')
        end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith('## ')), len(lines))
        body = '\n'.join(lines[start + 1:end]).strip()
        if not body:
            raise ReleaseError(f'CHANGELOG section {version} is empty')
        check_languages(version, subtitle, body)
        return version, subtitle, body
    raise ReleaseError('CHANGELOG.md has no "## X.Y.Z — subtitle" section')


def check_languages(version, subtitle, body):
    """Raise ReleaseError unless the section is single-language or fully bilingual."""
    lines = body.splitlines()
    starts = {}
    for i, line in enumerate(lines):
        match = LANGUAGE_HEADING.match(line)
        if match:
            starts.setdefault(match.group(1), i)
    if ' / ' not in subtitle and not starts:
        return
    if ' / ' not in subtitle:
        raise ReleaseError(f'CHANGELOG heading for {version} needs "中文副标题 / English subtitle" '
                           'because the section has language blocks')
    for language in LANGUAGES:
        if language not in starts:
            raise ReleaseError(f'CHANGELOG section {version} needs a "### {language}" block')
    zh, en = (starts[language] for language in LANGUAGES)
    if zh > en:
        raise ReleaseError(f'CHANGELOG section {version} must put "### 中文" before "### English"')
    for language, start, end in (('中文', zh, en), ('English', en, len(lines))):
        if not '\n'.join(lines[start + 1:end]).strip():
            raise ReleaseError(f'the "### {language}" block of {version} is empty')


def release_for_tag(tag, changelog):
    """Return (title, notes) for tag, or raise ReleaseError if it does not match the newest section."""
    match = TAG.fullmatch(tag)
    if not match:
        raise ReleaseError(f'tag {tag!r} is not vX.Y.Z')
    version, subtitle, body = newest_section(changelog)
    if match.group(1) != version:
        raise ReleaseError(f'tag {tag} does not match the newest CHANGELOG section {version}')
    return f'Together Cinema {version} · {subtitle}', body + '\n'


def on_branch(commit, ref, cwd=ROOT):
    """True when commit is reachable from ref (e.g. origin/main)."""
    result = subprocess.run(['git', 'merge-base', '--is-ancestor', commit, ref], cwd=cwd,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if result.returncode not in (0, 1):
        raise ReleaseError(f'cannot compare {commit} with {ref}: {result.stderr.strip()}')
    return result.returncode == 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('tag')
    parser.add_argument('--changelog', type=Path, default=ROOT / 'CHANGELOG.md')
    parser.add_argument('--main-ref', help='require the checked-out commit to be reachable from this ref')
    parser.add_argument('--notes-file', type=Path, help='write the release notes here')
    args = parser.parse_args(argv)
    try:
        title, notes = release_for_tag(args.tag, args.changelog.read_text(encoding='utf-8'))
        if args.main_ref and not on_branch('HEAD', args.main_ref, cwd=args.changelog.resolve().parent):
            raise ReleaseError(f'tagged commit is not on {args.main_ref}; tag a commit merged to main')
    except ReleaseError as error:
        print(f'release check failed: {error}', file=sys.stderr)
        return 1
    print(title)
    if args.notes_file:
        args.notes_file.write_text(notes, encoding='utf-8')
    else:
        print('\n' + notes, end='')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
