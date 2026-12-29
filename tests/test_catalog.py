"""Read-only catalog checks against disposable SQLite files."""

import io
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from iphone_backup_photos.backup import Asset, Backup
from iphone_backup_photos.catalog import CatalogStats, inspect_catalog
from tests.test_cli import tree_state


class CatalogTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="catalog # ")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "Manifest.db").touch()
        self.backup = Backup(self.root)
        self.asset = Asset(
            "a" * 40, "CameraRollDomain", "Media/PhotoData/Photos.sqlite", "catalog", None
        )
        self.catalog = self.root / "aa" / self.asset.file_id
        self.catalog.parent.mkdir()

    def create_catalog(self, table, rows):
        with closing(sqlite3.connect(self.catalog)) as db:
            db.execute(f"CREATE TABLE {table} (ZDIRECTORY TEXT, ZFILENAME TEXT)")
            db.executemany(f"INSERT INTO {table} VALUES (?, ?)", rows)
            db.commit()

    def test_matches_paths_not_names_and_leaves_catalog_unchanged(self):
        self.create_catalog(
            "ZASSET",
            [
                ("DCIM/100APPLE", "IMG_1.JPG"),
                ("Media/DCIM/101APPLE", "IMG_1.JPG"),
                ("/private/var/mobile/Media/DCIM/100APPLE/", "IMG_2.MOV"),
                ("PhotoData/CPLAssets/group1", "cloud.heic"),
                (None, "IMG_1.JPG"),
                ("DCIM/100APPLE", None),
                ("DCIM/100APPLE", "a/b.jpg"),
                ("DCIM/../100APPLE", "leaf.jpg"),
                ("Other", "other.png"),
            ],
        )
        before = tree_state(self.root)
        present = {
            "media/dcim/100apple/img_1.jpg",
            "media/dcim/100apple/img_2.mov",
            "media/photodata/cplassets/group1/cloud.heic",
        }
        self.assertEqual(
            inspect_catalog(self.backup, self.asset, present), CatalogStats(9, 3, 1, 5)
        )
        self.assertEqual(tree_state(self.root), before)

    def test_older_schema_and_no_empty_database_fallback(self):
        self.create_catalog("zgenericasset", [])
        with closing(sqlite3.connect(self.catalog)) as db:
            db.execute("CREATE TABLE ZASSET (Z_PK INTEGER)")
        self.assertEqual(inspect_catalog(self.backup, self.asset, set()), CatalogStats(0, 0, 0, 0))

    def test_unreadable_unsupported_and_linked_catalogs_are_rejected(self):
        with self.assertRaises(ValueError):
            inspect_catalog(self.backup, self.asset, set())
        self.assertFalse(self.catalog.exists())
        self.catalog.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            inspect_catalog(self.backup, self.asset, set())
        self.catalog.unlink()
        with closing(sqlite3.connect(self.catalog)) as db:
            db.execute(
                "CREATE VIEW ZASSET AS SELECT 'DCIM/100APPLE' AS ZDIRECTORY, 'x' AS ZFILENAME"
            )
        with self.assertRaises(ValueError):
            inspect_catalog(self.backup, self.asset, set())
        self.catalog.unlink()
        self.catalog.symlink_to(self.root / "Manifest.db")
        for asset in (self.asset, replace(self.asset, file_id="../../private")):
            with self.assertRaises(ValueError) as error:
                inspect_catalog(self.backup, asset, set())
            self.assertNotIn(self.asset.file_id, str(error.exception))
            self.assertNotIn("private", str(error.exception))

    def test_encrypted_catalog_is_temporary_even_on_error(self):
        self.create_catalog("ZGENERICASSET", [("DCIM/100APPLE", "IMG.JPG")])
        plaintext = self.catalog.read_bytes()
        self.catalog.write_bytes(b"ciphertext")
        self.backup.encrypted = True
        self.backup.reader = Mock()
        paths = []

        def extract(*, relative_path, domain_like, output_filename):
            self.assertEqual(relative_path, self.asset.relative)
            self.assertEqual(domain_like, self.asset.domain)
            output = Path(output_filename)
            paths.append(output)
            self.assertFalse(output.is_relative_to(self.root))
            self.assertEqual(output.parent.stat().st_mode & 0o077, 0)
            print(output_filename)
            print(relative_path, file=sys.stderr)
            output.write_bytes(plaintext)
            if len(paths) > 1:
                raise ValueError("sensitive path")

        self.backup.reader.extract_file.side_effect = extract
        with redirect_stdout(io.StringIO()) as output, redirect_stderr(output):
            with self.assertRaises(ValueError):
                inspect_catalog(self.backup, replace(self.asset, domain="%"), set())
            self.backup.reader.extract_file.assert_not_called()
            self.assertEqual(
                inspect_catalog(self.backup, self.asset, set()), CatalogStats(1, 0, 1, 0)
            )
            with self.assertRaises(ValueError) as error:
                inspect_catalog(self.backup, self.asset, set())
        self.assertNotIn("sensitive", str(error.exception))
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(len(paths), 2)
        self.assertTrue(all(not path.parent.exists() for path in paths))
        self.assertEqual(self.catalog.read_bytes(), b"ciphertext")

    def create_wal(self, *, reuse=False):
        asset = replace(self.asset, file_id="b" * 40, relative=self.asset.relative + "-wal")
        wal = self.root / "bb" / asset.file_id
        wal.parent.mkdir()
        source = self.root / "source.db"
        with closing(sqlite3.connect(source)) as db:
            db.execute("CREATE TABLE ZASSET (ZDIRECTORY TEXT, ZFILENAME TEXT)")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
            if reuse:
                for number in range(3):
                    db.execute(
                        "INSERT INTO ZASSET VALUES ('DCIM/101APPLE', ?)", (f"old{number}.jpg",)
                    )
                    db.commit()
                db.execute("PRAGMA wal_checkpoint(RESTART)").fetchall()
            db.execute("INSERT INTO ZASSET VALUES ('DCIM/100APPLE','new.jpg')")
            db.commit()
            # Capture the main file and the committed frames before the writer closes.
            self.catalog.write_bytes(source.read_bytes())
            wal.write_bytes(source.with_name("source.db-wal").read_bytes())
        source.unlink()
        return asset, wal

    def test_committed_catalog_row_only_in_wal(self):
        asset, _ = self.create_wal()
        present = {"media/dcim/100apple/new.jpg"}
        before = tree_state(self.root)
        self.assertEqual(
            inspect_catalog(self.backup, self.asset, present), CatalogStats(0, 0, 0, 0)
        )
        self.assertEqual(
            inspect_catalog(self.backup, self.asset, present, asset), CatalogStats(1, 1, 0, 0)
        )
        self.assertEqual(tree_state(self.root), before)

    def test_reused_wal_ignores_stale_frames(self):
        asset, _ = self.create_wal(reuse=True)
        result = inspect_catalog(self.backup, self.asset, {"media/dcim/100apple/new.jpg"}, asset)
        self.assertEqual(result, CatalogStats(4, 1, 3, 0))

    def test_encrypted_wal_and_catalog_read_in_same_private_directory(self):
        asset, wal = self.create_wal()
        content = {self.asset.relative: self.catalog.read_bytes(), asset.relative: wal.read_bytes()}
        self.backup.encrypted = True
        self.backup.reader = Mock()
        paths = []

        def extract(*, relative_path, domain_like, output_filename):
            self.assertEqual(domain_like, self.asset.domain)
            output = Path(output_filename)
            paths.append(output)
            output.write_bytes(content[relative_path])

        self.backup.reader.extract_file.side_effect = extract
        self.catalog.write_bytes(b"opaque")
        wal.write_bytes(b"opaque")
        before = tree_state(self.root)
        result = inspect_catalog(self.backup, self.asset, set(), asset)
        self.assertEqual(result, CatalogStats(1, 0, 1, 0))
        self.assertEqual([p.name for p in paths], ["Photos.sqlite", "Photos.sqlite-wal"])
        self.assertEqual(paths[0].parent, paths[1].parent)
        self.assertFalse(paths[0].parent.exists())
        self.assertEqual(tree_state(self.root), before)

    def test_reject_unreliable_wal_and_allow_empty_file(self):
        asset, wal = self.create_wal()
        data = wal.read_bytes()
        for invalid in (data[:-1], bytes(len(data)), b"corrupt", data[:-8] + b"bad-tail"):
            with self.subTest(size=len(invalid)), self.assertRaises(ValueError):
                wal.write_bytes(invalid)
                inspect_catalog(self.backup, self.asset, set(), asset)
        wal.write_bytes(b"")
        self.assertEqual(
            inspect_catalog(self.backup, self.asset, set(), asset), CatalogStats(0, 0, 0, 0)
        )
        wal.unlink()
        with self.assertRaises(ValueError):
            inspect_catalog(self.backup, self.asset, set(), asset)
        wal.symlink_to(self.catalog)
        with self.assertRaises(ValueError):
            inspect_catalog(self.backup, self.asset, set(), asset)
