"""The shared subtitle list of a film or a network source's page: private, selectable original
PGS and WebVTT tracks, plus external subtitles added later.

An owner is a library film's name, or `page:<normalised page address>` for a network source
(the address of `external_danmaku.page_key`, so every `net:` ID of a page shares one list).
Every track has a `source`: `embedded` (extracted from the film; rows without a source),
`site` (the page's own), `upload` or `opensubtitles`. Only external ones can be removed.
`add_track` is the one way to add a track; the caller tells the rooms showing the owner."""
import hashlib
import json
import re
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path

TEXT_CODECS = {'subrip', 'ass', 'ssa', 'webvtt', 'mov_text', 'text'}
SOURCES = {'embedded': '内嵌', 'site': '网站', 'upload': '上传', 'opensubtitles': 'OpenSubtitles'}
EXTERNAL = {'upload', 'opensubtitles'}
UPLOAD_EXTENSIONS = {'.srt', '.ass', '.ssa', '.vtt'}
MAX_UPLOAD = 2 * 1024**2
# Each language by its own name, as on a subtitle's label.
LANGUAGES = {'zh': '中文', 'en': 'English', 'ja': '日本語', 'ko': '한국어', 'fr': 'Français', 'de': 'Deutsch',
             'es': 'Español', 'ru': 'Русский', 'und': '未知语言'}
# Language marks of subtitle file names, by language; CJK marks may sit inside a word.
_NAME_MARKS = {'zh': {'zh', 'chs', 'cht', 'chi', 'zho', 'sc', 'tc', 'cn', 'gb', 'big5', 'chinese'},
               'en': {'en', 'eng', 'english'}, 'ja': {'ja', 'jp', 'jpn', 'japanese'},
               'ko': {'ko', 'kor', 'korean'}}
_CJK_MARKS = {'zh': ('简', '繁', '中文', '中字'), 'ja': ('日文', '日语'), 'ko': ('韩文', '韩语')}
_TRACK_ID = re.compile(r'[0-9]+|e[0-9a-f]{12}')


class Invalid(ValueError):
    """An uploaded subtitle that is not kept; `code` names the reason for the page."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _folder(data_dir, video_name):
    if video_name.startswith('page:'):
        root = Path(data_dir) / 'page-subtitles'
        folder = root / hashlib.sha256(video_name[5:].encode()).hexdigest()
    else:
        if (not video_name or Path(video_name).name != video_name or
                '\\' in video_name or video_name.startswith('.')):
            raise ValueError('无效影片名称')
        root = Path(data_dir) / 'subtitles'
        folder = root / video_name
    if root.is_symlink() or folder.is_symlink():
        raise ValueError('无效字幕目录')
    return folder


def _read_manifest(folder):
    manifest = folder / 'tracks.json'
    if not manifest.exists():
        return {'tracks': [], 'unsupported_count': 0}
    if manifest.is_symlink() or manifest.stat().st_size > 1024**2:
        raise ValueError('无效字幕清单')
    return json.loads(manifest.read_text())


def _write_manifest(folder, data):
    temporary = folder / ('.tracks-' + secrets.token_hex(8))
    temporary.write_text(json.dumps(data, ensure_ascii=False))
    temporary.replace(folder / 'tracks.json')


def _title(source, lang, stored):
    """A track's own title: an external one's file or release name; an embedded one's title
    tag, empty when extraction only named its language (`中文字幕`, `English`)."""
    if source in EXTERNAL:
        return stored
    return '' if stored in (LANGUAGES.get(lang, lang), lang, '中文字幕', '字幕') else stored


def label(source, lang, title):
    """A track's name with its language and source: `中文 · 上传 · <file>` for external
    subtitles, `内嵌 · 中文` for embedded ones (plus their own title when they have one).
    The page builds the same name in its own language."""
    language = LANGUAGES.get(lang, lang)
    if source in EXTERNAL:
        return f'{language} · {SOURCES[source]} · {title}'
    return f'{SOURCES[source]} · {language}' + (f' · {title}' if title else '')


def list_subtitles(data_dir, video_name):
    folder = _folder(data_dir, video_name)
    data = _read_manifest(folder)
    tracks = []
    for row in data.get('tracks', []):
        ident = str(row.get('id', ''))
        fmt = row.get('format', 'vtt')
        source = row.get('source', 'embedded')
        if fmt not in ('vtt', 'pgs'):
            raise ValueError('无效字幕格式')
        path = folder / (ident + ('.sup' if fmt == 'pgs' else '.vtt'))
        if not _TRACK_ID.fullmatch(ident) or source not in SOURCES:
            raise ValueError('无效字幕轨道')
        if path.is_file() and not path.is_symlink():
            lang = str(row.get('lang', 'und'))
            title = _title(source, lang, str(row.get('label', '字幕')))
            tracks.append({'id': ident, 'label': label(source, lang, title), 'title': title, 'lang': lang,
                           'source': source, 'external': source in EXTERNAL,
                           'default': bool(row.get('default', False)), 'format': fmt})
    return {'tracks': tracks, 'unsupported_count': int(data.get('unsupported_count', 0))}


def guess_language(filename):
    """The language a subtitle file name marks (`movie.chs.srt`, `简体.ass`, `x.en.vtt`), else `und`."""
    stem = Path(filename).stem.lower()
    words = set(re.split(r'[\s._\-\[\]()]+', stem))
    for lang, marks in _NAME_MARKS.items():
        if words & marks:
            return lang
    return next((lang for lang, marks in _CJK_MARKS.items() if any(mark in stem for mark in marks)), 'und')


def _rarely_gb(text):
    """Whether GB18030 text looks like Big5 bytes read wrongly: over a tenth of its non-ASCII
    characters fall outside GB2312's common characters."""
    wide = [c for c in text if ord(c) > 127]
    rare = 0
    for c in wide:
        try:
            c.encode('gb2312')
        except UnicodeEncodeError:
            rare += 1
    return wide and rare / len(wide) > .1


def _decode(raw):
    """UTF-8 (with or without BOM), UTF-16 (with BOM), GB18030, then Big5; GB18030 gives way
    to Big5 when its reading looks like Big5 read wrongly (both accept most Big5 bytes)."""
    for codec in ('utf-8-sig', 'utf-16', 'gb18030', 'big5'):
        if codec == 'utf-16' and not raw.startswith((b'\xff\xfe', b'\xfe\xff')):
            continue
        try:
            text = raw.decode(codec)
        except UnicodeDecodeError:
            continue
        if codec == 'gb18030' and _rarely_gb(text):
            try:
                return raw.decode('big5')
            except UnicodeDecodeError:
                pass
        return text
    raise Invalid('subtitle_encoding', '无法识别字幕文件的编码，请另存为 UTF-8 后再上传')


def to_vtt(raw, filename):
    """UTF-8 WebVTT of an uploaded SRT / ASS / SSA / VTT file, converted by ffmpeg as embedded
    text tracks are (ASS / SSA styles are lost). Raises Invalid when it cannot be read."""
    extension = Path(filename).suffix.lower()
    text = _decode(raw)
    with tempfile.TemporaryDirectory(prefix='subtitle-') as directory:
        source, output = Path(directory) / ('in' + extension), Path(directory) / 'out.vtt'
        source.write_text(text, encoding='utf-8')
        result = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-max_alloc', '134217728',
                                 '-protocol_whitelist', 'file,pipe', '-i', str(source), '-map', '0:s:0',
                                 '-c:s', 'webvtt', '-f', 'webvtt', str(output)],
                                capture_output=True, text=True, timeout=60)
        vtt = output.read_text(encoding='utf-8') if output.exists() else ''
    if result.returncode or not vtt.startswith('WEBVTT') or '-->' not in vtt:
        raise Invalid('subtitle_invalid', '无法解析字幕内容，请确认是有效的 SRT / ASS / SSA / VTT 文件')
    return vtt


def add_track(data_dir, owner, vtt, lang, source, title, file_id=None):
    """Add a WebVTT track from `source` (not `embedded`) to the owner's list; returns its row.
    An `opensubtitles` track keeps the `file_id` it was downloaded from (see `downloaded`)."""
    if source not in SOURCES or source == 'embedded' or not re.fullmatch(r'[a-z]{2,3}', lang):
        raise ValueError('无效字幕信息')
    folder = _folder(data_dir, owner)
    folder.mkdir(parents=True, exist_ok=True)
    data = _read_manifest(folder)
    if owner.startswith('page:'):
        data['page'] = owner[5:]
    row = {'id': 'e' + secrets.token_hex(6), 'label': title, 'lang': lang, 'default': False,
           'format': 'vtt', 'source': source, **({'file_id': int(file_id)} if file_id is not None else {})}
    (folder / (row['id'] + '.vtt')).write_text(vtt, encoding='utf-8')
    data.setdefault('tracks', []).append(row)
    _write_manifest(folder, data)
    return row


def downloaded(data_dir, owner):
    """The OpenSubtitles file IDs the owner's list already holds: never downloaded again."""
    return {int(row['file_id']) for row in _read_manifest(_folder(data_dir, owner)).get('tracks', [])
            if row.get('source') == 'opensubtitles' and 'file_id' in row}


def remove_track(data_dir, owner, track_id):
    """Remove an external track; KeyError when the owner has no such track, PermissionError
    for an embedded or site one."""
    folder = _folder(data_dir, owner)
    data = _read_manifest(folder)
    row = next((r for r in data.get('tracks', []) if str(r.get('id')) == track_id), None)
    if row is None:
        raise KeyError(track_id)
    if row.get('source', 'embedded') not in EXTERNAL:
        raise PermissionError('内嵌字幕不能删除')
    data['tracks'].remove(row)
    _write_manifest(folder, data)
    (folder / (track_id + '.vtt')).unlink(missing_ok=True)


def subtitle_path(data_dir, video_name, track_id):
    track = next((t for t in list_subtitles(data_dir, video_name)['tracks'] if t['id'] == track_id), None)
    if track is None:
        return None
    return _folder(data_dir, video_name) / (track_id + ('.sup' if track['format'] == 'pgs' else '.vtt'))


def remove_subtitles(data_dir, video_name):
    folder = _folder(data_dir, video_name)
    if folder.exists():
        shutil.rmtree(folder)


def extract_subtitles(data_dir, source, video_name, metadata):
    """Preserve PGS images as SUP and convert text tracks to WebVTT; no OCR/burn-in."""
    streams = [s for s in metadata.get('streams', []) if s.get('codec_type') == 'subtitle']
    supported = [s for s in streams if s.get('codec_name') in TEXT_CODECS | {'hdmv_pgs_subtitle'}]
    tracks = []
    for stream in supported:
        tags = stream.get('tags', {})
        lang = tags.get('language', 'und').lower()
        lang = {'chi': 'zh', 'zho': 'zh', 'eng': 'en'}.get(lang, lang)
        if not re.fullmatch(r'[a-z]{2,3}', lang):
            lang = 'und'
        tracks.append({'id': str(stream['index']),
                       'label': tags.get('title') or {'zh': '中文字幕', 'en': 'English'}.get(lang, lang),
                       'lang': lang,
                       'default': bool(stream.get('disposition', {}).get('default')),
                       'format': 'pgs' if stream.get('codec_name') == 'hdmv_pgs_subtitle' else 'vtt'})
    if tracks and not any(t['default'] for t in tracks):
        next((t for t in tracks if t['lang'] == 'zh'), tracks[0])['default'] = True
    manifest = {'tracks': tracks, 'unsupported_count': len(streams) - len(supported)}
    folder = _folder(data_dir, video_name)
    folder.parent.mkdir(parents=True, exist_ok=True)
    if folder.exists():
        raise ValueError('字幕目录已经存在')
    temporary = folder.parent / ('.extract-' + secrets.token_hex(8))
    temporary.mkdir(mode=0o700)
    try:
        if tracks:
            command = ['ffmpeg', '-v', 'error', '-nostdin', '-max_alloc', '134217728',
                       '-protocol_whitelist', 'file,pipe', '-i', str(source)]
            for track in tracks:
                codec, fmt, ext = ('copy', 'sup', '.sup') if track['format'] == 'pgs' else ('webvtt', 'webvtt', '.vtt')
                command += ['-map', '0:' + track['id'], '-c:s', codec, '-f', fmt,
                            str(temporary / (track['id'] + ext))]
            result = subprocess.run(command, capture_output=True, text=True, timeout=180)
            if result.returncode:
                raise ValueError('字幕提取失败，影片未加入片库')
            for track in tracks:
                ext, magic = ('.sup', b'PG') if track['format'] == 'pgs' else ('.vtt', b'WEBVTT')
                with (temporary / (track['id'] + ext)).open('rb') as f:
                    valid = f.read(len(magic)) == magic
                if not valid:
                    raise ValueError('字幕输出格式错误，影片未加入片库')
        (temporary / 'tracks.json').write_text(json.dumps(manifest, ensure_ascii=False))
        temporary.replace(folder)
        return manifest
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
