"""Short synchronous SQLite transactions; one process, one connection, no await in transactions."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from bot.domain import TEHRAN, Claim, content_hash, now_utc
from bot.lock import ProcessLock

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS incoming (
 id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
 source_name TEXT NOT NULL, source_link TEXT NOT NULL, text TEXT NOT NULL,
 published TEXT NOT NULL, received TEXT NOT NULL, fingerprint TEXT NOT NULL,
 trusted INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
 attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0,
 UNIQUE(source_id, message_id, fingerprint)
);
CREATE INDEX IF NOT EXISTS incoming_state ON incoming(state,next_attempt,id);
CREATE TABLE IF NOT EXISTS processed (
 fingerprint TEXT NOT NULL, day TEXT NOT NULL, trusted INTEGER NOT NULL,
 PRIMARY KEY(fingerprint, day, trusted)
);
CREATE TABLE IF NOT EXISTS facts (
 id INTEGER PRIMARY KEY, semantic_key TEXT NOT NULL, payload TEXT NOT NULL,
 day TEXT NOT NULL, status TEXT NOT NULL, trusted INTEGER NOT NULL,
 source_id INTEGER NOT NULL, source_name TEXT NOT NULL, source_link TEXT NOT NULL,
 received TEXT NOT NULL, published TEXT NOT NULL, correction INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS facts_key ON facts(semantic_key,id);
CREATE INDEX IF NOT EXISTS facts_day ON facts(day);
CREATE TABLE IF NOT EXISTS outbox (
 id INTEGER PRIMARY KEY, kind TEXT NOT NULL, fact_ids TEXT NOT NULL DEFAULT '[]',
 text TEXT, destination INTEGER, created TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
 attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0,
 telegram_message_id INTEGER, error TEXT
);
CREATE INDEX IF NOT EXISTS outbox_state ON outbox(state,next_attempt,id);
CREATE TABLE IF NOT EXISTS budgets (bucket TEXT PRIMARY KEY, calls INTEGER NOT NULL);
"""


class Store:
    def __init__(self, path: str):
        self.lock = None
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            self.lock = ProcessLock(Path(str(Path(path).resolve()) + '.lock'))
        try:
            self.db = sqlite3.connect(path, isolation_level=None)
            self.db.row_factory = sqlite3.Row
            self.db.executescript(SCHEMA)
            # Recovery runs only after acquiring the process lock, never alongside a live worker.
            self.db.execute("UPDATE incoming SET state='pending' WHERE state='processing'")
            self.db.execute("UPDATE outbox SET state='uncertain',error='restart_during_send' WHERE state='sending'")
        except BaseException:
            if hasattr(self, 'db'):
                self.db.close()
            if self.lock:
                self.lock.close()
            raise

    def close(self):
        try:
            self.db.close()
        finally:
            if self.lock:
                self.lock.close()

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        else:
            self.db.execute("COMMIT")

    def get(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set(self, key: str, value):
        self.db.execute(
            "INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )

    def ingest(
        self,
        *,
        source_id: int,
        message_id: int,
        source_name: str,
        source_link: str,
        text: str,
        published: str,
        trusted: bool,
        limit: int,
    ) -> bool:
        if (
            self.db.execute(
                "SELECT count(*) FROM incoming WHERE state IN ('pending','processing')"
            ).fetchone()[0]
            >= limit
        ):
            return False
        cursor = self.db.execute(
            "INSERT OR IGNORE INTO incoming(source_id,message_id,source_name,source_link,text,published,received,fingerprint,trusted) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                source_id,
                message_id,
                source_name[:160],
                source_link,
                text[:12000],
                published,
                now_utc().isoformat(),
                content_hash(text),
                int(trusted),
            ),
        )
        return cursor.rowcount > 0

    def take_incoming(self):
        with self.transaction():
            row = self.db.execute(
                "SELECT * FROM incoming WHERE state='pending' AND next_attempt<=? ORDER BY id LIMIT 1",
                (now_utc().timestamp(),),
            ).fetchone()
            if row:
                self.db.execute(
                    "UPDATE incoming SET state='processing',attempts=attempts+1 WHERE id=?",
                    (row["id"],),
                )
            return row

    def already_processed(self, row) -> bool:
        day = datetime.fromisoformat(row["published"]).astimezone(TEHRAN).date().isoformat()
        return bool(
            self.db.execute(
                "SELECT 1 FROM processed WHERE fingerprint=? AND day=? AND trusted=?",
                (row["fingerprint"], day, row["trusted"]),
            ).fetchone()
        )

    def finish(self, row, claims: list[Claim]):
        with self.transaction():
            new_ids = []
            for claim in claims:
                previous = self.db.execute(
                    "SELECT * FROM facts WHERE semantic_key=? ORDER BY id DESC LIMIT 1",
                    (claim.key,),
                ).fetchone()
                if (
                    previous
                    and previous["received"] > row["received"]
                    and previous["trusted"] >= row["trusted"]
                ):
                    # Retried older input must not undo a newer decision already published.
                    continue
                if (
                    previous
                    and previous["published"] > row["published"]
                    and previous["trusted"] >= row["trusted"]
                ):
                    continue
                if (
                    previous
                    and previous["status"] == claim.status
                    and previous["trusted"] >= row["trusted"]
                ):
                    continue
                # An unverified repost cannot replace a verified official decision.
                if previous and previous["trusted"] and not row["trusted"]:
                    continue
                cur = self.db.execute(
                    "INSERT INTO facts(semantic_key,payload,day,status,trusted,source_id,source_name,source_link,received,published,correction) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        claim.key,
                        claim.model_dump_json(),
                        claim.day.isoformat(),
                        claim.status,
                        row["trusted"],
                        row["source_id"],
                        row["source_name"],
                        row["source_link"],
                        row["received"],
                        row["published"],
                        int(bool(previous and previous["status"] != claim.status)),
                    ),
                )
                new_ids.append(cur.lastrowid)
            if new_ids:
                self.db.execute(
                    "INSERT INTO outbox(kind,fact_ids,created) VALUES ('news',?,?)",
                    (json.dumps(new_ids), now_utc().isoformat()),
                )
            day = datetime.fromisoformat(row["published"]).astimezone(TEHRAN).date().isoformat()
            self.db.execute(
                "INSERT OR IGNORE INTO processed VALUES (?,?,?)",
                (row["fingerprint"], day, row["trusted"]),
            )
            self.db.execute("UPDATE incoming SET state='done',text='' WHERE id=?", (row["id"],))

    def discard(self, row):
        self.db.execute("UPDATE incoming SET state='discarded',text='' WHERE id=?", (row["id"],))

    def retry_incoming(self, row):
        if row["attempts"] >= 4:
            self.db.execute("UPDATE incoming SET state='failed',text='' WHERE id=?", (row["id"],))
        else:
            delay = min(900, 30 * 2 ** row["attempts"])
            self.db.execute(
                "UPDATE incoming SET state='pending',next_attempt=? WHERE id=?",
                (now_utc().timestamp() + delay, row["id"]),
            )

    def defer_incoming(self, row, seconds: int = 30):
        self.db.execute("UPDATE incoming SET state='pending',attempts=max(0,attempts-1),next_attempt=? WHERE id=?", (now_utc().timestamp() + seconds, row['id']))

    def budget_usage(self):
        bucket = now_utc().strftime('%Y%m%d%H')
        return dict(self.db.execute('SELECT bucket,calls FROM budgets WHERE bucket IN (?,?)', (bucket, bucket + ':chat')).fetchall())

    def facts(self, day: str | None = None):
        query = "SELECT * FROM facts WHERE id IN (SELECT max(id) FROM facts GROUP BY semantic_key)"
        args = ()
        if day:
            query += " AND day=?"
            args = (day,)
        return self.db.execute(query + " ORDER BY day,received,id", args).fetchall()

    def facts_by_ids(self, values: list[int]):
        if not values:
            return []
        return self.db.execute(
            f"SELECT * FROM facts WHERE id IN ({','.join('?' for _ in values)}) ORDER BY id", values
        ).fetchall()

    def enqueue_report(self, slot: str, texts: list[str], fact_ids: list[int] | None = None):
        with self.transaction():
            if self.get("report_slot") == slot:
                return
            for text in texts:
                self.db.execute(
                    "INSERT INTO outbox(kind,text,created,fact_ids) VALUES ('report',?,?,?)",
                    (text, now_utc().isoformat(), json.dumps(fact_ids or [])),
                )
            self.set("report_slot", slot)

    def pending_outbox(self):
        return self.db.execute(
            "SELECT * FROM outbox WHERE state='pending' AND next_attempt<=? ORDER BY id LIMIT 12",
            (now_utc().timestamp(),),
        ).fetchall()

    def prepare_batch(self, rows, text: str, destination: int) -> int:
        """Coalesce into a durable ready-to-send entry before any network operation."""
        with self.transaction():
            for row in rows:
                self.db.execute("UPDATE outbox SET state='batched' WHERE id=?", (row["id"],))
            cur = self.db.execute(
                "INSERT INTO outbox(kind,text,destination,created,fact_ids) VALUES ('report_delivery',?,?,?,?)",
                (
                    text,
                    destination,
                    rows[0]["created"],
                    rows[0]["fact_ids"] if len(rows) == 1 else "[]",
                ),
            )
            return cur.lastrowid

    def mark_sending(self, oid: int):
        self.db.execute("UPDATE outbox SET state='sending',attempts=attempts+1 WHERE id=?", (oid,))

    def fact_is_current(self, fact) -> bool:
        latest = self.db.execute(
            "SELECT max(id) FROM facts WHERE semantic_key=?", (fact["semantic_key"],)
        ).fetchone()[0]
        return latest == fact["id"]

    def sent(self, oid: int, message_id: int):
        self.db.execute(
            "UPDATE outbox SET state='sent',telegram_message_id=?,error=NULL WHERE id=?",
            (message_id, oid),
        )

    def failed_send(self, oid: int, state: str, reason: str, delay: float = 0):
        self.db.execute(
            "UPDATE outbox SET state=?,error=?,next_attempt=? WHERE id=?",
            (state, reason, now_utc().timestamp() + delay, oid),
        )

    def use_budget(self, hourly_limit: int, chat_limit: int, chat: bool) -> bool:
        bucket = now_utc().strftime("%Y%m%d%H")
        with self.transaction():
            for key, limit in [(bucket, hourly_limit)] + (
                [(bucket + ":chat", chat_limit)] if chat else []
            ):
                row = self.db.execute("SELECT calls FROM budgets WHERE bucket=?", (key,)).fetchone()
                if row and row[0] >= limit:
                    return False
            for key in [bucket] + ([bucket + ":chat"] if chat else []):
                self.db.execute(
                    "INSERT INTO budgets VALUES (?,1) ON CONFLICT(bucket) DO UPDATE SET calls=calls+1",
                    (key,),
                )
        return True

    def counts(self) -> dict:
        return {
            "incoming": dict(
                self.db.execute("SELECT state,count(*) FROM incoming GROUP BY state").fetchall()
            ),
            "outbox": dict(
                self.db.execute("SELECT state,count(*) FROM outbox GROUP BY state").fetchall()
            ),
        }

    def uncertain(self):
        return self.db.execute(
            "SELECT id,error,created FROM outbox WHERE state='uncertain' ORDER BY id DESC LIMIT 20"
        ).fetchall()

    def resolve(self, oid: int, retry: bool):
        return self.db.execute(
            "UPDATE outbox SET state=?,next_attempt=0 WHERE id=? AND state='uncertain'",
            ("pending" if retry else "dismissed", oid),
        ).rowcount

    def cleanup(self):
        cutoff = (now_utc() - timedelta(days=7)).isoformat()
        self.db.execute(
            "DELETE FROM incoming WHERE received<? AND state NOT IN ('pending','processing')",
            (cutoff,),
        )
        self.db.execute("DELETE FROM processed WHERE day<?", (cutoff[:10],))
        self.db.execute(
            "DELETE FROM facts WHERE day<?", ((now_utc() - timedelta(days=30)).date().isoformat(),)
        )
        self.db.execute(
            "DELETE FROM outbox WHERE created<? AND state NOT IN ('pending','sending','uncertain')",
            (cutoff,),
        )
        self.db.execute(
            "DELETE FROM budgets WHERE bucket<?",
            ((now_utc() - timedelta(days=2)).strftime("%Y%m%d%H"),),
        )
