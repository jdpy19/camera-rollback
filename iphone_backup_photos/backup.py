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

DOMAINS = {"CameraRollDomain", "MediaDomain"}
IMAGES = {
    ".jpg",
    ".jpeg",
    ".heic",
    ".heif",
    ".png",
    ".gif",
    ".tif",
    ".tiff",
    ".dng",
    ".webp",
    ".avif",
}
VIDEOS = {".mov", ".mp4", ".m4v", ".3gp", ".3g2"}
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
    low = relative.lower()
    if not (
        low.startswith(("media/dcim/", "media/photodata/mutations/dcim/"))
        or (include_cloud and low.startswith("media/photodata/cplassets/"))
    ):
        return None
    if set(low.split("/")) & {".thumbnails", "thumbnails", ".thumbs", ".trash"}:
        return None
    ext = Path(low).suffix
    if ext in IMAGES:
        return "photo"
    if ext in VIDEOS:
        return "video"
    if ext == ".aae":
        return "sidecar"
    return None


@dataclass(frozen=True)
class Asset:
    file_id: str
    domain: str
    relative: str
    kind: str
    expected_size: int | None

    @property
    def output(self) -> str:
        return f"{self.domain}/{self.relative}"


def unlock(root: Path):
    try:
        from iphone_backup_decrypt import EncryptedBackup
    except ImportError:
        raise ValueError(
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
            raise ValueError("Use an interactive terminal for the password prompt.") from None
    if not password:
        raise ValueError("A backup password is required.")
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


def sqlite_rows(cursor):
    # Some backup tools omit the optional file metadata column.
    columns = {col[1].lower() for col in cursor.execute("PRAGMA table_info(Files)")}
    metadata = "file" if "file" in columns else "NULL"
    query = f"""
        SELECT fileID, domain, relativePath, {metadata}
        FROM Files WHERE flags = 1 AND domain COLLATE NOCASE IN (?, ?)
    """
    for file_id, domain, relative, data in cursor.execute(query, tuple(DOMAINS)):
        if not isinstance(relative, str):
            raise TypeError("Invalid relative path in backup manifest.")
        if domain not in DOMAINS:
            raise ValueError(f"Unexpected camera roll domain: {domain!r}")
        yield file_id, domain, relative, data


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

    def _rows(self):
        if self.manifest == "Manifest.mbdb":
            if self.encrypted:
                raise ValueError("Encrypted legacy MBDB backups are unsupported.")
            yield from mbdb.entries(self.root / self.manifest)
            return
        for suffix in ("-wal", "-journal"):
            journal = self.root / (self.manifest + suffix)
            if regular(journal) and journal.stat().st_size:
                raise ValueError("Backup has a database journal. Use a completed, idle backup.")
        if self.encrypted:
            self.reader = unlock(self.root)
            with self.reader.manifest_db_cursor() as cur:
                cur.execute("PRAGMA trusted_schema = OFF")
                cur.execute("PRAGMA query_only = ON")
                yield from sqlite_rows(cur)
        else:
            uri = (self.root / self.manifest).as_uri() + "?mode=ro&immutable=1"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                db.execute("PRAGMA trusted_schema = OFF")
                yield from sqlite_rows(db.cursor())

    def assets(self, include_cloud: bool) -> list[Asset]:
        items = []
        seen = set()
        for file_id, domain, relative, metadata in self._rows():
            if domain not in DOMAINS:
                continue
            kind = media_type(relative, include_cloud)
            if not kind:
                continue
            if not isinstance(file_id, str) or not re.fullmatch("[a-fA-F0-9]{40}", file_id):
                raise ValueError(f"Invalid manifest entry for {relative!r}")
            safe_parts(relative)
            key = domain, relative
            if key in seen:
                raise ValueError(f"Ambiguous duplicate manifest record: {relative!r}")
            seen.add(key)
            size = metadata if self.manifest == "Manifest.mbdb" else recorded_size(metadata)
            items.append(Asset(file_id, domain, relative, kind, size))
        return sorted(items, key=lambda asset: asset.output)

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
