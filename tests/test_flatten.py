"""Exercise flat copies through the public CLI using disposable exports."""

import json
import unicodedata
import unittest

from iphone_backup_photos.flatten import flat_names
from tests import test_cli
from tests.test_cli import CAMERA, MOVIE, STILL, tree_state


class FlattenTests(unittest.TestCase):
    def setUp(self):
        self.b = test_cli.CliTests()
        self.addCleanup(self.b.doCleanups)
        self.b.setUp()
        self.flat = self.b.home / "flat media"
        self.report = self.b.dest / "export.jsonl"

    def make_export(self, files):
        for path, data in files.items():
            self.b.add_file(path, data)
        self.b.cli("export", self.b.source, self.b.dest)

    def test_flat_copy_keeps_only_reported_media_and_preserves_provenance(self):
        self.make_export({STILL: b"photo", MOVIE: b"movie", "Media/DCIM/IMG_0012.AAE": b"edit"})
        (self.b.dest / "untracked.jpg").write_bytes(b"unrelated")
        before = tree_state(self.b.dest)
        self.b.cli("flatten", self.b.dest, self.flat)
        self.assertEqual(tree_state(self.b.dest), before)
        self.assertEqual(
            {p.name for p in self.flat.iterdir()}, {"IMG_0012.HEIC", "IMG_0012.MOV", "export.jsonl"}
        )
        original = [json.loads(line) for line in self.report.read_text().splitlines()[1:]]
        source = {row["path"]: row for row in original if row["kind"] != "sidecar"}
        lines = (self.flat / "export.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(lines[0])["expected"], 2)
        rows = [json.loads(line) for line in lines[1:]]
        self.assertEqual({row["source_path"] for row in rows}, set(source))
        for row in rows:
            old = source[row["source_path"]]
            for key in ("file_id", "kind", "bytes", "sha256"):
                self.assertEqual(row[key], old[key])
            self.assertEqual(
                (self.flat / row["path"]).read_bytes(), (self.b.dest / old["path"]).read_bytes()
            )
        self.b.cli("verify", self.flat)
        (self.flat / "IMG_0012.MOV").write_bytes(b"other")
        self.b.cli("verify", self.flat, success=False)
        self.assertEqual(tree_state(self.b.dest), before)

    def test_colliding_live_pairs_share_suffix_and_skip_reserved_names(self):
        self.make_export(
            {
                STILL: b"photo 1",
                MOVIE: b"movie 1",
                STILL.replace("100APPLE", "101APPLE"): b"photo 2",
                MOVIE.replace("100APPLE", "101APPLE"): b"movie 2",
                "Media/DCIM/102APPLE/IMG_0012-2.HEIC": b"reserved",
            }
        )
        self.b.cli("flatten", self.b.dest, self.flat)
        self.assertEqual(
            {p.name: p.read_bytes() for p in self.flat.iterdir() if p.name != "export.jsonl"},
            {
                "IMG_0012.HEIC": b"photo 1",
                "IMG_0012.MOV": b"movie 1",
                "IMG_0012-2.HEIC": b"reserved",
                "IMG_0012-3.HEIC": b"photo 2",
                "IMG_0012-3.MOV": b"movie 2",
            },
        )
        self.b.cli("verify", self.flat)

    def test_collision_check_handles_case_and_unicode_across_folders(self):
        self.make_export(
            {"Media/DCIM/100APPLE/Café.JPG": b"one", "Media/DCIM/101APPLE/cafe\u0301.jpg": b"two"}
        )
        self.b.cli("flatten", self.b.dest, self.flat)
        photos = [p for p in self.flat.iterdir() if p.suffix.lower() == ".jpg"]
        self.assertEqual({p.read_bytes() for p in photos}, {b"one", b"two"})
        self.assertEqual(len({unicodedata.normalize("NFC", p.name).casefold() for p in photos}), 2)
        self.b.cli("verify", self.flat)

    def test_refuses_existing_destination_and_writes_inside_export_or_backup(self):
        self.make_export({STILL: b"original"})
        self.flat.mkdir()
        (self.flat / "IMG_0012.HEIC").write_bytes(b"precious")
        alias = self.b.home / "alias"
        alias.symlink_to(self.b.dest, target_is_directory=True)
        before = tree_state(self.b.home)
        for dest in (self.flat, self.b.dest / "out", alias / "out", self.b.source / "out"):
            with self.subTest(destination=dest):
                self.b.cli("flatten", self.b.dest, dest, success=False)
                self.assertEqual(tree_state(self.b.home), before)

    def test_rejects_tampered_or_linked_source(self):
        self.make_export({STILL: b"original"})
        photo = self.b.dest / CAMERA / STILL
        photo.write_bytes(b"tampered")
        self.b.cli("flatten", self.b.dest, self.flat, success=False)
        self.assertFalse(self.flat.exists())
        photo.unlink()
        other = self.b.home / "outside"
        other.write_bytes(b"original")
        photo.symlink_to(other)
        self.b.cli("flatten", self.b.dest, self.b.home / "linked", success=False)
        self.assertEqual(other.read_bytes(), b"original")

    def test_refuses_broken_or_partial_reports(self):
        self.make_export({STILL: b"photo"})
        header, row = map(json.loads, self.report.read_text().splitlines())
        reports = [
            "not JSON",
            json.dumps(header),
            json.dumps(header) + "\n" + json.dumps({**row, "error": "missing"}),
            json.dumps({**header, "unreadable_headers": 1}) + "\n" + json.dumps(row),
        ]
        for index, content in enumerate(reports):
            with self.subTest(index=index):
                self.report.write_text(content)
                self.b.cli("flatten", self.b.dest, self.b.home / f"out-{index}", success=False)

    def test_removes_partial_copy_if_a_later_file_fails(self):
        self.make_export({STILL: b"original", MOVIE: b"movie"})
        (self.b.dest / CAMERA / MOVIE).write_bytes(b"wrong")
        before = tree_state(self.b.dest)
        self.b.cli("flatten", self.b.dest, self.flat, success=False)
        self.assertFalse(self.flat.exists())
        self.assertEqual(tree_state(self.b.dest), before)

    def test_identical_files_kept_and_new_extensions_preserved(self):
        data = b"GIF89a" + bytes(20)
        self.b.add_file("Media/DCIM/100APPLE/lost.bin", data)
        self.b.add_file("Media/DCIM/101APPLE/lost.bin", data)
        self.b.cli("export", self.b.source, self.b.dest, "--detect-signatures")
        self.b.cli("flatten", self.b.dest, self.flat)
        for name in ("lost.bin.gif", "lost.bin-2.gif"):
            self.assertEqual((self.flat / name).read_bytes(), data)
        self.b.cli("verify", self.flat)

    def test_name_planning_is_stable_with_long_names_and_case_collisions(self):
        long_name = "夏" * 83
        rows = [
            {"path": f"{folder}/{long_name}.{suffix}"}
            for folder in ("one", "two")
            for suffix in ("HEIC", "MOV")
        ] + [{"path": "one/Still.jpg"}, {"path": "one/still.JPG"}]
        planned = list(flat_names(rows))
        self.assertEqual(planned, list(flat_names(rows[::-1])))
        names = [name.casefold() for _, name in planned]
        self.assertEqual(len(set(names)), len(rows))
        self.assertTrue(all(len(name.encode()) <= 255 for name in names))

    def test_rejects_export_with_only_sidecars(self):
        self.make_export({"Media/DCIM/IMG_0012.AAE": b"adjustments"})
        self.b.cli("flatten", self.b.dest, self.flat, success=False)
        self.assertFalse(self.flat.exists())
