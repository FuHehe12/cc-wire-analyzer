"""Verify the pinned Python and SQLite used by validation and both packagers."""
from __future__ import annotations

import argparse
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
MIN_SQLITE = (3, 51, 3)


def version_errors(python_version, sqlite_version, pinned):
    errors = []
    if tuple(python_version) != tuple(pinned):
        errors.append(f'Python {tuple(python_version)} does not match .python-version {tuple(pinned)}')
    if tuple(sqlite_version) < MIN_SQLITE:
        errors.append(f'SQLite {tuple(sqlite_version)} is below {MIN_SQLITE}; writing v05 stores is refused')
    return errors


def audit():
    pinned = tuple(map(int, (ROOT / '.python-version').read_text().strip().split('.')))
    errors = version_errors(sys.version_info[:3], sqlite3.sqlite_version_info, pinned)
    if errors:
        return errors
    with tempfile.TemporaryDirectory(prefix='ccwa-runtime-check-') as folder:
        path = Path(folder) / 'test.sqlite'
        with closing(sqlite3.connect(path)) as writer, closing(sqlite3.connect(path)) as reader:
            if writer.execute('PRAGMA journal_mode=WAL').fetchone()[0] != 'wal':
                errors.append('WAL is unavailable')
            writer.execute('CREATE VIRTUAL TABLE content USING fts5(text)')
            writer.execute('INSERT INTO content VALUES (?)', ('probe',))
            writer.commit()
            if reader.execute("SELECT text FROM content WHERE content MATCH 'probe'").fetchall() != [('probe',)]:
                errors.append('SQLite FTS5 or second-connection read failed')
            if reader.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                errors.append('SQLite integrity check failed')
    return errors


def self_test():
    assert not version_errors((3, 13, 13), MIN_SQLITE, (3, 13, 13))
    assert version_errors((3, 13, 13), (3, 51, 2), (3, 13, 13))
    assert version_errors((3, 12, 10), (3, 53, 1), (3, 13, 13))
    assert not version_errors((3, 13, 13), (3, 53, 4), (3, 13, 13))
    print('runtime_audit: 4 version boundary cases passed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--self-test', action='store_true')
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    print(f'Python={sys.version.split()[0]} SQLite={sqlite3.sqlite_version}')
    errors = audit()
    for error in errors:
        print(error, file=sys.stderr)
    print('runtime_audit: ' + ('FAILED' if errors else 'WAL, FTS5 and runtime version passed'))
    return int(bool(errors))


if __name__ == '__main__':
    raise SystemExit(main())
