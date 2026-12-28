"""Command-line interface for local photo exports."""

import argparse
import sqlite3
import sys
from collections import Counter
from pathlib import Path

from .backup import MANIFESTS, Backup, read_plist
from .export import export, verify

DEFAULT_ROOT = Path.home() / "Library/Application Support/MobileSync/Backup"
ERRORS = (OSError, ValueError, TypeError, sqlite3.Error, RuntimeError, KeyError, OverflowError)


def scan(root: Path, include_cloud: bool, unlock: bool) -> int:
    def is_backup(folder):
        return any((folder / name).is_file() for name in MANIFESTS)

    if is_backup(root):
        folders = [root]
    else:
        folders = sorted(
            p for p in root.iterdir() if not p.is_symlink() and p.is_dir() and is_backup(p)
        )
    if not folders:
        raise ValueError("No backups found. Select a backup or its parent folder.")
    failed = False
    for folder in folders:
        try:
            backup = Backup(folder)
            date = read_plist(backup.root / "Info.plist").get("Last Backup Date", "unknown date")
            print(f"{folder.name!r} ({date}, {backup.manifest})")
            if backup.encrypted and not unlock:
                print("  encrypted • use scan --unlock to inspect with the backup password")
                continue
            items = backup.assets(include_cloud)
            counts = Counter(item.kind for item in items)
            total = missing = 0
            for item in items:
                try:
                    size = backup.source(item).stat().st_size
                    total += size
                    if size == 0 or (
                        not backup.encrypted and item.expected_size not in (None, size)
                    ):
                        missing += 1
                except (ValueError, OSError):
                    missing += 1
            print(
                f"  Photos: {counts['photo']}   Videos: {counts['video']}   Sidecars: {counts['sidecar']}"
            )
            amount = f"{total:,} bytes" if total < 2**30 else f"{total / 2**30:.2f} GiB"
            print(f"  Source size: {amount}   Missing or suspect files: {missing}")
            if missing:
                failed = True
            if not items:
                print("  No matches. Check iCloud Photos and the original Mac library.")
        except ERRORS as exc:
            print(f"Cannot scan {folder.name!r}: {exc}", file=sys.stderr)
            failed = True
    return 1 if failed else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="iphone-backup-photos", description="Export media from local Finder or iTunes backups."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("scan", help="count media in a backup or folder of backups")
    listing.add_argument(
        "root", nargs="?", type=Path, default=DEFAULT_ROOT, help="default: macOS MobileSync/Backup"
    )
    listing.add_argument(
        "--unlock", action="store_true", help="prompt for encrypted backup passwords"
    )
    extraction = commands.add_parser("export", help="copy one backup into a new destination")
    extraction.add_argument("backup", type=Path)
    extraction.add_argument("destination", type=Path)
    for cmd in (listing, extraction):
        cmd.add_argument(
            "--include-cloud",
            action="store_true",
            help="also include locally present PhotoData/CPLAssets media",
        )
    check = commands.add_parser(
        "verify", help="check a completed export against its SHA-256 report"
    )
    check.add_argument("destination", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "scan":
            return scan(args.root.expanduser(), args.include_cloud, args.unlock)
        if args.command == "verify":
            return verify(args.destination.expanduser())
        return export(
            Backup(args.backup.expanduser()), args.destination.expanduser(), args.include_cloud
        )
    except ERRORS as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(
            "Interrupted. Keep the original backup and check any partial export.", file=sys.stderr
        )
        return 130
