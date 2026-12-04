"""The state database: which files each rule has already handled, and run results.

SQLite (state.db in the data folder) rather than JSON because the UI and the
scheduled run are separate processes that can both write, and SQLite handles
that locking for us.

Why a ledger at all: deciding "is this file new?" by reading it is not an option
- OneDrive and Desktop Connector files are usually online-only placeholders, and
reading one downloads the whole thing. Size + modified time come free from the
directory listing, so a file is "already handled" when its size and modified time
match what was recorded the last time this rule copied it.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional

from librarian import paths

_SCHEMA = """
CREATE TABLE IF NOT EXISTS handled (
    rule_id     TEXT NOT NULL,
    source_path TEXT NOT NULL,
    size        INTEGER NOT NULL,
    mtime_ns    INTEGER NOT NULL,
    dest_path   TEXT NOT NULL,
    action      TEXT NOT NULL,
    handled_at  TEXT NOT NULL,
    fingerprint TEXT,
    PRIMARY KEY (rule_id, source_path)
);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id     TEXT NOT NULL,
    run_id      TEXT NOT NULL,
    trigger     TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    status      TEXT NOT NULL,
    copied      INTEGER NOT NULL DEFAULT 0,
    moved       INTEGER NOT NULL DEFAULT 0,
    skipped     INTEGER NOT NULL DEFAULT 0,
    failed      INTEGER NOT NULL DEFAULT 0,
    bytes       INTEGER NOT NULL DEFAULT 0,
    message     TEXT
);
CREATE INDEX IF NOT EXISTS runs_by_rule ON runs (rule_id, id);
"""


class Ledger:
    """Thin wrapper over state.db. Opens a connection per call - calls are rare
    (once per file handled), and it keeps the class safe to use from any thread."""

    def __init__(self, path: Optional[Path] = None):
        """Open (creating if needed) the database."""
        self.path = Path(path) if path else paths.data_dir() / "state.db"
        with closing(self._connect()) as db, db:
            db.executescript(_SCHEMA)
            # Upgrade databases created before 'fingerprint' existed. Old rows
            # get NULL, which never matches, so those files are simply
            # re-checked against the destination once - safe, not lossy.
            columns = {row["name"] for row in db.execute("PRAGMA table_info(handled)")}
            if "fingerprint" not in columns:
                db.execute("ALTER TABLE handled ADD COLUMN fingerprint TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS handled_by_dest ON handled (rule_id, dest_path)")

    def _connect(self) -> sqlite3.Connection:
        """A connection that waits up to 30 s for the other process's write lock."""
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _key(source_path: str) -> str:
        """Windows paths are case-insensitive; store them that way."""
        return source_path.lower()

    def get_handled(self, rule_id: str, source_path: str) -> Optional[sqlite3.Row]:
        """The last record of this rule handling this file, or None."""
        with closing(self._connect()) as db:
            return db.execute(
                "SELECT * FROM handled WHERE rule_id=? AND source_path=?",
                (rule_id, self._key(source_path)),
            ).fetchone()

    def mark_handled(self, rule_id: str, source_path: str, size: int, mtime_ns: int,
                     dest_path: str, action: str, fingerprint: str) -> None:
        """Remember that this exact version of the file has been dealt with.

        fingerprint captures the rule settings that decided where the file went
        (see engine.rule_fingerprint). If the user later edits those settings,
        the record stops matching - otherwise a copy rule edited into a move
        rule would delete originals on the strength of copies made elsewhere.
        """
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO handled (rule_id, source_path, size, mtime_ns, dest_path,"
                " action, handled_at, fingerprint) VALUES (?,?,?,?,?,?,?,?)",
                (rule_id, self._key(source_path), size, mtime_ns, dest_path, action,
                 datetime.now().isoformat(timespec="seconds"), fingerprint),
            )

    def outputs(self, rule_id: str) -> set:
        """Lower-cased paths of every file this rule has written.

        Used to stop a rule from picking up its own output when the destination
        is (inside) the source - otherwise "{name} copy" in the same folder
        would make "a copy copy copy.mp4" one run at a time.
        """
        with closing(self._connect()) as db:
            rows = db.execute("SELECT dest_path FROM handled WHERE rule_id=?", (rule_id,)).fetchall()
        return {row["dest_path"].lower() for row in rows}

    def forget_rule(self, rule_id: str) -> int:
        """Drop a rule's file memory (on delete, or "Reset history"). Returns rows removed."""
        with closing(self._connect()) as db, db:
            return db.execute("DELETE FROM handled WHERE rule_id=?", (rule_id,)).rowcount

    def record_run(self, rule_id: str, run_id: str, trigger: str, started_at: datetime,
                   status: str, copied: int, moved: int, skipped: int, failed: int,
                   bytes_done: int, message: str) -> None:
        """Store the outcome of one rule in one run."""
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT INTO runs (rule_id, run_id, trigger, started_at, finished_at, status,"
                " copied, moved, skipped, failed, bytes, message) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (rule_id, run_id, trigger, started_at.isoformat(timespec="seconds"),
                 datetime.now().isoformat(timespec="seconds"), status,
                 copied, moved, skipped, failed, bytes_done, message),
            )
            # Keep the table from growing forever: 200 runs per rule is months of history.
            db.execute(
                "DELETE FROM runs WHERE rule_id=? AND id NOT IN "
                "(SELECT id FROM runs WHERE rule_id=? ORDER BY id DESC LIMIT 200)",
                (rule_id, rule_id),
            )

    def last_runs(self) -> Dict[str, dict]:
        """Most recent run per rule, keyed by rule ID, for the main table."""
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM runs WHERE id IN (SELECT MAX(id) FROM runs GROUP BY rule_id)"
            ).fetchall()
        return {row["rule_id"]: dict(row) for row in rows}
