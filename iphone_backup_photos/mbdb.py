"""Read legacy iTunes Manifest.mbdb version 5.0 file records."""

import hashlib
import stat
import struct
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

_HEADER = b"mbdb\x05\x00"
# Keep mode, size and property count, skipping inode, uid/gid, three dates and flag.
_METADATA = struct.Struct(">H28xQxB")


def _read(stream: BinaryIO, size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise ValueError(f"Truncated Manifest.mbdb at byte {stream.tell()}")
    return data


def _field(stream: BinaryIO) -> bytes:
    size = int.from_bytes(_read(stream, 2), "big")
    return b"" if size == 0xFFFF else _read(stream, size)


def entries(path: Path) -> Iterator[tuple[str, str, str, int]]:
    """Yield (file ID, domain, relative path, size) for regular files in an unencrypted MBDB."""
    with path.open("rb") as stream:
        if _read(stream, len(_HEADER)) != _HEADER:
            raise ValueError("Invalid or unsupported Manifest.mbdb header")

        while stream.peek(1):
            domain = _field(stream)
            relative = _field(stream)
            _field(stream)  # Link target
            _field(stream)  # Optional content digest
            if _field(stream):
                raise ValueError("Encrypted legacy iTunes backups are unsupported")
            mode, size, property_count = _METADATA.unpack(_read(stream, _METADATA.size))
            for _ in range(property_count):
                _field(stream)  # Name
                _field(stream)  # Binary value

            if not stat.S_ISREG(mode):
                continue
            if not domain or not relative or b"\0" in domain or b"\0" in relative:
                raise ValueError("Invalid file name in Manifest.mbdb")
            # iTunes uses these exact bytes, including decomposed Unicode, as the lookup key.
            file_id = hashlib.sha1(domain + b"-" + relative, usedforsecurity=False).hexdigest()
            yield file_id, domain.decode("utf-8"), relative.decode("utf-8"), size
