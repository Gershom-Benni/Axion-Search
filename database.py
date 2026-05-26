"""
database.py — SQLite + FTS5 storage layer for the search engine
"""

import sqlite3
import threading
import time
import logging

log = logging.getLogger(__name__)


class Database:
    """
    Thread-safe SQLite wrapper.
    Tables:
      - pages       : indexed page metadata + body text
      - pages_fts   : FTS5 virtual table mirroring pages (title + body)
      - frontier    : crawl queue with status tracking
    """

    def __init__(self, db_path: str = "index.db"):
        self.db_path = db_path
        self._local  = threading.local()
        self._setup()

    def _conn(self) -> sqlite3.Connection:
        """Per-thread connection."""
        if not hasattr(self._local, "conn") or self._local.conn is None:
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")       # concurrent reads + writes
            conn.execute("PRAGMA synchronous=NORMAL")     # safe but fast
            conn.execute("PRAGMA cache_size=-64000")      # 64 MB page cache
            conn.execute("PRAGMA temp_store=MEMORY")
            self._local.conn = conn
        return self._local.conn

    def _setup(self):
        c = self._conn()
        c.executescript("""
            CREATE TABLE IF NOT EXISTS pages (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                url         TEXT    NOT NULL UNIQUE,
                title       TEXT    DEFAULT '',
                body        TEXT    DEFAULT '',
                depth       INTEGER DEFAULT 0,
                status_code INTEGER DEFAULT 200,
                crawled_at  INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS frontier (
                url     TEXT PRIMARY KEY,
                depth   INTEGER DEFAULT 0,
                status  TEXT    DEFAULT 'pending',
                added_at INTEGER DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_frontier_status
                ON frontier(status);

            -- FTS5 full-text search index
            CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts
            USING fts5(
                url     UNINDEXED,
                title,
                body,
                content='pages',
                content_rowid='id',
                tokenize='porter unicode61'
            );

            -- Keep FTS in sync via triggers
            CREATE TRIGGER IF NOT EXISTS pages_ai
            AFTER INSERT ON pages BEGIN
                INSERT INTO pages_fts(rowid, url, title, body)
                VALUES (new.id, new.url, new.title, new.body);
            END;

            CREATE TRIGGER IF NOT EXISTS pages_ad
            AFTER DELETE ON pages BEGIN
                INSERT INTO pages_fts(pages_fts, rowid, url, title, body)
                VALUES ('delete', old.id, old.url, old.title, old.body);
            END;

            CREATE TRIGGER IF NOT EXISTS pages_au
            AFTER UPDATE ON pages BEGIN
                INSERT INTO pages_fts(pages_fts, rowid, url, title, body)
                VALUES ('delete', old.id, old.url, old.title, old.body);
                INSERT INTO pages_fts(rowid, url, title, body)
                VALUES (new.id, new.url, new.title, new.body);
            END;
        """)
        c.commit()
        log.info(f"Database initialised at {self.db_path}")

    # ── Frontier operations ───────────────────────────────────────────────────

    def enqueue_url(self, url: str, depth: int):
        try:
            self._conn().execute(
                "INSERT OR IGNORE INTO frontier(url, depth, status, added_at) VALUES(?,?,?,?)",
                (url, depth, "pending", int(time.time()))
            )
            self._conn().commit()
        except sqlite3.Error as e:
            log.warning(f"enqueue_url error: {e}")

    def mark_crawled(self, url: str, status: str = "ok"):
        try:
            self._conn().execute(
                "UPDATE frontier SET status=? WHERE url=?",
                (status, url)
            )
            self._conn().commit()
        except sqlite3.Error as e:
            log.warning(f"mark_crawled error: {e}")

    def get_pending_urls(self) -> list[tuple[str, int]]:
        cur = self._conn().execute(
            "SELECT url, depth FROM frontier WHERE status='pending' ORDER BY depth ASC LIMIT 100000"
        )
        return [(row["url"], row["depth"]) for row in cur.fetchall()]

    def is_seen(self, url: str) -> bool:
        cur = self._conn().execute(
            "SELECT 1 FROM frontier WHERE url=? LIMIT 1", (url,)
        )
        return cur.fetchone() is not None

    # ── Indexing ──────────────────────────────────────────────────────────────

    def index_page(self, url: str, title: str, body: str, depth: int, status_code: int):
        try:
            self._conn().execute(
                """INSERT INTO pages(url, title, body, depth, status_code, crawled_at)
                   VALUES(?,?,?,?,?,?)
                   ON CONFLICT(url) DO UPDATE SET
                       title=excluded.title,
                       body=excluded.body,
                       status_code=excluded.status_code,
                       crawled_at=excluded.crawled_at""",
                (url, title, body, depth, status_code, int(time.time()))
            )
            self._conn().commit()
        except sqlite3.Error as e:
            log.warning(f"index_page error for {url}: {e}")

    # ── Search ────────────────────────────────────────────────────────────────

    def search(
        self,
        query: str,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[int, list[dict]]:
        """
        Full-text search using FTS5 BM25 ranking.
        Returns (total_count, list_of_results).
        Each result: {url, title, snippet, rank, crawled_at}
        """
        try:
            # Sanitize query slightly
            safe_q = query.replace('"', '""')

            # Count
            count_cur = self._conn().execute(
                "SELECT COUNT(*) FROM pages_fts WHERE pages_fts MATCH ?",
                (safe_q,)
            )
            total = count_cur.fetchone()[0]

            # Results with snippet
            cur = self._conn().execute(
                """
                SELECT
                    p.url,
                    p.title,
                    snippet(pages_fts, 2, '<b>', '</b>', '…', 32) AS snippet,
                    pages_fts.rank,
                    p.crawled_at
                FROM pages_fts
                JOIN pages p ON p.id = pages_fts.rowid
                WHERE pages_fts MATCH ?
                ORDER BY pages_fts.rank
                LIMIT ? OFFSET ?
                """,
                (safe_q, limit, offset)
            )
            rows = [dict(r) for r in cur.fetchall()]
            return total, rows

        except sqlite3.OperationalError as e:
            log.warning(f"search error: {e}")
            return 0, []

    # ── Stats ─────────────────────────────────────────────────────────────────

    def stats(self) -> dict:
        c = self._conn()
        pages_total   = c.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
        frontier_total = c.execute("SELECT COUNT(*) FROM frontier").fetchone()[0]
        frontier_done  = c.execute("SELECT COUNT(*) FROM frontier WHERE status='ok'").fetchone()[0]
        frontier_err   = c.execute("SELECT COUNT(*) FROM frontier WHERE status LIKE 'error%' OR status='timeout'").fetchone()[0]
        return {
            "indexed_pages":    pages_total,
            "frontier_total":   frontier_total,
            "frontier_done":    frontier_done,
            "frontier_errors":  frontier_err,
            "frontier_pending": frontier_total - frontier_done - frontier_err,
        }

    def close(self):
        if hasattr(self._local, "conn") and self._local.conn:
            self._local.conn.close()
            self._local.conn = None