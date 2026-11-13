"""SQLite audit and durable single-attempt reservation, owned by one local process."""

import fcntl
import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, cast
from uuid import uuid4

from packages.operations.models import Mode, Status, encode

SCHEMA = """
CREATE TABLE settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    mode TEXT NOT NULL, epoch INTEGER NOT NULL
);
INSERT INTO settings VALUES (1, 'PROPOSAL_ONLY', 0);
CREATE TABLE actions (
    id TEXT PRIMARY KEY, status TEXT NOT NULL,
    proposal TEXT NOT NULL, context TEXT NOT NULL, policy TEXT NOT NULL,
    epoch INTEGER NOT NULL, deadline REAL NOT NULL, intent TEXT UNIQUE NOT NULL
);
CREATE TABLE approvals (
    action_id TEXT PRIMARY KEY REFERENCES actions(id),
    record TEXT NOT NULL, deadline REAL NOT NULL, consumed_utc TEXT
);
CREATE TABLE attempts (
    action_id TEXT PRIMARY KEY REFERENCES actions(id),
    instance TEXT NOT NULL, request_revision INTEGER NOT NULL,
    scan INTEGER NOT NULL, monotonic REAL NOT NULL, magnitude REAL,
    reconciled INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE audit (
    sequence INTEGER PRIMARY KEY, action_id TEXT REFERENCES actions(id),
    event_id TEXT UNIQUE NOT NULL, utc TEXT NOT NULL, event TEXT NOT NULL, details TEXT NOT NULL
);
CREATE INDEX action_events ON audit(action_id, sequence);
PRAGMA user_version = 1;
"""


class Ledger:
    def __init__(self, root: Path) -> None:
        if root.is_symlink():
            raise ValueError("operations directory must not be a symlink")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        stat = root.stat()
        if stat.st_uid != os.geteuid() or stat.st_mode & 0o077:
            raise PermissionError("operations directory must be owned by the operator and private")
        self.owner: IO[bytes] = (root / "owner.lock").open("a+b")
        try:
            fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.owner.close()
            raise RuntimeError("another simulation owner is using this ledger") from None
        try:
            self.db = sqlite3.connect(root / "operations.sqlite3", isolation_level=None)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA foreign_keys = ON")
            self.db.execute("PRAGMA journal_mode = WAL")
            self.db.execute("PRAGMA synchronous = FULL")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                self.db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nCOMMIT;")
            elif version != 1:
                raise RuntimeError("unsupported operations ledger schema")
        except BaseException:
            if hasattr(self, "db"):
                self.db.close()
            self.owner.close()
            raise

    def close(self) -> None:
        self.db.close()
        self.owner.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def event(
        self, action_id: str | None, event: str, details: dict[str, object], now: datetime
    ) -> str:
        identity = str(uuid4())
        self.db.execute(
            "INSERT INTO audit(action_id,event_id,utc,event,details) VALUES(?,?,?,?,?)",
            (action_id, identity, now.astimezone(UTC).isoformat(), event, encode(details)),
        )
        return identity

    def transition(
        self, action_id: str, status: Status, details: dict[str, object], now: datetime
    ) -> None:
        self.db.execute("UPDATE actions SET status = ? WHERE id = ?", (status, action_id))
        self.event(action_id, status.value, details, now)

    def action(self, identity: str) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM actions WHERE id = ?", (identity,)).fetchone()
        if row is None:
            raise ValueError("unknown proposal")
        return cast(sqlite3.Row, row)

    def mode(self) -> tuple[Mode, int]:
        row = self.db.execute("SELECT mode, epoch FROM settings WHERE id = 1").fetchone()
        return Mode(row["mode"]), int(row["epoch"])

    def audit(self, identity: str | None = None) -> list[dict[str, object]]:
        query = "SELECT * FROM audit"
        args = () if identity is None else (identity,)
        if identity is not None:
            query += " WHERE action_id = ?"
        return [
            {**dict(row), "details": cast(object, json.loads(row["details"]))}
            for row in self.db.execute(query + " ORDER BY sequence", args)
        ]
