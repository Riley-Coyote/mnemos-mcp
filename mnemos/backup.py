"""Verified, private SQLite backup and restore operations."""

from __future__ import annotations

import hashlib
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path, PurePath
from typing import Any
from urllib.parse import quote_from_bytes

from .file_security import secure_directory, secure_file


class RestoreDidNotHold(RuntimeError):
    """A restore whose result, read back through a fresh connection, is not
    the backup's memory."""

    def __init__(self, differs: str, safety_backup: str | None) -> None:
        super().__init__(f"The restore didn't hold: {differs}")
        self.differs = differs
        self.safety_backup = safety_backup


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def _remove_sidecars(path: Path) -> None:
    """Remove transient SQLite files belonging to a closed private copy."""

    for suffix in ("-wal", "-shm"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)


def _open_read_only(path: PurePath) -> sqlite3.Connection:
    """Quote literal file names before adding SQLite URI options."""
    # Keep a Windows UNC server in the path. SQLite rejects a remote URI authority.
    filename = quote_from_bytes(os.fsencode(path))
    return sqlite3.connect(f"file:{filename}?mode=ro", uri=True)


def check_database(path: str | Path) -> dict[str, Any]:
    """Open a database read-only and run SQLite's complete integrity check."""
    db_path = Path(path).expanduser().resolve()
    if not db_path.is_file():
        raise FileNotFoundError(f"Database not found: {db_path}")
    conn = _open_read_only(db_path)
    try:
        rows = [row[0] for row in conn.execute("PRAGMA integrity_check").fetchall()]
        if rows != ["ok"]:
            raise RuntimeError("SQLite integrity check failed: " + "; ".join(rows[:10]))
        tables = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
        ).fetchone()[0]
        engrams = 0
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='engrams'"
        ).fetchone():
            engrams = conn.execute("SELECT COUNT(*) FROM engrams").fetchone()[0]
        schema_version = None
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"
        ).fetchone():
            row = conn.execute(
                "SELECT value FROM meta WHERE key='schema_version'"
            ).fetchone()
            schema_version = row[0] if row else None
        return {
            "path": str(db_path),
            "integrity": "ok",
            "size_bytes": db_path.stat().st_size,
            "tables": tables,
            "engrams": engrams,
            "schema_version": schema_version,
        }
    finally:
        conn.close()


def create_backup(
    source: str | Path,
    destination: str | Path | None = None,
    *,
    source_connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Create an online SQLite backup, then verify it before returning."""
    source_path = Path(source).expanduser().resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"Database not found: {source_path}")
    check_database(source_path)

    if destination is None:
        backup_dir = source_path.parent / "backups"
        destination_path = backup_dir / f"{source_path.stem}-{_stamp()}.db"
    else:
        destination_path = Path(destination).expanduser().resolve()
    if destination_path.exists():
        raise FileExistsError(f"Backup already exists: {destination_path}")

    secure_directory(destination_path.parent)
    temp_path = destination_path.with_name(
        f".{destination_path.name}.{os.getpid()}.tmp"
    )
    destination_conn = sqlite3.connect(str(temp_path))
    opened_source = source_connection is None
    source_conn = source_connection or sqlite3.connect(str(source_path))
    try:
        source_conn.backup(destination_conn)
        destination_conn.commit()
    finally:
        destination_conn.close()
        if opened_source:
            source_conn.close()

    secure_file(temp_path)
    try:
        verified = check_database(temp_path)
        # Opening a WAL-format copy for verification can create empty helper
        # files. The copy is closed and private here; carry only the complete
        # database into its final name rather than leaving .tmp/final debris.
        _remove_sidecars(temp_path)
        os.replace(temp_path, destination_path)
        secure_file(destination_path)
    except Exception:
        temp_path.unlink(missing_ok=True)
        _remove_sidecars(temp_path)
        raise
    verified["path"] = str(destination_path)
    verified["size_bytes"] = destination_path.stat().st_size
    return verified


def restore_backup(
    backup: str | Path,
    destination: str | Path,
    *,
    replace: bool = False,
) -> dict[str, Any]:
    """Atomically restore a verified backup, preserving the current database."""
    backup_path = Path(backup).expanduser().resolve()
    destination_path = Path(destination).expanduser().resolve()
    check_database(backup_path)
    if destination_path.exists() and not replace:
        raise FileExistsError(
            f"Destination exists: {destination_path}. Pass --force to replace it."
        )

    safety_backup = None
    if destination_path.exists():
        safety_backup = create_backup(destination_path)

    if destination_path.exists():
        # Into the live file through SQLite's backup, not a file swap: a swapped
        # file under an open connection is overruled by that connection's old WAL,
        # and the restore is silently undone.
        source_conn = _open_read_only(backup_path)
        destination_conn = sqlite3.connect(str(destination_path))
        try:
            destination_conn.execute("PRAGMA busy_timeout = 5000")
            source_conn.backup(destination_conn)
            destination_conn.commit()
        finally:
            source_conn.close()
            destination_conn.close()
        secure_file(destination_path)
    else:
        secure_directory(destination_path.parent)
        temp_path = destination_path.with_name(
            f".{destination_path.name}.{os.getpid()}.restore.tmp"
        )
        source_conn = _open_read_only(backup_path)
        destination_conn = sqlite3.connect(str(temp_path))
        try:
            source_conn.backup(destination_conn)
            destination_conn.commit()
        finally:
            source_conn.close()
            destination_conn.close()
        secure_file(temp_path)
        try:
            check_database(temp_path)
            os.replace(temp_path, destination_path)
            secure_file(destination_path)
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise

    safety_path = safety_backup["path"] if safety_backup else None
    result = check_database(destination_path)
    expected = _restore_marks(backup_path)
    found = _restore_marks(destination_path)
    differs = [
        f"{name} is {found[name]!r}, the backup has {expected[name]!r}"
        for name in expected
        if found[name] != expected[name]
    ]
    if differs:
        raise RestoreDidNotHold("; ".join(differs), safety_path)
    result["safety_backup"] = safety_path
    return result


# The tables that hold the agent's memory: a restore must carry each exactly.
_RESTORE_TABLES = (
    "engrams", "hypomnema_entries", "beliefs", "reflection_queue",
    "journal_entries", "notes", "lived_days",
)


def _restore_marks(path: Path) -> dict[str, Any]:
    """What a restore must carry, read through a fresh read-only connection:
    for each table that holds the agent's memory, its row count and a digest of
    every row, so a restore that undid even one change (a forget that only
    archived a row) is caught, not just one that lost rows."""
    conn = _open_read_only(path)
    try:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        marks: dict[str, Any] = {}
        for table in _RESTORE_TABLES:
            if table not in tables:
                marks[table] = None
                continue
            rows = sorted(
                repr(tuple(row))
                for row in conn.execute(f"SELECT * FROM {table}")  # nosec B608
            )
            digest = hashlib.sha256("\n".join(rows).encode()).hexdigest()[:16]
            marks[table] = f"{len(rows)} rows, {digest}"
        return marks
    finally:
        conn.close()
