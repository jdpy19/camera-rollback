"""Build a portable application using the same entry point as python -m."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]


def build(output: Path) -> None:
    package = ROOT / "iphone_backup_photos"
    output.parent.mkdir(exist_ok=True)
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for path in (ROOT / "LICENSE", ROOT / "README.md", *sorted(package.glob("*.py"))):
            archive.write(path, path.relative_to(ROOT))
        # A generated zipapp launcher discards the return code from main().
        archive.write(package / "__main__.py", "__main__.py")


if __name__ == "__main__":
    target = ROOT / "dist" / "iphone-backup-photos.pyz"
    build(target)
    print(target)
