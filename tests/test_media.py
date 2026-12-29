"""Check recovery scopes and file signatures with synthetic manifest paths and headers."""

import unittest

from iphone_backup_photos.media import classify, detect_extension, kind_for_path


class CategoryTests(unittest.TestCase):
    def test_photo_library_scopes(self):
        cases = {
            "Media/DCIM/100APPLE/IMG_1.jpg": "camera",
            "DCIM/101APPLE/IMG_1": "camera",
            "Media/PhotoData/Mutations/DCIM/101APPLE/Adjustments/FullSizeRender.jpg": "camera",
            "PhotoData/CPLAssets/group1/file": "cloud",
            "Media/PhotoData/Thumbnails/V2/DCIM/101APPLE/file": "thumbnails",
            "Media/DCIM/100APPLE/.thumbs/file": "thumbnails",
            "Media/DCIM/.thumbnails/file": "thumbnails",
            "Media/PhotoData/CPLAssets/Thumbnails/file": "thumbnails",
            "Media/PhotoData/Previews/file": "previews",
            "Media/PhotoData/Derivatives/file": "previews",
            "Media/PhotoData/PhotoCloudSharingData/group1/Previews/file": "shared",
            "Media/PhotoStreamsData/file": "shared",
            "Media/PhotoData/SharedAlbums/file": "shared",
        }
        for relative, category in cases.items():
            with self.subTest(relative=relative):
                self.assertEqual(classify("CameraRollDomain", relative), category)
                self.assertEqual(classify("mediadomain", relative.upper()), category)
                self.assertIsNone(classify("HomeDomain", relative))
                self.assertIsNone(classify("AppDomain-Example", relative))

    def test_messages_restricted_to_attachment_tree(self):
        path = "Library/SMS/Attachments/ab/cd/Thumbnails/item.png"
        for domain in ("HomeDomain", "MediaDomain"):
            self.assertEqual(classify(domain, path), "messages")
            self.assertEqual(classify(domain, "Media/" + path), "messages")
            self.assertIsNone(classify(domain, "Library/SMS/Attachments2/item.png"))
            self.assertIsNone(classify(domain, "Library/SMS/Attachments/.Trash/item.png"))
        self.assertIsNone(classify("AppDomain-Example", path))

    def test_unknown_and_discarded_paths_stay_excluded(self):
        for relative in (
            "Media/DCIM/.trash/1.JPG",
            "Media/PhotoData/CPLAssets/Trash/1.JPG",
            "Media/PhotoStreamsData/.Trashes/1.JPG",
            "Media/PhotoData/Previews/Recently Deleted/1.JPG",
            "Media/DCIM-other/1.JPG",
            "Media/PhotoData/Other/Thumbnails/1.JPG",
            "Media/Unrelated/DCIM/1.JPG",
            "Media/PhotoData/Photos.sqlite",
            "Library/Previews/1.JPG",
        ):
            with self.subTest(relative=relative):
                self.assertIsNone(classify("CameraRollDomain", relative))

    def test_filename_kinds(self):
        for name, expected in (
            ("EXAMPLE.DnG", "photo"),
            ("example.HeIf", "photo"),
            ("clip.3GP", "video"),
            ("edit.AAE", "sidecar"),
            ("clip.mov/no_ext", None),
            ("data.ithmb", None),
        ):
            self.assertEqual(kind_for_path(name), expected)


def ftyp(major, compatible=b""):
    return (16 + len(compatible)).to_bytes(4, "big") + b"ftyp" + major + bytes(4) + compatible


class SignatureTests(unittest.TestCase):
    def test_supported_signatures(self):
        for header, expected in (
            (b"\xff\xd8\xff\xe1Exif", ".jpg"),
            (b"\x89PNG\r\n\x1a\n", ".png"),
            (b"GIF89a", ".gif"),
            (b"MM\x00*", ".tiff"),
            (b"II*\x00", ".tiff"),
            (b"RIFF\x20\x00\x00\x00WEBPVP8X", ".webp"),
            (ftyp(b"mif1", b"heic"), ".heic"),
            (ftyp(b"heix", b"mif1"), ".heic"),
            (ftyp(b"mif1"), ".heif"),
            (ftyp(b"avif", b"mif1"), ".avif"),
            (ftyp(b"qt  "), ".mov"),
            (ftyp(b"M4V "), ".m4v"),
            (ftyp(b"3gp4"), ".3gp"),
            (ftyp(b"3g2a"), ".3g2"),
            (ftyp(b"isom", b"iso2avc1mp41"), ".mp4"),
        ):
            with self.subTest(header=header):
                self.assertEqual(detect_extension(header), expected)
                self.assertIn(kind_for_path("item" + expected), {"photo", "video"})

    def test_unrecognized_truncated_and_audio_headers(self):
        for data in (
            b"",
            b"\xff\xd8",
            b"RIFF\0\0\0\0WAVE",
            b"other\xff\xd8\xff",
            ftyp(b"heic")[:12],
            b"\0\0\0\x0cftypheic" + bytes(4),
            ftyp(b"M4A ", b"isommp42"),
            ftyp(b"isom", b"M4B mp42"),
            ftyp(b"isom") + b"heic",
            ftyp(b"isom")[:12] + b"heic",
            ftyp(b"isom", b"iso2" * 12 + b"heic"),
        ):
            with self.subTest(data=data):
                self.assertIsNone(detect_extension(data))
