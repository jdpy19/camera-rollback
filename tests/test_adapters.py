"""Legacy integration and the public interface of the optional password reader."""

import io
import plistlib
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from iphone_backup_photos.cli import main
from tests.test_mbdb import HEADER, PHOTO, record

try:
    import iphone_backup_decrypt
except ImportError:
    iphone_backup_decrypt = None


class AdapterTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name) / "source"
        self.source.mkdir()
        self.dest = self.source.with_name("dest")
        self.out = self.dest / "CameraRollDomain" / PHOTO.decode()
        self.log = io.StringIO()

    def run_cli(self, *args):
        with redirect_stdout(self.log), redirect_stderr(self.log):
            return main([str(arg) for arg in args])

    def test_legacy_export(self):
        (self.source / "Manifest.mbdb").write_bytes(HEADER + record())
        photo = self.source / "343e26971dfe9c395c425c0ccf799df63ae6261e"
        photo.write_bytes(b"X" * 4096)
        self.assertEqual(self.run_cli("export", self.source, self.dest), 0)
        self.assertEqual(self.out.read_bytes(), photo.read_bytes())
        self.assertEqual(self.run_cli("verify", self.dest), 0)

    def test_legacy_encryption_is_explicitly_unsupported(self):
        (self.source / "Manifest.mbdb").write_bytes(HEADER + record(key=b"key"))
        self.assertEqual(self.run_cli("export", self.source, self.dest), 1)
        self.assertIn("unsupported", self.log.getvalue())
        self.assertFalse(self.dest.exists())

    @unittest.skipUnless(iphone_backup_decrypt, "install the encrypted extra for API contract test")
    def test_encrypted_adapter_with_mock_reader(self):
        (self.source / "Manifest.plist").write_bytes(plistlib.dumps({"IsEncrypted": True}))
        (self.source / "Manifest.db").write_bytes(b"opaque index")
        asset_id = "a" * 40
        (self.source / "aa").mkdir()
        (self.source / "aa" / asset_id).write_bytes(b"opaque photo")

        def extract(*, relative_path, domain_like, output_filename):
            self.assertEqual(relative_path, PHOTO.decode())
            self.assertEqual(domain_like, "CameraRollDomain")
            Path(output_filename).write_bytes(b"original")

        with (
            closing(sqlite3.connect(":memory:")) as db,
            patch.object(iphone_backup_decrypt, "EncryptedBackup", autospec=True) as reader,
            patch("getpass.getpass", return_value="synthetic-password"),
        ):
            db.execute("CREATE TABLE Files(fileID,domain,relativePath,flags)")
            db.execute(
                "INSERT INTO Files VALUES (?, ?, ?, 1)",
                (asset_id, "CameraRollDomain", PHOTO.decode()),
            )
            instance = reader.return_value
            instance.manifest_db_cursor.return_value.__enter__.return_value = db.cursor()
            instance.extract_file.side_effect = extract
            self.assertEqual(self.run_cli("export", self.source, self.dest), 0, self.log.getvalue())
            reader.assert_called_once_with(
                backup_directory=str(self.source.resolve()), passphrase="synthetic-password"
            )
            self.assertEqual(self.out.read_bytes(), b"original")
            instance.manifest_db_cursor.return_value.__enter__.return_value = db.cursor()
            self.assertEqual(
                self.run_cli("diagnose", "--unlock", self.source), 0, self.log.getvalue()
            )
            self.assertRegex(self.log.getvalue(), r"Camera roll\s+1/1")
            instance.extract_file.assert_called_once()
            self.assertNotIn("synthetic-password", self.log.getvalue())
            self.assertNotIn("synthetic-password", (self.dest / "export.jsonl").read_text())
