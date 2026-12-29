"""Classify manifest paths and recognize common media headers without decoding files."""

from pathlib import PurePosixPath

DOMAINS = {"CameraRollDomain", "MediaDomain"}
MESSAGE_DOMAINS = {"HomeDomain", "MediaDomain"}
_PHOTO_DOMAINS = {name.lower() for name in DOMAINS}
_MESSAGE_DOMAINS = {name.lower() for name in MESSAGE_DOMAINS}
IMAGES = {
    ".jpg",
    ".jpeg",
    ".heic",
    ".heif",
    ".png",
    ".gif",
    ".tif",
    ".tiff",
    ".dng",
    ".webp",
    ".avif",
}
VIDEOS = {".mov", ".mp4", ".m4v", ".3gp", ".3g2"}

_SHARED = (
    "photodata/photocloudsharingdata/",
    "photodata/sharedalbums/",
    "photodata/photostreamsdata/",
    "photostreamsdata/",
)
_THUMBNAILS = {".thumbnails", "thumbnails", ".thumbs"}
_PREVIEWS = {"previews", "derivatives"}


def classify(domain: str, relative: str) -> str | None:
    """Select one recovery category. The caller must still validate the original path."""
    domain = domain.lower()
    if domain not in _PHOTO_DOMAINS and domain not in _MESSAGE_DOMAINS:
        return None
    path = relative.lower().removeprefix("media/")
    folders = set(path.split("/")[:-1])
    if folders & {".trash", ".trashes", "trash", "recently deleted"}:
        return None

    # Keep attachments and shared album copies behind their own opt-ins, even for previews.
    if domain in _MESSAGE_DOMAINS and path.startswith("library/sms/attachments/"):
        return "messages"
    if domain not in _PHOTO_DOMAINS:
        return None
    if path.startswith(_SHARED):
        return "shared"
    if path.startswith(("dcim/", "photodata/mutations/dcim/", "photodata/cplassets/")):
        if folders & _THUMBNAILS:
            return "thumbnails"
        if folders & _PREVIEWS:
            return "previews"
        return "cloud" if path.startswith("photodata/cplassets/") else "camera"
    if path.startswith("photodata/"):
        category = path.split("/", 2)[1]
        if category in _THUMBNAILS:
            return "thumbnails"
        if category in _PREVIEWS:
            return "previews"
    return None


def kind_for_path(relative: str) -> str | None:
    ext = PurePosixPath(relative).suffix.lower()
    if ext in IMAGES:
        return "photo"
    if ext in VIDEOS:
        return "video"
    if ext == ".aae":
        return "sidecar"
    return None


def detect_extension(header: bytes) -> str | None:
    """Guess a suffix from at most 64 bytes. A match cannot confirm that the file decodes."""
    header = header[:64]
    if header.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if header.startswith((b"II*\x00", b"MM\x00*")):
        return ".tiff"
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return ".webp"

    # Inspect only complete brands in the first ISO base media ftyp box. Skip the minor version.
    size = int.from_bytes(header[:4], "big")
    if header[4:8] != b"ftyp" or len(header) < 16 or size < 16 or size % 4:
        return None
    major = header[8:12]
    brands = {major} | {header[i : i + 4] for i in range(16, min(size, len(header)) - 3, 4)}
    if brands & {b"M4A ", b"M4B ", b"M4P ", b"F4A ", b"F4B "}:
        return None
    if brands & {b"avif", b"avis"}:
        return ".avif"
    if brands & {b"heic", b"heix", b"hevc", b"hevx", b"heis", b"hevm", b"hevs"}:
        return ".heic"
    if brands & {b"mif1", b"msf1"}:
        return ".heif"
    if major == b"qt  ":
        return ".mov"
    if major == b"M4V ":
        return ".m4v"
    if major.startswith(b"3gp"):
        return ".3gp"
    if major.startswith(b"3g2"):
        return ".3g2"
    if brands & {b"mp41", b"mp42", b"avc1"}:
        return ".mp4"
    return None
