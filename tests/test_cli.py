"""Exercise the public CLI against disposable Finder-style backups."""

import hashlib
import os
import plistlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
CAMERA = "CameraRollDomain"
STILL = "Media/DCIM/100APPLE/IMG_0012.HEIC"
MOVIE = "Media/DCIM/100APPLE/IMG_0012.MOV"


def plist(values):
    return plistlib.dumps(values, fmt=plistlib.FMT_BINARY)


def tree_state(root):
    """Track file contents and writes, ignoring ordinary access-time changes."""
    return {
        path.relative_to(root): (
            path.stat().st_mtime_ns,
            path.read_bytes() if path.is_file() else None,
        )
        for path in root.rglob("*")
    }


class CliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="iphone backup tests ")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / "MobileSync" / "Backup"
        self.source = self.root / "summer-phone"
        self.dest = self.home / "exported photos"
        self.source.mkdir(parents=True)
        (self.source / "Manifest.plist").write_bytes(plist({"IsEncrypted": False}))
        (self.source / "Info.plist").write_bytes(plist({"Device Name": "Test iPhone"}))
        (self.source / "Status.plist").write_bytes(plist({"SnapshotState": "finished"}))
        self.db = self.source / "Manifest.db"
        with closing(sqlite3.connect(self.db)) as db:
            db.execute(
                "CREATE TABLE Files (fileID TEXT PRIMARY KEY, domain TEXT, "
                "relativePath TEXT, flags INTEGER, file BLOB)"
            )
            db.commit()

    def add_file(self, path, data, domain=CAMERA, flags=1):
        # Finder names blobs after the domain and relative path, not their contents.
        file_id = hashlib.sha1(f"{domain}-{path}".encode(), usedforsecurity=False).hexdigest()
        blob = self.source / file_id[:2] / file_id
        blob.parent.mkdir(exist_ok=True)
        blob.write_bytes(data)
        metadata = plist({"$objects": ["$null", {"Size": len(data)}]})
        with closing(sqlite3.connect(self.db)) as db:
            db.execute(
                "INSERT INTO Files VALUES (?, ?, ?, ?, ?)",
                (file_id, domain, path, flags, metadata),
            )
            db.commit()
        return blob

    def cli(self, *args, success=True):
        result = subprocess.run(
            [sys.executable, "-m", "iphone_backup_photos", *args],
            cwd=PROJECT,
            check=False,
            env={**os.environ, "HOME": str(self.home), "PYTHONDONTWRITEBYTECODE": "1"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )
        output = result.stdout + result.stderr
        self.assertNotIn("Traceback", output)
        if success is not None:
            self.assertEqual(result.returncode == 0, success, output)
        return output

    def test_scan_lists_backups_without_unlocking_or_writing(self):
        for n in range(7):
            self.add_file(f"Media/DCIM/100APPLE/IMG_{n:04}.JPG", b"still")
        encrypted = self.root / "older-phone"
        encrypted.mkdir()
        (encrypted / "Manifest.plist").write_bytes(plist({"IsEncrypted": True}))
        (encrypted / "Manifest.db").write_bytes(b"opaque")
        before = tree_state(self.root)
        output = self.cli("scan", self.root, success=None)
        self.assertIn(self.source.name, output)
        self.assertIn(encrypted.name, output)
        self.assertIn("encrypted", output.lower())
        self.assertNotIn("password:", output.lower())
        self.assertRegex(output, r"\b7\b")
        self.assertEqual(tree_state(self.root), before)

    def test_export_preserves_live_pairs_names_and_original_bytes(self):
        media = {
            STILL: b"\0\0\0\x18ftypheic\xff\0",
            MOVIE: b"\0\0\0\x14ftypqt  \0\n",
            "Media/DCIM/100APPLE/IMG_0012.AAE": b"sidecar",
            "Media/PhotoData/Mutations/DCIM/100APPLE/IMG_0012/Adjustments/FullSizeRender.jpg": b"edit",
            "Media/DCIM/102APPLE/IMG_0012.HEIC": b"different photo, same name",
            "Media/DCIM/103APPLE/July 4 - 夏.jpg": b"\xff\xd8\xff\xe1Exif\0\0\xff\xd9",
        }
        for path, data in media.items():
            self.add_file(path, data)
        self.add_file("Media/PhotoData/Thumbnails/IMG_0012.JPG", b"thumbnail")
        self.add_file("Media/DCIM/.thumbnails/IMG_0012.jpg", b"small preview")
        self.add_file("Media/PhotoData/CPLAssets/one.HEIC", b"cloud cache")
        self.add_file("Media/DCIM/100APPLE/other.jpg", b"private app", domain="AppDomain-Example")
        self.add_file("Media/DCIM/100APPLE/link.jpg", b"link", flags=4)
        before = tree_state(self.root)
        self.cli("export", self.source, self.dest)
        for path, data in media.items():
            self.assertEqual((self.dest / CAMERA / path).read_bytes(), data)
        self.assertFalse((self.dest / CAMERA / "Media/PhotoData/Thumbnails/IMG_0012.JPG").exists())
        self.assertFalse((self.dest / CAMERA / "Media/DCIM/.thumbnails").exists())
        self.assertFalse((self.dest / CAMERA / "Media/PhotoData/CPLAssets").exists())
        self.assertFalse((self.dest / "AppDomain-Example").exists())
        self.assertFalse((self.dest / CAMERA / "Media/DCIM/100APPLE/link.jpg").exists())
        self.cli("verify", self.dest)
        self.assertEqual(tree_state(self.root), before)

    def test_partial_backup_keeps_available_media_but_fails_verification(self):
        self.add_file(STILL, b"missing").unlink()
        self.add_file(MOVIE, b"surviving video")
        self.cli("export", self.source, self.dest, success=False)
        self.assertEqual((self.dest / CAMERA / MOVIE).read_bytes(), b"surviving video")
        self.assertFalse((self.dest / CAMERA / STILL).exists())
        self.cli("verify", self.dest, success=False)

    def test_verify_detects_same_size_tampering_and_missing_file(self):
        source = self.add_file(STILL, b"original")
        self.cli("export", self.source, self.dest)
        photo = self.dest / CAMERA / STILL
        photo.write_bytes(b"tampered")
        self.assertEqual(source.read_bytes(), b"original")
        self.cli("verify", self.dest, success=False)
        photo.unlink()
        self.cli("verify", self.dest, success=False)

    def test_refuses_existing_destination_even_when_empty(self):
        self.add_file(STILL, b"original")
        self.dest.mkdir()
        self.cli("export", self.source, self.dest, success=False)
        self.assertEqual(list(self.dest.iterdir()), [])
        target = self.dest / CAMERA / STILL
        target.parent.mkdir(parents=True)
        target.write_bytes(b"precious")
        before = tree_state(self.dest)
        self.cli("export", self.source, self.dest, success=False)
        self.assertEqual(tree_state(self.dest), before)

    def test_refuses_output_inside_backup_even_through_alias(self):
        self.add_file(STILL, b"original")
        alias = self.home / "shortcut"
        alias.symlink_to(self.source, target_is_directory=True)
        before = tree_state(self.root)
        for parent in (self.source, alias):
            with self.subTest(parent=parent):
                self.cli("export", self.source, parent / "out", success=False)
                self.assertEqual(tree_state(self.root), before)

    def test_rejects_parent_traversal_from_manifest(self):
        self.add_file("Media/DCIM/../../../../escape.jpg", b"untrusted")
        self.cli("export", self.source, self.dest, success=False)
        self.assertFalse((self.home / "escape.jpg").exists())

    def test_rejects_link_to_unrelated_file_in_place_of_blob(self):
        blob = self.add_file(STILL, b"placeholder")
        private = self.home / "unrelated"
        private.write_bytes(b"unrelated bytes")
        blob.unlink()
        blob.symlink_to(private)
        self.cli("export", self.source, self.dest, success=False)
        self.assertFalse((self.dest / CAMERA / STILL).exists())

    def test_refuses_unfinished_manifest_without_touching_journal(self):
        self.add_file(STILL, b"original")
        (self.source / "Manifest.db-wal").write_bytes(b"unfinished")
        before = tree_state(self.root)
        self.cli("export", self.source, self.dest, success=False)
        self.assertEqual(tree_state(self.root), before)

    def test_edits_sidecars_and_opt_in_local_cloud_assets(self):
        edit = "Media/PhotoData/Mutations/DCIM/100APPLE/IMG_0012/Adjustments/FullSizeRender.JPG"
        cloud = "Media/PhotoData/CPLAssets/group/asset.mov"
        aae = "Media/DCIM/100APPLE/IMG_0012.AAE"
        self.add_file(edit, b"edited")
        self.add_file(cloud, b"cloud")
        self.add_file(aae, b"sidecar", domain="MediaDomain")
        self.cli("export", self.source, self.dest)
        self.assertEqual((self.dest / CAMERA / edit).read_bytes(), b"edited")
        self.assertEqual((self.dest / "MediaDomain" / aae).read_bytes(), b"sidecar")
        self.assertFalse((self.dest / CAMERA / cloud).exists())
        other = self.home / "including cloud"
        self.cli("export", self.source, other, "--include-cloud")
        self.assertEqual((other / CAMERA / cloud).read_bytes(), b"cloud")

    def test_truncated_source_and_empty_file(self):
        self.add_file(STILL, b"longer than expected").write_bytes(b"short")
        self.add_file(MOVIE, b"")
        self.cli("scan", self.source, success=False)
        self.cli("export", self.source, self.dest, success=False)
        self.assertFalse((self.dest / CAMERA / STILL).exists())
        self.assertFalse((self.dest / CAMERA / MOVIE).exists())
        self.cli("verify", self.dest, success=False)

    def test_interrupted_report_and_symlink_in_export(self):
        original = self.add_file(STILL, b"original")
        self.cli("export", self.source, self.dest)
        out = self.dest / CAMERA / STILL
        out.unlink()
        out.symlink_to(original)
        self.cli("verify", self.dest, success=False)
        report = self.dest / "export.jsonl"
        report.write_bytes(report.read_bytes().splitlines()[0])
        self.cli("verify", self.dest, success=False)

    def test_no_media_and_invalid_manifests_leave_no_destination(self):
        self.cli("export", self.source, self.dest, success=False)
        self.assertFalse(self.dest.exists())
        self.db.write_bytes(b"not a database")
        self.cli("export", self.source, self.dest, success=False)
        self.assertFalse(self.dest.exists())
        (self.source / "Manifest.plist").write_bytes(b"<plist>invalid")
        self.cli("scan", self.source, success=False)

    def test_supports_minimal_manifest_and_flat_blob(self):
        blob = self.add_file(STILL, b"original")
        blob.rename(self.source / blob.name)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("ALTER TABLE Files RENAME COLUMN file TO other")
            db.commit()
        self.cli("export", self.source, self.dest)
        self.assertEqual((self.dest / CAMERA / STILL).read_bytes(), b"original")
