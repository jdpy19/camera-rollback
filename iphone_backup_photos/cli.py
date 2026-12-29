"""Command-line interface for local photo exports."""

import argparse
import sqlite3
import sys
from collections import Counter
from pathlib import Path

from .backup import MANIFESTS, Backup, BackupStateError, read_plist
from .catalog import inspect_catalog
from .export import export, verify
from .flatten import flatten
from .inventory import GROUPS, Inventory, Selection, collect

DEFAULT_ROOT = Path.home() / "Library/Application Support/MobileSync/Backup"
ERRORS = (OSError, ValueError, TypeError, sqlite3.Error, RuntimeError, LookupError, OverflowError)
OPTIONAL = {
    "cloud": "local PhotoData/CPLAssets files",
    "thumbnails": "individual thumbnail files",
    "previews": "previews and derivatives",
    "shared": "shared albums and photo streams",
    "messages": "Messages media attachments",
}


def folders_for(root: Path) -> list[Path]:
    def is_backup(folder):
        return any((folder / name).is_file() for name in MANIFESTS)

    if is_backup(root):
        return [root]
    folders = sorted(
        p for p in root.iterdir() if not p.is_symlink() and p.is_dir() and is_backup(p)
    )
    if not folders:
        raise BackupStateError("No backups found. Select a backup folder or its direct parent.")
    return folders


def print_scan(result: Inventory, selection: Selection) -> int:
    counts = Counter()
    total = missing = detected = 0
    for group in selection.groups:
        stats = result.counts[group]
        counts.update(stats.indexed)
        total += stats.source_bytes
        missing += stats.suspect
        detected += stats.detected
    print(
        f"  Photos: {counts['photo']}   Videos: {counts['video']}   Sidecars: {counts['sidecar']}"
    )
    amount = f"{total:,} bytes" if total < 2**30 else f"{total / 2**30:.2f} GiB"
    print(f"  Source size: {amount}   Missing or suspect files: {missing}")
    if detected:
        print(f"  Inferred from file headers: {detected}")
    cloud = result.counts["cloud"]
    if "cloud" not in selection.groups and cloud.indexed:
        print(
            f"  Local cloud files excluded: {cloud.present.total()} present, "
            f"{cloud.suspect} missing or suspect. Add --include-cloud to scan and export."
        )
        print(
            f"  Local cloud counts    Photos: {cloud.present['photo']}   "
            f"Videos: {cloud.present['video']}   Sidecars: {cloud.present['sidecar']}"
        )
    if result.excluded["cloud_type"]:
        print(
            f"  Unrecognized files in cloud folders: {result.excluded['cloud_type']:,}. Run diagnose."
        )
    if result.excluded["unreadable"]:
        print(
            f"  Unreadable file headers: {result.excluded['unreadable']:,}. Selection is incomplete."
        )
    if result.excluded["invalid"] or result.excluded["duplicates"]:
        print("  Some excluded records were invalid. Run diagnose for details.")
    if not counts:
        print(
            "  No matches in the selected categories. Run diagnose for exclusions and catalog counts."
        )
    return 1 if missing or result.excluded["unreadable"] else 0


def print_diagnosis(backup: Backup, result: Inventory, detect_signatures: bool) -> int:
    if backup.manifest == "Manifest.db":
        print(f"  Manifest rows: {result.rows:,}   Regular files: {result.files:,}")
    else:
        print(f"  Regular files in legacy manifest: {result.files:,}")
    if not result.rows:
        print("  Empty manifest." if backup.manifest == "Manifest.db" else "  No regular files.")
    print("  Counts show files present / files indexed.")
    print(f"  {'Category':<21} {'Photos':>12} {'Videos':>12} {'Sidecars':>11}   Suspect")
    for group in GROUPS:
        stats = result.counts[group]
        label = "Camera roll" if group == "camera" else f"--include-{group}"
        pairs = [f"{stats.present[k]}/{stats.indexed[k]}" for k in ("photo", "video", "sidecar")]
        print(f"  {label:<21} {pairs[0]:>12} {pairs[1]:>12} {pairs[2]:>11}   {stats.suspect}")
    excluded = result.excluded
    print(f"  Media names outside supported domains: {excluded['domain']:,}")
    print(f"  Other paths in photo domains: {excluded['path']:,}")
    print(f"  Non-file records with media names: {excluded['flags']:,}")
    print(f"  Unrecognized types in supported folders: {excluded['type']:,}")
    if excluded["invalid"] or excluded["duplicates"]:
        print(
            f"  Invalid or unreadable records: {excluded['invalid']:,}   Duplicate outputs: {excluded['duplicates']:,}"
        )
    detected = sum(c.detected for c in result.counts.values())
    if detected:
        print(f"  Inferred from file headers: {detected}. Use --detect-signatures to recover them.")
    if not result.counts["camera"].indexed["photo"]:
        if any(c.present["photo"] for c in result.counts.values()):
            print(
                "  Photos are available outside the default selection. Use the flags shown above."
            )
        elif result.files:
            print("  No matching camera roll photos. Other images may be app files or previews.")
    if excluded["unreadable"]:
        print(f"  Unreadable file headers: {excluded['unreadable']:,}. Selection is incomplete.")
    if excluded["type"] and not backup.encrypted and not detect_signatures:
        print("  --detect-signatures can check unrecognized files in supported folders.")
    print_catalogs(backup, result)
    if (
        excluded["invalid"]
        or excluded["unreadable"]
        or excluded["duplicates"]
        or any(c.suspect for c in result.counts.values())
    ):
        return 1
    return 0


def print_catalogs(backup: Backup, result: Inventory):
    if not result.catalogs:
        print("  No Photos.sqlite catalog found in the supported photo folders.")
    for key, asset in result.catalogs.items():
        if key in result.journals:
            print("  Skipping Photos.sqlite because of a rollback journal or ambiguous records.")
            continue
        try:
            stats = inspect_catalog(backup, asset, result.originals, result.wals.get(key))
        except ValueError:
            print("  Photos.sqlite is unreadable or uses an unsupported schema.")
            continue
        print(
            f"  Photos.sqlite rows: {stats.total:,}   Local matches: {stats.matched:,}   "
            f"No local match: {stats.unmatched:,}   Unknown path: {stats.unknown:,}"
        )
        if stats.unmatched:
            print(
                "  Unmatched paths can reflect syncing, missing files or different storage layouts."
            )


def error_text(exc: Exception, private: bool) -> str:
    if not private or isinstance(exc, BackupStateError):
        return str(exc)
    if isinstance(exc, PermissionError):
        return "Access denied. Use a readable copy of the backup."
    if isinstance(exc, FileNotFoundError):
        return "Folder or required backup file not found."
    return f"Cannot read backup ({type(exc).__name__}). Check the format and unlock status."


def scan(root: Path, selection: Selection, unlock: bool, diagnose: bool = False) -> int:
    failed = locked = False
    for index, folder in enumerate(folders_for(root), 1):
        label = f"Backup {index}" if diagnose else repr(folder.name)
        try:
            backup = Backup(folder)
            if diagnose:
                encryption = "encrypted" if backup.encrypted else "unencrypted"
                print(f"{label} ({backup.manifest}, {encryption}, snapshot {backup.snapshot})")
            else:
                date = read_plist(backup.root / "Info.plist").get(
                    "Last Backup Date", "unknown date"
                )
                print(f"{label} ({date}, {backup.manifest})")
            if backup.encrypted and not unlock:
                backup.check_ready()
                print("  Locked encrypted backup. Use --unlock to inspect it locally.")
                locked = True
                continue
            if diagnose:
                code = print_diagnosis(
                    backup, collect(backup, selection, "diagnose"), selection.detect_signatures
                )
            else:
                code = print_scan(collect(backup, selection, "scan"), selection)
            failed |= bool(code)
        except ERRORS as exc:
            print(f"Cannot scan {label}: {error_text(exc, diagnose)}", file=sys.stderr)
            failed = True
    return 1 if failed else 3 if locked else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="iphone-backup-photos", description="Export media from local Finder or iTunes backups."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("scan", help="count selected media and check source files")
    diagnosis = commands.add_parser("diagnose", help="explain exclusions and check Photos catalogs")
    for cmd in (listing, diagnosis):
        cmd.add_argument(
            "root",
            nargs="?",
            type=Path,
            default=DEFAULT_ROOT,
            help="default: macOS MobileSync/Backup",
        )
        cmd.add_argument(
            "--unlock", action="store_true", help="prompt for encrypted backup passwords"
        )
    extraction = commands.add_parser("export", help="copy one backup into a new destination")
    extraction.add_argument("backup", type=Path)
    extraction.add_argument("destination", type=Path)
    for cmd in (listing, extraction):
        for group, label in OPTIONAL.items():
            cmd.add_argument(
                f"--include-{group}", action="store_true", help=f"also include {label}"
            )
    for cmd in (listing, diagnosis, extraction):
        cmd.add_argument(
            "--detect-signatures",
            action="store_true",
            help="read headers of files with missing or unknown extensions in unencrypted backups",
        )
    flat = commands.add_parser(
        "flatten", help="copy an export's photos and videos into one new folder"
    )
    flat.add_argument("source", type=Path, help="existing export containing export.jsonl")
    flat.add_argument("destination", type=Path, help="new folder outside the original export")
    check = commands.add_parser(
        "verify", help="check a completed export against its SHA-256 report"
    )
    check.add_argument("destination", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "flatten":
            return flatten(args.source.expanduser(), args.destination.expanduser())
        if args.command == "verify":
            return verify(args.destination.expanduser())
        groups = {"camera"} | {g for g in OPTIONAL if getattr(args, f"include_{g}", False)}
        selection = Selection(frozenset(groups), args.detect_signatures)
        if args.command in ("scan", "diagnose"):
            return scan(args.root.expanduser(), selection, args.unlock, args.command == "diagnose")
        return export(Backup(args.backup.expanduser()), args.destination.expanduser(), selection)
    except ERRORS as exc:
        print(f"Error: {error_text(exc, args.command == 'diagnose')}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(
            "Interrupted. Keep the original backup and check any partial export.", file=sys.stderr
        )
        return 130
