"""The network library: one network source per room, the page its host last selected.

Keeps the normalised page address, title, direct/relay mode and which candidate was chosen
(position and title), never the resolved media address: it is signed and expires. Playing
the entry resolves the page again and picks the same candidate with `pick`."""
import sqlite3
from contextlib import closing
from pathlib import Path

from .external_danmaku import page_key

FIELDS = ('page', 'title', 'mode', 'choice', 'choice_title')


class NetworkLibrary:
    def __init__(self, data_dir):
        self.path = Path(data_dir) / 'network-library.sqlite3'
        with closing(self._connect()) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS entries (room TEXT PRIMARY KEY, page TEXT NOT NULL, title TEXT NOT NULL, '
                       'mode TEXT NOT NULL, choice INTEGER NOT NULL, choice_title TEXT NOT NULL)')

    def _connect(self):
        return sqlite3.connect(self.path, timeout=0.05)

    def get(self, room):
        """The room's entry as a dict of `FIELDS`, or None."""
        with closing(self._connect()) as db:
            row = db.execute('SELECT page,title,mode,choice,choice_title FROM entries WHERE room=?', (room,)).fetchone()
        return dict(zip(FIELDS, row)) if row else None

    def save(self, room, source, title):
        """Replace the room's entry with `source`, an `ExternalMedia` source shown as `title`."""
        entry = dict(zip(FIELDS, (page_key(source.page), title, source.mode, source.choice, chosen_title(source))))
        with closing(self._connect()) as db, db:
            db.execute('INSERT OR REPLACE INTO entries(room,page,title,mode,choice,choice_title) VALUES (?,?,?,?,?,?)',
                       (room, *entry.values()))
        return shown(entry)


def chosen_title(source):
    return str(source.info.get('title') or '')


def shown(entry):
    """What members see of an entry, None for none."""
    return {key: entry[key] for key in ('page', 'title', 'mode')} if entry else None


def pick(sources, entry):
    """The source among freshly resolved `sources` matching the entry's candidate: the same
    title, else the same position. Raises RuntimeError when neither is there."""
    for source in sources:
        if chosen_title(source) == entry['choice_title']:
            return source
    for source in sources:
        if source.choice == entry['choice']:
            return source
    raise RuntimeError('网页里找不到上次所选的候选，请重新解析后选择')
