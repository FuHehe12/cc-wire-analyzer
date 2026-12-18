"""Dictionary candidates retain the old ordering, limits and scope."""
from contextlib import closing
import sqlite3

from ccwa.store.chunks import ChunkCodec
from ccwa.store.raw import RawDay
from test_store_raw import begin, store


def test_dictionary_candidates_match_grouped_ranges(monkeypatch):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE body_chunks(chunk_id INTEGER PRIMARY KEY, raw_len, raw_sha256,
                                    dependency_depth, commit_seq);
            CREATE TABLE exchanges(exchange_id PRIMARY KEY, line_id);
            CREATE TABLE body_ranges(exchange_id, direction, body_offset, chunk_id);
            INSERT INTO exchanges VALUES(1,'a'), (2,'b'), (3,'a');
        """)
        for n in range(1, 16):
            size = {3: 75, 4: 125, 7: 74, 8: 126}.get(n, 100)
            depth = 4 if n == 9 else 3
            db.execute("INSERT INTO body_chunks VALUES(?,?,NULL,?,?)", (n, size, depth, (n+1)//2))
            db.execute("INSERT INTO body_ranges VALUES(?,?,?,?)",
                       (2 if n == 10 else 1, "request" if n == 11 else "response",
                        (3 if n == 12 else 2)*65536 + n, n))
        # A block can occur more than once, including on a different line.
        db.executemany("INSERT INTO body_ranges VALUES(?,?,?,?)",
                       [(1, "response", 123, 6), (3, "response", 345, 6), (2, "request", 678, 6)])
        seen = []
        codec = ChunkCodec(db)

        def read(chunk_id):
            seen.append(chunk_id)
            return bytes([chunk_id])*100

        monkeypatch.setattr(codec, "decode", read)
        original = """SELECT c.chunk_id,c.dependency_depth FROM body_ranges r
          JOIN exchanges e ON e.exchange_id=r.exchange_id JOIN body_chunks c ON c.chunk_id=r.chunk_id
          WHERE e.line_id=? AND r.direction=? AND c.raw_len BETWEEN ? AND ?
          AND ABS(r.body_offset/65536-?)<=2 AND c.dependency_depth<4 AND c.commit_seq<=?
          GROUP BY c.chunk_id ORDER BY c.commit_seq DESC,c.chunk_id DESC LIMIT 4"""
        for line, direction, bucket, watermark in [
            ("a", "response", 0, 6), ("a", "response", 0, 3), ("a", "response", 0, 8),
            ("a", "response", 4, 6), ("b", "request", 0, 6), ("b", "response", 0, 6),
            ("a", "request", 0, 6), ("c", "response", 0, 8), ("a", "response", 0, 0),
        ]:
            expected = db.execute(original, (line, direction, 75, 125, bucket, watermark))
            seen.clear()
            codec.prepare(b"x"*100, line, direction, bucket*65536, watermark)
            assert seen == [row[0] for row in expected]
            if (line, direction, bucket, watermark) == ("a", "response", 0, 6):
                assert seen == [6, 5, 4, 3]


def test_chunk_index_only_added_when_writable(store, tmp_path):
    handle = begin(store)
    assert store.offer(handle, "response", b"sample")
    store.finish(handle, status_code=200)
    assert store.flush()
    source = store.root/"local"/handle.day/"raw.sqlite"
    old = tmp_path/"previous.sqlite"
    args = {"day": handle.day, "source_id": store.source_id}
    with closing(RawDay(source, **args, readonly=True)) as src, closing(sqlite3.connect(old)) as copy:
        src.connection.backup(copy)
        copy.execute("DROP INDEX IF EXISTS ranges_chunk")
        before = src.verify()
    with closing(RawDay(old, **args, readonly=True)) as reader:
        assert not reader.connection.execute("PRAGMA index_info(ranges_chunk)").fetchall()
        assert reader.verify() == before
    with closing(RawDay(old, **args)) as writer:
        assert [r["name"] for r in writer.connection.execute("PRAGMA index_info(ranges_chunk)")] == ["chunk_id"]
        assert writer.verify() == before
        assert writer.read(handle.key.exchange_id, "response").bytes == b"sample"
