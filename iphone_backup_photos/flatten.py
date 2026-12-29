"""Copy verified media from an export into a single directory."""

import json
import sys
import unicodedata
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

from .export import REPORT, check_entry, new_destination, report_entries
from .media import kind_for_path


def _key(name: str) -> str:
    # Plan for case-insensitive filesystems and equivalent Unicode spellings.
    return unicodedata.normalize("NFC", name.casefold())


def flat_names(rows: list[dict]) -> Iterator[tuple[dict, str]]:
    """Allocate stems per source folder so a Live Photo and movie move together."""
    reserved = {_key(Path(row["path"]).stem) for row in rows}
    next_number = {}
    stems = {}
    copies = Counter()
    for row in sorted(rows, key=lambda item: item["path"]):
        path = Path(row["path"])
        base = _key(path.stem)
        # A second same-extension file in one folder may differ only in case.
        file_key = path.parent, base, path.suffix.lower()
        copies[file_key] += 1
        group = path.parent, base, copies[file_key]
        if group not in stems:
            stem = path.stem
            number = next_number.get(base, 1)
            if number > 1:
                while True:
                    suffix = f"-{number}"
                    # Leave room for a four-letter media extension and its dot.
                    limit = 255 - 5 - len(suffix)
                    stem = path.stem.encode()[:limit].decode(errors="ignore") + suffix
                    if _key(stem) not in reserved:
                        break
                    number += 1
                reserved.add(_key(stem))
            next_number[base] = number + 1
            stems[group] = stem
        yield row, stems[group] + path.suffix


def flatten(source: Path, dest: Path) -> int:
    source = source.resolve(strict=True)
    dest = new_destination(dest, source)
    media = []
    for row in report_entries(source):
        kind = kind_for_path(row["path"])
        if not kind or row.get("kind") != kind:
            raise ValueError("Invalid or mismatched media kind in the export report.")
        if kind == "sidecar":
            check_entry(source, row)
        else:
            media.append(row)
    if not media:
        raise ValueError("No photos or videos in this export.")

    dest.mkdir(mode=0o700, parents=True)
    created = []
    renamed = 0
    try:
        with (dest / REPORT).open("x", encoding="utf-8") as report:
            created.append(dest / REPORT)
            print(json.dumps({"version": 1, "expected": len(media)}), file=report)
            for index, (row, name) in enumerate(flat_names(media), start=1):
                target = dest / name
                with target.open("xb") as output:
                    created.append(target)
                    check_entry(source, row, output)
                renamed += name != Path(row["path"]).name
                flat = {**row, "path": name, "source_path": row["path"]}
                print(json.dumps(flat), file=report)
                if index % 100 == 0 and sys.stderr.isatty():
                    print(f"Copied {index}/{len(media)} files", file=sys.stderr)
    except BaseException:
        # Only remove files this operation created. Leave all source files intact.
        for path in created:
            path.unlink(missing_ok=True)
        dest.rmdir()
        raise
    print(f"Copied {len(media)} photos and videos into {dest}. Renamed: {renamed}.")
    print(f"Report: {dest / REPORT}")
    return 0
