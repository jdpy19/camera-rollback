"""Compare Photos catalog paths to local media. Never infer deletion from a mismatch."""

import re
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing, redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path

from .backup import Asset, Backup, regular, safe_parts


@dataclass(frozen=True)
class CatalogStats:
    total: int
    matched: int
    unmatched: int
    unknown: int


def _original_path(directory, filename) -> str | None:
    if not isinstance(directory, str) or not isinstance(filename, str) or "/" in filename:
        return None
    directory = directory.lower().strip("/")
    for prefix in ("private/var/mobile/media/", "var/mobile/media/", "media/"):
        if directory.startswith(prefix):
            directory = directory[len(prefix) :]
            break
    if not directory.startswith(("dcim/", "photodata/cplassets/")):
        return None
    path = f"media/{directory}/{filename.lower()}"
    try:
        safe_parts(path)
    except ValueError:
        return None
    return path


def _asset_table(db: sqlite3.Connection) -> str:
    # Query only ordinary tables. Keep schema-provided names out of SQL.
    for name in ("ZASSET", "ZGENERICASSET"):
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND rootpage > 0 "
            "AND name = ? COLLATE NOCASE",
            (name,),
        ).fetchone():
            columns = {row[1].upper() for row in db.execute(f"PRAGMA table_info({name})")}
            if {"ZDIRECTORY", "ZFILENAME"} <= columns:
                return name
    raise ValueError("Unsupported Photos.sqlite schema.")


def _check_wal(db: sqlite3.Connection, path: Path) -> None:
    # SQLite can silently ignore an invalid WAL. Check mxFrame in the private
    # wal-index SQLite just rebuilt (https://sqlite.org/walformat.html).
    with path.with_name("Photos.sqlite-shm").open("rb") as index:
        index.seek(16)
        committed = int.from_bytes(index.read(4), sys.byteorder)
    frame_size = 24 + db.execute("PRAGMA page_size").fetchone()[0]
    wal = path.with_name("Photos.sqlite-wal")
    frames, partial = divmod(wal.stat().st_size - 32, frame_size)
    if partial or not 0 < committed <= frames:
        raise ValueError
    if committed < frames:
        # Reused WAL files can retain old frames with different salts.
        with wal.open("rb") as stream:
            stream.seek(16)
            salts = stream.read(8)
            stream.seek(32 + committed * frame_size + 8)
            if stream.read(8) == salts:
                raise ValueError


def _summarize(path: Path, present: set[str], has_wal: bool = False) -> CatalogStats:
    uri = path.as_uri() + ("?mode=ro" if has_wal else "?mode=ro&immutable=1")
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("PRAGMA query_only = ON")
        table = _asset_table(db)
        if has_wal:
            _check_wal(db, path)
        matched = unmatched = unknown = 0
        for directory, filename in db.execute(f"SELECT ZDIRECTORY, ZFILENAME FROM {table}"):
            original = _original_path(directory, filename)
            if original is None:
                unknown += 1
            elif original in present:
                matched += 1
            else:
                unmatched += 1
        return CatalogStats(matched + unmatched + unknown, matched, unmatched, unknown)


def _source(backup: Backup, asset: Asset) -> Path:
    if not re.fullmatch("[0-9a-fA-F]{40}", asset.file_id):
        raise ValueError
    safe_parts(asset.relative)
    return backup.source(asset)


def _copy(backup: Backup, asset: Asset, source: Path, target: Path) -> None:
    if not backup.encrypted:
        shutil.copyfile(source, target)
        return
    if backup.reader is None or "%" in asset.domain or "_" in asset.domain:
        raise ValueError
    # The optional reader can print a temporary path if the size differs.
    with redirect_stdout(None), redirect_stderr(None):
        backup.reader.extract_file(
            relative_path=asset.relative, domain_like=asset.domain, output_filename=str(target)
        )
    if not regular(target):
        raise ValueError


def inspect_catalog(
    backup: Backup, catalog: Asset, present: set[str], wal: Asset | None = None
) -> CatalogStats:
    """Count catalog rows against lowercase media paths with nonempty backup files."""
    try:
        source = _source(backup, catalog)
        if wal is not None:
            if (
                wal.domain.lower() != catalog.domain.lower()
                or wal.relative.lower() != catalog.relative.lower() + "-wal"
                or wal.file_id == catalog.file_id
            ):
                raise ValueError
            log = _source(backup, wal)
            if not log.stat().st_size:
                wal = None
        if not backup.encrypted and wal is None:
            return _summarize(source, present)
        # Only the private directory may receive a new SQLite shared-memory file.
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Photos.sqlite"
            _copy(backup, catalog, source, path)
            has_wal = False
            if wal is not None:
                target = path.with_name("Photos.sqlite-wal")
                _copy(backup, wal, log, target)
                size = target.stat().st_size
                if size and wal.expected_size not in (None, size):
                    raise ValueError
                has_wal = size > 0
            return _summarize(path, present, has_wal)
    except (
        OSError,
        ValueError,
        TypeError,
        LookupError,
        RuntimeError,
        OverflowError,
        sqlite3.Error,
    ):
        raise ValueError("Cannot read Photos.sqlite or its schema is unsupported.") from None
