"""Read an operator-exported Phase 10 SQLite snapshot without opening its control socket."""

import json
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path


def snapshot(path: Path, limit: int, before: int | None) -> dict[str, object]:
    if not path.is_file():
        return {"available": False, "proposals": [], "audit": []}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("unsupported operations export")
        mode = db.execute("SELECT mode, epoch FROM settings WHERE id = 1").fetchone()
        actions = db.execute(
            "SELECT id,status,proposal,policy FROM actions ORDER BY rowid DESC LIMIT ?", (limit,)
        )
        logs = db.execute(
            "SELECT sequence,action_id,utc,event,details FROM audit "
            "WHERE (? IS NULL OR sequence < ?) ORDER BY sequence DESC LIMIT ?",
            (before, before, limit),
        )
        return {
            "available": True,
            "export_mtime": datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(),
            "mode": dict(mode),
            "proposals": [
                {
                    **dict(row),
                    "proposal": json.loads(row["proposal"]),
                    "policy": json.loads(row["policy"]),
                }
                for row in actions
            ],
            "audit": [{**dict(row), "details": json.loads(row["details"])} for row in logs],
        }


def export(source: Path, destination: Path, group: int | None = None) -> None:
    """Publish an atomic backup of the owner ledger, including committed WAL records."""
    if source.resolve() == destination.resolve():
        raise ValueError("export must use a separate destination")
    staged = destination.with_name(f".{destination.name}.tmp")
    with staged.open("xb"):
        pass
    try:
        with (
            closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as owner,
            closing(sqlite3.connect(staged)) as copy,
        ):
            if owner.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ValueError("unsupported operations ledger")
            owner.backup(copy)
            copy.execute("PRAGMA journal_mode=DELETE")
        if group is not None:
            os.chown(staged, -1, group)
        staged.chmod(0o440)
        staged.replace(destination)
    finally:
        staged.unlink(missing_ok=True)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("owner_ledger", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--group", type=int, help="assign this reader GID before publishing")
    arguments = parser.parse_args()
    export(arguments.owner_ledger, arguments.destination, arguments.group)
