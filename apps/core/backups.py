"""Copies of the database (and the uploads), kept on a rota, and a drill that restores one.

The rota keeps the newest copy of each of the last `daily` days, `weekly` ISO weeks and
`monthly` months; anything else in the folder that this made is removed. Works for SQLite
(the backup API, gzipped), PostgreSQL (`pg_dump -Fc`) and MySQL (`mysqldump`, gzipped).
"""

import gzip
import os
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.db import connection
from django.utils import timezone

STAMP = "%Y%m%d-%H%M%S"
SUFFIX = {"sqlite": ".sqlite3.gz", "postgresql": ".pgdump", "mysql": ".sql.gz"}


class BackupError(RuntimeError):
    pass


def folder():
    path = Path(getattr(settings, "BACKUP_DIR", settings.BASE_DIR / "backups"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def _db():
    return connection.settings_dict


def _run(command, env=None, output=None):
    try:
        subprocess.run(command, check=True, env={**os.environ, **(env or {})}, stdout=output)
    except FileNotFoundError as exc:
        raise BackupError(f"{command[0]} is not installed on this machine.") from exc
    except subprocess.CalledProcessError as exc:
        raise BackupError(f"{command[0]} failed with exit code {exc.returncode}.") from exc


def make(media=False):
    """Write a copy of the database now; and of the uploads, if asked. Returns the paths."""
    vendor, db = connection.vendor, connection.settings_dict
    stamp = timezone.now().strftime(STAMP)
    target = folder() / f"db-{stamp}{SUFFIX.get(vendor, '.dump')}"
    if vendor == "sqlite":
        with tempfile.TemporaryDirectory() as scratch:
            copy = Path(scratch) / "copy.sqlite3"
            # Through Django's own connection, so a database in memory (the tests) works too.
            # SQLite cannot copy itself from inside its own open transaction: it would wait forever.
            if connection.in_atomic_block:
                raise BackupError("A copy cannot be taken from inside a transaction.")
            connection.ensure_connection()
            dest = sqlite3.connect(copy)
            with dest:
                connection.connection.backup(dest)
            dest.close()
            with open(copy, "rb") as raw, gzip.open(target, "wb") as packed:
                shutil.copyfileobj(raw, packed)
    elif vendor == "postgresql":
        _run(
            [
                "pg_dump",
                "-Fc",
                "-f",
                str(target),
                "-h",
                db.get("HOST") or "localhost",
                "-p",
                str(db.get("PORT") or 5432),
                "-U",
                db["USER"],
                db["NAME"],
            ],
            env={"PGPASSWORD": db.get("PASSWORD", "")},
        )
    elif vendor == "mysql":
        with gzip.open(target, "wb") as packed:
            _run(
                [
                    "mysqldump",
                    "--single-transaction",
                    "-h",
                    db.get("HOST") or "localhost",
                    "-P",
                    str(db.get("PORT") or 3306),
                    "-u",
                    db["USER"],
                    db["NAME"],
                ],
                env={"MYSQL_PWD": db.get("PASSWORD", "")},
                output=packed,
            )
    else:
        raise BackupError(f"No backup for a {vendor} database.")
    made = [target]
    if media and Path(settings.MEDIA_ROOT).is_dir():
        archive = folder() / f"media-{stamp}.tar.gz"
        with tarfile.open(archive, "w:gz") as box:
            box.add(settings.MEDIA_ROOT, arcname="media")
        made.append(archive)
    return made


def _when(path):
    try:
        return datetime.strptime(path.name.split("-", 1)[1][:15], STAMP)
    except (IndexError, ValueError):
        return None


def rotate(daily=7, weekly=4, monthly=6):
    """Remove the copies the rota no longer keeps. Returns what was removed."""
    removed = []
    for kind in ("db", "media"):
        copies = sorted((p for p in folder().glob(f"{kind}-*") if _when(p)), key=_when, reverse=True)
        keep, days, weeks, months = set(), [], [], []
        for path in copies:
            when = _when(path)
            for seen, key, limit in (
                (days, when.date(), daily),
                (weeks, when.isocalendar()[:2], weekly),
                (months, (when.year, when.month), monthly),
            ):
                if key not in seen and len(seen) < limit:
                    seen.append(key)
                    keep.add(path)
        for path in copies:
            if path not in keep:
                path.unlink()
                removed.append(path)
    return removed


def latest():
    copies = sorted((p for p in folder().glob("db-*") if _when(p)), key=_when)
    if not copies:
        raise BackupError(f"There is no copy in {folder()}.")
    return copies[-1]


def live_counts():
    with connection.cursor() as cursor:
        tables = connection.introspection.table_names(cursor)
        found = {}
        for table in tables:
            cursor.execute(f"SELECT COUNT(*) FROM {connection.ops.quote_name(table)}")
            found[table] = cursor.fetchone()[0]
    return found


def drill(path=None, into=None):
    """Restore a copy somewhere harmless and compare it with the live database.

    SQLite: unpacked to a scratch file, integrity-checked and counted, table by table.
    PostgreSQL: `pg_restore` into the database `into` names (an empty one kept for drills);
    without one, only that the copy can be read. Returns {"tables", "rows", "differences"}.
    """
    path = Path(path) if path else latest()
    vendor = connection.vendor
    if vendor == "sqlite":
        with tempfile.TemporaryDirectory() as scratch:
            copy = Path(scratch) / "restored.sqlite3"
            with gzip.open(path, "rb") as packed, open(copy, "wb") as raw:
                shutil.copyfileobj(packed, raw)
            db = sqlite3.connect(copy)
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise BackupError(f"{path.name} is damaged.")
            tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            restored = {t: db.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}
            db.close()
    elif vendor == "postgresql":
        if not into:
            _run(["pg_restore", "--list", str(path)], output=subprocess.DEVNULL)
            return {"tables": None, "rows": None, "differences": {}, "copy": path.name}
        db = _db()
        env = {"PGPASSWORD": db.get("PASSWORD", "")}
        _run(
            [
                "pg_restore",
                "--clean",
                "--if-exists",
                "--no-owner",
                "-h",
                db.get("HOST") or "localhost",
                "-U",
                db["USER"],
                "-d",
                into,
                str(path),
            ],
            env=env,
        )
        return {"tables": None, "rows": None, "differences": {}, "copy": path.name, "into": into}
    else:
        raise BackupError(f"No drill for a {vendor} database yet: restore {path.name} by hand.")
    live = live_counts()
    differences = {
        table: (restored.get(table), live.get(table))
        for table in set(live) | set(restored)
        if not table.startswith("sqlite_") and restored.get(table) != live.get(table)
    }
    return {
        "tables": len(restored),
        "rows": sum(restored.values()),
        "differences": differences,
        "copy": path.name,
    }
