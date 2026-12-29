"""Open a completed backup and select camera roll records without modifying it."""

import getpass
import os
import plistlib
import re
import sqlite3
import stat
import warnings
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from xml.parsers.expat import ExpatError

from . import mbdb
from .media import DOMAINS, IMAGES, VIDEOS, classify, kind_for_path

__all__ = [
    "DOMAINS",
    "IMAGES",
    "MANIFESTS",
    "VIDEOS",
    "Asset",
    "Backup",
    "BackupStateError",
    "Record",
    "media_type",
    "read_plist",
    "regular",
    "safe_parts",
]

MANIFESTS = ("Manifest.db", "Manifest.mbdb")


def safe_parts(relative: str) -> list[str]:
    parts = relative.split("/")
    if any(part in ("", ".", "..") for part in parts) or "\\" in relative or "\x00" in relative:
        raise ValueError(f"Unsafe relative path: {relative!r}")
    return parts


def regular(path: Path) -> bool:
    """Return False only for an absent path. Never open links, pipes or devices."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(mode):
        raise ValueError(f"Expected a regular file: {path.name!r}")
    return True


def read_plist(path: Path) -> dict:
    if not regular(path):
        return {}
    try:
        with path.open("rb") as stream:
            data = plistlib.load(stream)
    except (plistlib.InvalidFileException, ExpatError, OverflowError) as exc:
        raise ValueError(f"Cannot read {path.name}. Check the backup copy.") from exc
    if not isinstance(data, dict):
        raise TypeError(f"Invalid {path.name}")
    return data


def media_type(relative: str, include_cloud: bool) -> str | None:
    """Compatibility helper for callers checking camera roll paths."""
    group = classify("CameraRollDomain", relative)
    if group == "camera" or (include_cloud and group == "cloud"):
        return kind_for_path(relative)
    return None


@dataclass(frozen=True)
class Asset:
    file_id: str
    domain: str
    relative: str
    kind: str
    expected_size: int | None
    detected_extension: str = ""

    @property
    def output(self) -> str:
        return f"{self.domain}/{self.relative}{self.detected_extension}"


def unlock(root: Path):
    try:
        from iphone_backup_decrypt import EncryptedBackup
    except ImportError:
        raise BackupStateError(
            "Encrypted backup. Install the optional 'encrypted' dependency (see README)."
        ) from None
    if os.path.expandvars(str(root)) != str(root):
        raise ValueError("Use an encrypted backup path without environment-variable references.")
    # Never fall back to echoing a password on an insecure terminal.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            password = getpass.getpass("Original iPhone backup password: ")
        except (EOFError, getpass.GetPassWarning):
            raise BackupStateError("Use an interactive terminal for the password prompt.") from None
    if not password:
        raise BackupStateError("A backup password is required.")
    return EncryptedBackup(backup_directory=str(root), passphrase=password)


def recorded_size(data: bytes | None) -> int | None:
    """Read the optional Size field from Finder's archived MBFile record."""
    if not isinstance(data, bytes) or not data.startswith(b"bplist00"):
        return None
    try:
        size = plistlib.loads(data)["$objects"][1]["Size"]
    except (ValueError, TypeError, IndexError, KeyError, OverflowError):
        return None
    return size if type(size) is int and size >= 0 else None


@dataclass(frozen=True)
class Record:
    file_id: str
    domain: str
    relative: str
    metadata: bytes | int | None
    is_file: bool = True

    def asset(self, kind: str) -> Asset:
        if not isinstance(self.file_id, str) or not re.fullmatch("[a-fA-F0-9]{40}", self.file_id):
            raise ValueError("Invalid file ID in backup manifest.")
        safe_parts(self.domain)
        safe_parts(self.relative)
        size = self.metadata if type(self.metadata) is int else recorded_size(self.metadata)
        return Asset(self.file_id, self.domain, self.relative, kind, size)


def sqlite_rows(cursor, domains: set[str], full: bool):
    # Keep the normal scan narrow. For diagnostics, count every row but avoid
    # loading the archived metadata of unrelated apps into Python.
    columns = {col[1].lower() for col in cursor.execute("PRAGMA table_info(Files)")}
    placeholders = ", ".join("?" for _ in domains)
    eligible = f"flags = 1 AND domain COLLATE NOCASE IN ({placeholders})"
    metadata = "file" if "file" in columns else "NULL"
    if full:
        query = f"""SELECT fileID, domain, relativePath,
                    CASE WHEN {eligible} THEN {metadata} END, flags = 1 FROM Files"""
    else:
        query = f"SELECT fileID, domain, relativePath, {metadata}, 1 FROM Files WHERE {eligible}"
    for row in cursor.execute(query, tuple(domains)):
        yield Record(*row)


class BackupStateError(ValueError):
    """A backup state that can be reported without personal information."""


class Backup:
    def __init__(self, root: Path):
        self.root = root.resolve(strict=True)
        self.manifest = next((name for name in MANIFESTS if regular(self.root / name)), None)
        if not self.manifest:
            raise ValueError(
                "Select a single backup folder containing Manifest.db or Manifest.mbdb."
            )
        self.encrypted = bool(read_plist(self.root / "Manifest.plist").get("IsEncrypted"))
        self.reader = None

    @property
    def snapshot(self) -> str:
        state = read_plist(self.root / "Status.plist").get("SnapshotState")
        if state is None:
            return "unknown"
        return "finished" if state == "finished" else "incomplete"

    def check_ready(self):
        if self.snapshot == "incomplete":
            raise BackupStateError("Incomplete snapshot. Use a completed, idle backup.")
        if self.manifest == "Manifest.mbdb":
            if self.encrypted:
                raise BackupStateError("Encrypted legacy MBDB backups are unsupported.")
            return
        for suffix in ("-wal", "-journal"):
            journal = self.root / (self.manifest + suffix)
            if regular(journal) and journal.stat().st_size:
                raise BackupStateError(
                    "Backup has a database journal. Use a completed, idle backup."
                )

    def records(self, domains: set[str], *, full: bool = False):
        self.check_ready()
        if self.manifest == "Manifest.mbdb":
            for row in mbdb.entries(self.root / self.manifest):
                yield Record(*row)
            return
        if self.encrypted:
            self.reader = unlock(self.root)
            with self.reader.manifest_db_cursor() as cur:
                cur.execute("PRAGMA trusted_schema = OFF")
                cur.execute("PRAGMA query_only = ON")
                yield from sqlite_rows(cur, domains, full)
        else:
            uri = (self.root / self.manifest).as_uri() + "?mode=ro&immutable=1"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                db.execute("PRAGMA trusted_schema = OFF")
                yield from sqlite_rows(db.cursor(), domains, full)

    def source(self, asset: Asset) -> Path:
        shard = self.root / asset.file_id[:2]
        if shard.is_symlink():
            raise ValueError("Refusing a symbolic link in the backup.")
        path = shard / asset.file_id
        if regular(path):
            return path
        flat = self.root / asset.file_id
        if not self.encrypted and regular(flat):
            return flat
        raise FileNotFoundError("Missing backup file")
