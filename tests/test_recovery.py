"""Exercise optional recovery paths through the public CLI."""

import unittest

from tests import test_cli

CAMERA = test_cli.CAMERA
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 32 + b"\xff\xd9"
MESSAGES = "Library/SMS/Attachments/00/ab"


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.backup = test_cli.CliTests()
        self.addCleanup(self.backup.doCleanups)
        self.backup.setUp()

    def check_export(self, name, expected, *options):
        backup = self.backup
        dest = backup.home / name
        output = backup.cli("scan", backup.source, *options)
        self.assertRegex(output, rf"\bPhotos: {len(expected)}\b")
        backup.cli("export", backup.source, dest, *options)
        files = {
            p.relative_to(dest).as_posix(): p.read_bytes()
            for p in dest.rglob("*")
            if p.is_file() and p != dest / "export.jsonl"
        }
        self.assertEqual(files, expected)
        backup.cli("verify", dest)

    def test_each_category_needs_its_own_opt_in(self):
        backup = self.backup
        categories = {
            "cloud": (CAMERA, "Media/PhotoData/CPLAssets/group/IMG_1.HEIC"),
            "thumbnails": (CAMERA, "Media/PhotoData/Thumbnails/IMG_1.JPG"),
            "previews": (CAMERA, "Media/PhotoData/Previews/IMG_1.JPG"),
            "shared": (CAMERA, "Media/PhotoData/PhotoCloudSharingData/group/IMG_1.JPG"),
            "messages": ("HomeDomain", f"{MESSAGES}/IMG_1.JPG"),
        }
        backup.add_file(test_cli.STILL, b"original")
        original = {f"{CAMERA}/{test_cli.STILL}": b"original"}
        for name, (domain, path) in categories.items():
            backup.add_file(path, name.encode(), domain)
        backup.add_file("Media/DCIM/.trash/hidden.jpg", JPEG)
        backup.add_file(f"{MESSAGES}/private.jpg", JPEG, "AppDomain-Example")
        backup.add_file("Library/other.jpg", JPEG, "HomeDomain")
        before = test_cli.tree_state(backup.root)
        self.check_export("default", original)
        for name, (domain, path) in categories.items():
            with self.subTest(category=name):
                expected = original | {f"{domain}/{path}": name.encode()}
                self.check_export(name, expected, f"--include-{name}")
        self.assertEqual(test_cli.tree_state(backup.root), before)

    def test_signatures_append_extensions_without_expanding_scope(self):
        backup = self.backup
        base = "Media/DCIM/100APPLE"
        backup.add_file(test_cli.STILL, b"original")
        backup.add_file(f"{base}/no_extension", JPEG)
        backup.add_file(f"{base}/unknown.bin", JPEG)
        backup.add_file(f"{base}/invalid.bin", b"unrecognized")
        backup.add_file(f"{base}/ignored", JPEG, "AppDomain-Example")
        backup.add_file(f"{base}/.trash/ignored", JPEG)
        backup.add_file(f"{base}/linked", JPEG, flags=4)
        backup.add_file(f"{MESSAGES}/attachment.bin", JPEG, "HomeDomain")
        before = test_cli.tree_state(backup.root)
        expected = {f"{CAMERA}/{test_cli.STILL}": b"original"}
        self.check_export("default", expected)
        expected[f"{CAMERA}/{base}/no_extension.jpg"] = JPEG
        expected[f"{CAMERA}/{base}/unknown.bin.jpg"] = JPEG
        self.check_export("signatures", expected, "--detect-signatures")
        expected[f"HomeDomain/{MESSAGES}/attachment.bin.jpg"] = JPEG
        self.check_export("combined", expected, "--detect-signatures", "--include-messages")
        self.assertEqual(test_cli.tree_state(backup.root), before)

    def test_detected_name_cannot_replace_an_original(self):
        backup = self.backup
        backup.add_file("Media/DCIM/photo", JPEG)
        backup.add_file("Media/DCIM/photo.jpg", b"original")
        before = test_cli.tree_state(backup.root)
        backup.cli("export", backup.source, backup.dest, "--detect-signatures", success=False)
        self.assertFalse(backup.dest.exists())
        self.assertEqual(test_cli.tree_state(backup.root), before)

    def test_signature_detection_refuses_symlinked_content(self):
        backup = self.backup
        source = backup.add_file("Media/DCIM/linked", JPEG)
        unrelated = backup.home / "unrelated"
        unrelated.write_bytes(JPEG)
        source.unlink()
        source.symlink_to(unrelated)
        backup.cli("export", backup.source, backup.dest, "--detect-signatures", success=False)
        self.assertFalse((backup.dest / CAMERA / "Media/DCIM/linked.jpg").exists())
        self.assertEqual(unrelated.read_bytes(), JPEG)

    def test_message_attachment_cannot_escape_destination(self):
        backup = self.backup
        backup.add_file("Library/SMS/Attachments/../../../../../escape.jpg", JPEG, "HomeDomain")
        backup.cli("export", backup.source, backup.dest, "--include-messages", success=False)
        self.assertFalse(backup.dest.exists())
        self.assertFalse((backup.home / "escape.jpg").exists())
