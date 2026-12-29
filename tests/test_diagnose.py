"""End-to-end checks for the difference between skipped, absent and missing media."""

import io
import json
import sqlite3
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from unittest.mock import patch

from iphone_backup_photos.cli import main
from tests import test_cli
from tests.test_mbdb import HEADER, record


class DiagnosisTests(unittest.TestCase):
    def setUp(self):
        self.b = test_cli.CliTests()
        self.addCleanup(self.b.doCleanups)
        self.b.setUp()

    def run_diagnosis(self, *flags, code=0):
        before = test_cli.tree_state(self.b.root)
        with redirect_stdout(io.StringIO()) as output, redirect_stderr(output):
            actual = main(["diagnose", str(self.b.root), *flags])
        text = output.getvalue()
        self.assertEqual(actual, code, text)
        self.assertEqual(test_cli.tree_state(self.b.root), before)
        for secret in (self.b.source.name, str(self.b.root), "IMG_", "PRIVATE", "Test iPhone"):
            self.assertNotIn(secret, text)
        return text

    def test_empty_filtered_and_missing_are_distinct(self):
        self.assertIn("Empty manifest", self.run_diagnosis())
        self.b.add_file("Media/DCIM/PRIVATE.jpg", b"link", flags=4)
        self.b.add_file("Media/Other/PRIVATE.heic", b"other")
        self.b.add_file(test_cli.STILL, b"app", "AppDomain-PRIVATE")
        output = self.run_diagnosis()
        self.assertIn("Manifest rows: 3", output)
        self.assertIn("Regular files: 2", output)
        self.assertIn("outside supported domains: 1", output)
        self.assertIn("Other paths in photo domains: 1", output)
        self.assertIn("Non-file records with media names: 1", output)
        self.assertNotIn("Empty manifest", output)
        self.b.add_file(test_cli.STILL, b"still").unlink()
        self.b.add_file(test_cli.MOVIE, b"film").write_bytes(b"x")
        self.assertRegex(self.run_diagnosis(code=1), r"Camera roll\s+0/1\s+0/1\s+0/0\s+2")

    def test_cloud_only_scan_and_diagnose(self):
        self.b.add_file("Media/PhotoData/CPLAssets/group1/PRIVATE.HEIC", b"photo")
        self.b.add_file("Media/PhotoData/CPLAssets/group1/PRIVATE.unknown", b"unknown")
        self.b.add_file("Media/PhotoData/CPLAssets/group1/PRIVATE.mov", b"missing").unlink()
        scan = self.b.cli("scan", self.b.source)
        self.assertIn("Photos: 0", scan)
        self.assertIn("Local cloud files excluded: 1", scan)
        self.assertIn("Unrecognized files in cloud folders: 1", scan)
        self.assertIn("--include-cloud", scan)
        self.assertRegex(self.run_diagnosis(code=1), r"--include-cloud\s+1/1\s+0/1")
        scan = self.b.cli("scan", self.b.source, "--include-cloud", success=False)
        self.assertIn("Photos: 1", scan)
        self.assertIn("Missing or suspect files: 1", scan)
        self.assertNotIn("Local cloud files excluded", scan)

    def test_all_categories_without_exporting_or_disclosing_paths(self):
        for folder in ("Thumbnails", "Previews", "SharedAlbums"):
            self.b.add_file(f"Media/PhotoData/{folder}/PRIVATE.jpg", b"preview")
        self.b.add_file("Library/SMS/Attachments/PRIVATE.jpg", b"message", "HomeDomain")
        self.b.add_file("Media/DCIM/PRIVATE.bin", b"GIF89a" + bytes(16))
        self.b.add_file("Media/PhotoData/Thumbnails/PRIVATE.ithmb", b"GIF89a" + bytes(16))
        output = self.run_diagnosis()
        for category in ("messages", "thumbnails", "previews", "shared"):
            self.assertRegex(output, rf"--include-{category}\s+1/1")
        self.assertIn("outside the default selection", output)
        self.assertIn("--detect-signatures", output)
        detected = self.run_diagnosis("--detect-signatures")
        self.assertIn("Inferred from file headers: 1", detected)
        self.assertRegex(detected, r"Camera roll\s+1/1")
        self.assertRegex(detected, r"--include-thumbnails\s+1/1")

    def test_catalog_uses_the_manifest_wal_entry(self):
        path = self.b.home / "test.sqlite"
        base = "Media/PhotoData/Photos.sqlite"
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE ZASSET (ZDIRECTORY, ZFILENAME)")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("INSERT INTO ZASSET VALUES ('DCIM/100APPLE', 'IMG_0012.HEIC')")
            db.commit()
            self.b.add_file(base, path.read_bytes())
            self.b.add_file(base + "-wal", path.with_name("test.sqlite-wal").read_bytes())
        self.b.add_file(test_cli.STILL, b"still")
        self.assertIn("Local matches: 1", self.run_diagnosis())

    def test_incomplete_and_unknown_snapshot(self):
        self.b.add_file(test_cli.STILL, b"original")
        status = self.b.source / "Status.plist"
        status.write_bytes(test_cli.plist({"SnapshotState": "pending"}))
        self.assertIn("Incomplete snapshot", self.run_diagnosis(code=1))
        self.assertIn("Incomplete snapshot", self.b.cli("scan", self.b.source, success=False))
        self.b.cli("export", self.b.source, self.b.dest, success=False)
        self.assertFalse(self.b.dest.exists())
        status.unlink()
        self.assertIn("snapshot unknown", self.run_diagnosis())
        journal = self.b.source / "Manifest.db-wal"
        journal.write_bytes(b"unfinished")
        self.assertIn("database journal", self.run_diagnosis(code=1))

    def test_locked_backup_is_skipped_without_password_or_empty_counts(self):
        (self.b.source / "Manifest.plist").write_bytes(test_cli.plist({"IsEncrypted": True}))
        self.b.db.write_bytes(b"opaque")
        with patch("getpass.getpass") as prompt:
            locked = self.run_diagnosis(code=3)
            self.assertIn("Locked encrypted backup", locked)
            self.assertIn("--unlock", locked)
            self.assertNotIn("Camera roll", locked)
            self.assertIn(
                "unencrypted backup", self.run_diagnosis("--unlock", "--detect-signatures", code=1)
            )
            prompt.assert_not_called()

    def test_catalog_is_compared_by_path_and_not_extension_or_basename(self):
        self.b.add_file("DCIM/100APPLE/IMG_1.JPG", b"image", "camerarolldomain")
        self.b.add_file("Media/DCIM/100APPLE/IMG_2.cr3", b"unsupported")
        self.b.add_file("Media/DCIM/100APPLE/IMG_3.HEIC", b"lost").unlink()
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE ZASSET(ZDIRECTORY, ZFILENAME)")
            db.executemany(
                "INSERT INTO ZASSET VALUES(?,?)",
                [
                    ("DCIM/100APPLE", "IMG_1.JPG"),
                    ("DCIM/100APPLE", "IMG_2.cr3"),
                    ("DCIM/100APPLE", "IMG_3.HEIC"),
                    ("DCIM/101APPLE", "IMG_1.JPG"),
                    (None, "PRIVATE.jpg"),
                ],
            )
            db.commit()
            catalog = self.b.home / "catalog"
            with closing(sqlite3.connect(catalog)) as copy:
                db.backup(copy)
        self.b.add_file("Media/PhotoData/Photos.sqlite", catalog.read_bytes())
        output = self.run_diagnosis(code=1)
        self.assertIn("Photos.sqlite rows: 5", output)
        self.assertIn("Local matches: 2", output)
        self.assertIn("No local match: 2", output)
        self.assertIn("Unknown path: 1", output)
        self.b.add_file("Media/PhotoData/Photos.sqlite-journal", b"unfinished")
        self.assertIn("Skipping Photos.sqlite", self.run_diagnosis(code=1))

    def test_unreadable_catalog_and_malformed_path_do_not_hide_other_results(self):
        self.b.add_file(test_cli.STILL, b"good")
        self.b.add_file("Media/PhotoData/Photos.sqlite", b"not a database")
        self.b.add_file("Media/DCIM/../PRIVATE.jpg", b"unsafe")
        output = self.run_diagnosis(code=1)
        self.assertIn("Photos.sqlite is unreadable", output)
        self.assertRegex(output, r"Camera roll\s+1/1")
        self.assertIn("Invalid or unreadable records: 1", output)

    def test_missing_header_does_not_prevent_other_files_from_exporting(self):
        self.b.add_file("Media/DCIM/PRIVATE.bin", b"lost").unlink()
        self.b.add_file(test_cli.STILL, b"survives")
        self.assertIn(
            "Unreadable file headers: 1", self.run_diagnosis("--detect-signatures", code=1)
        )
        self.b.cli("export", self.b.source, self.b.dest, "--detect-signatures", success=False)
        self.assertEqual((self.b.dest / test_cli.CAMERA / test_cli.STILL).read_bytes(), b"survives")
        report = (self.b.dest / "export.jsonl").read_text()
        self.assertEqual(json.loads(report.splitlines()[0])["unreadable_headers"], 1)
        self.b.cli("verify", self.b.dest, success=False)

    def test_multiple_backups_include_legacy_and_continue_after_failure(self):
        legacy = self.b.root / "PRIVATE-legacy"
        legacy.mkdir()
        (legacy / "Manifest.mbdb").write_bytes(HEADER + record())
        (legacy / "343e26971dfe9c395c425c0ccf799df63ae6261e").write_bytes(b"X" * 4096)
        bad = self.b.root / "00-PRIVATE"
        bad.mkdir()
        (bad / "Manifest.db").write_bytes(b"corrupt")
        output = self.run_diagnosis(code=1)
        self.assertIn("Cannot scan Backup 1", output)
        self.assertIn("Regular files in legacy manifest: 1", output)
        self.assertRegex(output, r"Camera roll\s+1/1")
        self.assertIn("Empty manifest", output)
