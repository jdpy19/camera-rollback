"""Copy into a new private directory and verify the results offline."""

import hashlib
import json
import sys
from collections.abc import Iterator
from pathlib import Path

from .backup import MANIFESTS, Asset, Backup, regular, safe_parts
from .inventory import Selection, collect

REPORT = "export.jsonl"


def hash_file(source: Path, output=None) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with source.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            if output is not None:
                output.write(block)
            digest.update(block)
            size += len(block)
    if not size:
        raise ValueError("Empty media file")
    return size, digest.hexdigest()


def copy_asset(backup: Backup, asset: Asset, dest: Path) -> tuple[int, str]:
    source = backup.source(asset)
    target = dest / asset.output
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Reserve the exact output name. This also catches case/Unicode collisions on macOS.
    stream = target.open("xb")
    try:
        with stream:
            if not backup.encrypted:
                result = hash_file(source, stream)
        if backup.encrypted:
            backup.reader.extract_file(
                relative_path=asset.relative,
                domain_like=asset.domain,
                output_filename=str(target),
            )
            result = hash_file(target)
        if asset.expected_size is not None and result[0] != asset.expected_size:
            raise ValueError(f"Manifest reports {asset.expected_size} bytes, recovered {result[0]}")
        return result
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def new_destination(dest: Path, source: Path) -> Path:
    if dest.is_symlink() or dest.exists():
        raise ValueError("Choose a new destination folder. Existing folders are never reused.")
    dest = dest.resolve()
    if dest.is_relative_to(source) or any(
        (parent / name).is_file() for parent in dest.parents for name in (*MANIFESTS, REPORT)
    ):
        raise ValueError("Choose a destination outside backup and export folders.")
    return dest


def export(backup: Backup, dest: Path, selection: Selection) -> int:
    dest = new_destination(dest, backup.root)
    inventory = collect(backup, selection, "export")
    items = inventory.items
    unreadable = inventory.excluded["unreadable"]
    if unreadable:
        print(
            f"Could not read {unreadable} file headers. Selection is incomplete.", file=sys.stderr
        )
    if not items:
        raise ValueError(
            "No matching files. Run diagnose to see excluded media and catalog counts."
        )
    dest.mkdir(mode=0o700, parents=True)
    failed = total = 0
    with (dest / REPORT).open("x", encoding="utf-8") as report:
        header = {"version": 1, "expected": len(items)}
        if unreadable:
            header["unreadable_headers"] = unreadable
        print(json.dumps(header), file=report)
        for index, asset in enumerate(items, start=1):
            row = {"path": asset.output, "file_id": asset.file_id, "kind": asset.kind}
            if asset.detected_extension:
                row["detected_extension"] = asset.detected_extension
            try:
                size, sha = copy_asset(backup, asset, dest)
            except (OSError, ValueError) as exc:
                failed += 1
                row["error"] = str(exc)
                print(f"Skipped {asset.output!r}: {exc}", file=sys.stderr)
            else:
                row.update(bytes=size, sha256=sha)
                total += size
            print(json.dumps(row), file=report, flush=True)
            if index % 100 == 0 and sys.stderr.isatty():
                print(f"Processed {index}/{len(items)} files", file=sys.stderr)
    print(f"Exported {len(items) - failed}/{len(items)} files ({total:,} bytes). Failed: {failed}.")
    print(f"Report: {dest / REPORT}")
    return 1 if failed or unreadable else 0


def report_entries(dest: Path) -> Iterator[dict]:
    """Read the entire iterator to check report completeness."""
    report = dest / REPORT
    if not regular(report):
        raise ValueError(f"Missing {REPORT}. Select the export directory.")
    seen = set()
    with report.open(encoding="utf-8") as stream:
        header = json.loads(stream.readline())
        if not isinstance(header, dict) or header.get("version") != 1:
            raise ValueError("Unknown report format.")
        expected = header.get("expected")
        if type(expected) is not int or expected <= 0:
            raise ValueError("Invalid expected file count.")
        for line in stream:
            row = json.loads(line)
            if not isinstance(row, dict) or not isinstance(row.get("path"), str):
                raise TypeError("Invalid report row.")
            relative = row["path"]
            if "error" in row:
                raise ValueError(f"Export recorded a failed file: {relative!r}")
            if relative in seen:
                raise ValueError(f"Duplicate report entry: {relative!r}")
            safe_parts(relative)
            seen.add(relative)
            yield row
    if len(seen) != expected:
        raise ValueError(f"Incomplete report: expected {expected} files, found {len(seen)}.")
    if header.get("unreadable_headers"):
        raise ValueError("Incomplete selection. Some file headers could not be read during export.")


def check_entry(root: Path, row: dict, output=None) -> None:
    """Verify one file while optionally streaming it into a new copy."""
    relative = row["path"]
    path = root
    for part in safe_parts(relative):
        path /= part
        if path.is_symlink():
            raise ValueError(f"Unexpected link: {relative!r}")
    if not regular(path) or hash_file(path, output) != (row.get("bytes"), row.get("sha256")):
        raise ValueError(f"Missing or changed file: {relative!r}")


def verify(dest: Path) -> int:
    dest = dest.resolve(strict=True)
    count = 0
    for row in report_entries(dest):
        check_entry(dest, row)
        count += 1
    print(f"Verified {count} files against the export report.")
    return 0
