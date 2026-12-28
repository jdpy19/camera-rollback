import struct
import tempfile
import unittest
from pathlib import Path

from iphone_backup_photos.mbdb import entries

HEADER = b"mbdb\x05\x00"
PHOTO = b"Media/DCIM/100APPLE/IMG_0001.JPG"


def field(value):
    if value is None:
        return b"\xff\xff"
    return struct.pack(">H", len(value)) + value


def record(path=PHOTO, mode=0o100644, key=None, properties=()):
    fields = [b"CameraRollDomain", path, None, b"\xff" * 20, key]
    metadata = struct.pack(">HQ5IQBB", mode, 42, 501, 501, 1, 2, 3, 4096, 1, len(properties))
    attrs = b"".join(field(k) + field(v) for k, v in properties)
    return b"".join(map(field, fields)) + metadata + attrs


class MbdbTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "Manifest.mbdb"

    def read_entries(self, data):
        self.path.write_bytes(data)
        return list(entries(self.path))

    def test_only_regular_files_with_original_unicode_bytes(self):
        movie = "Media/DCIM/100APPLE/cafe\u0301.MOV"
        data = (
            HEADER
            + record(b"", mode=0o040755)
            + record(properties=[(b"a", b"\x00\xff"), (b"b", None)])
            + record(b"linked.jpg", mode=0o120777)
            + record(movie.encode())
        )
        self.assertEqual(
            self.read_entries(data),
            [
                (
                    "343e26971dfe9c395c425c0ccf799df63ae6261e",
                    "CameraRollDomain",
                    PHOTO.decode(),
                    4096,
                ),
                ("d32f31ac0704941bb08b270b3bb6b96fd8b02499", "CameraRollDomain", movie, 4096),
            ],
        )
        self.assertEqual(self.path.read_bytes(), data)

    def test_empty_manifest(self):
        self.assertEqual(self.read_entries(HEADER), [])

    def test_truncation_at_every_byte_of_a_record(self):
        data = HEADER + record(properties=[(b"attr", b"binary")])
        for size in range(len(data)):
            if size == len(HEADER):
                continue  # Valid empty manifest
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, "Truncated"):
                self.read_entries(data[:size])

    def test_reject_invalid_header_names_and_encrypted_records(self):
        for data in [
            b"mbdx\x02\x00",
            b"mbdb\x06\x00",
            HEADER + record(path=None),
            HEADER + record(path=b"bad\x00name"),
            HEADER + record(path=b"\xff"),
            HEADER + record(key=b"dummy"),
        ]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.read_entries(data)
