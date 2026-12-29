"""Use the same selection rules for scans, diagnostics and exports."""

from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Literal

from .backup import Asset, Backup, BackupStateError, Record
from .media import DOMAINS, MESSAGE_DOMAINS, classify, detect_extension, kind_for_path

GROUPS = ("camera", "cloud", "thumbnails", "previews", "shared", "messages")
PHOTO_DOMAINS = {domain.lower() for domain in DOMAINS}
CATALOG = "photodata/photos.sqlite"
CatalogKey = tuple[str, str]


@dataclass(frozen=True)
class Selection:
    groups: frozenset[str] = frozenset({"camera"})
    detect_signatures: bool = False


@dataclass
class Counts:
    indexed: Counter = field(default_factory=Counter)
    present: Counter = field(default_factory=Counter)
    source_bytes: int = 0
    detected: int = 0

    @property
    def suspect(self):
        return self.indexed.total() - self.present.total()

    def add(self, backup: Backup, asset: Asset) -> bool:
        self.indexed[asset.kind] += 1
        self.detected += bool(asset.detected_extension)
        try:
            size = backup.source(asset).stat().st_size
        except (OSError, ValueError):
            return False
        self.source_bytes += size
        if size == 0 or (not backup.encrypted and asset.expected_size not in (None, size)):
            return False
        self.present[asset.kind] += 1
        return True


@dataclass
class Inventory:
    counts: dict[str, Counts] = field(default_factory=lambda: {k: Counts() for k in GROUPS})
    items: list[Asset] = field(default_factory=list)
    rows: int = 0
    files: int = 0
    excluded: Counter = field(default_factory=Counter)
    catalogs: dict[CatalogKey, Asset] = field(default_factory=dict)
    wals: dict[CatalogKey, Asset] = field(default_factory=dict)
    journals: set[CatalogKey] = field(default_factory=set)
    originals: set[str] = field(default_factory=set)

    def note_catalog(self, record: Record) -> bool:
        domain = record.domain.lower()
        if domain not in PHOTO_DOMAINS:
            return False
        path = record.relative.lower().removeprefix("media/")
        if path not in (CATALOG, CATALOG + "-wal", CATALOG + "-journal"):
            return False
        key = (domain, record.relative.lower().removesuffix("-wal").removesuffix("-journal"))
        if path.endswith("-journal"):
            self.journals.add(key)
            return True
        target = self.catalogs if path == CATALOG else self.wals
        if key in target:
            self.excluded["duplicates"] += 1
            self.journals.add(key)
        else:
            try:
                target[key] = record.asset("catalog")
            except ValueError:
                self.journals.add(key)
                self.excluded["invalid"] += 1
        return True

    def note_unrecognized(self, backup: Backup, record: Record, group: str):
        self.excluded["type"] += 1
        if group not in ("camera", "cloud"):
            return
        # A catalog path can have a local file even if its format is unsupported.
        try:
            asset = record.asset("unknown")
            if backup.source(asset).stat().st_size:
                self.originals.add("media/" + asset.relative.lower().removeprefix("media/"))
        except (ValueError, OSError):
            self.excluded["invalid"] += 1


def _identify(backup: Backup, record: Record) -> Asset | None:
    if record.relative.lower().endswith(".ithmb"):
        return None  # Packed thumbnails cannot be exported as one image.
    candidate = record.asset("unknown")
    with backup.source(candidate).open("rb") as stream:
        extension = detect_extension(stream.read(64))
    if extension:
        kind = kind_for_path("file" + extension)
        if kind:
            return replace(candidate, kind=kind, detected_extension=extension)
    return None


def collect(
    backup: Backup, selection: Selection, mode: Literal["scan", "diagnose", "export"]
) -> Inventory:
    if selection.detect_signatures and backup.encrypted:
        raise BackupStateError("Signature detection requires an unencrypted backup.")
    full = mode == "diagnose"
    groups = set(GROUPS) if full else set(selection.groups)
    if mode == "scan":
        groups.add("cloud")  # Report local candidates even when export is disabled.
    domains = DOMAINS | MESSAGE_DOMAINS if "messages" in groups else DOMAINS
    result = Inventory()
    seen = set()
    for record in backup.records(domains, full=full):
        result.rows += 1
        if not record.is_file:
            if full and isinstance(record.relative, str) and kind_for_path(record.relative):
                result.excluded["flags"] += 1
            continue
        result.files += 1
        if not isinstance(record.domain, str) or not isinstance(record.relative, str):
            if not full:
                raise ValueError("Invalid domain or relative path in backup manifest.")
            result.excluded["invalid"] += 1
            continue

        if full and result.note_catalog(record):
            continue
        group = classify(record.domain, record.relative)
        if group not in groups:
            if full and kind_for_path(record.relative):
                key = "path" if record.domain.lower() in PHOTO_DOMAINS else "domain"
                result.excluded[key] += 1
            continue
        kind = kind_for_path(record.relative)
        try:
            if kind:
                asset = record.asset(kind)
            elif selection.detect_signatures and (full or group in selection.groups):
                asset = _identify(backup, record)
            else:
                asset = None
        except OSError:
            result.excluded["unreadable"] += 1
            continue
        except ValueError:
            if not full and group in selection.groups:
                raise
            result.excluded["invalid"] += 1
            continue
        if asset is None:
            if full:
                result.note_unrecognized(backup, record, group)
            elif mode == "scan" and group == "cloud":
                result.excluded["cloud_type"] += 1
            continue
        key = asset.domain.lower(), asset.relative + asset.detected_extension
        if key in seen:
            if not full and group in selection.groups:
                raise ValueError("Duplicate manifest record or collision in export filenames.")
            result.excluded["duplicates"] += 1
            continue
        seen.add(key)
        if mode == "export":
            result.items.append(asset)
        elif result.counts[group].add(backup, asset) and full and group in ("camera", "cloud"):
            result.originals.add("media/" + asset.relative.lower().removeprefix("media/"))
    result.items.sort(key=lambda asset: asset.output)
    return result
