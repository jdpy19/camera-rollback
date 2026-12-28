# Camera Rollback

Recover photos, videos and Live Photo pairs from **local iPhone backups** without restoring a phone. Camera Rollback reads Finder and iTunes backups on macOS or Linux, preserves the original files, and verifies each export with SHA-256. Everything runs offline.

Use a completed backup. Leave the original intact and work from a copy when possible. You do not need to connect or restore an iPhone.

## Set up with mise

Install [mise](https://mise.jdx.dev/getting-started.html) on macOS or Linux, then run these commands in Terminal.

```sh
git clone https://github.com/jdpy19/camera-rollback.git
cd camera-rollback
mise trust
mise install
mise run setup
mise run photos -- --help
```

Review `mise.toml` before trusting a new checkout. Mise selects the project versions of Python and uv. The setup task uses `uv.lock` to install the CLI, encrypted backup reader and Ruff in the project's `.venv`. Run it again after pulling dependency updates. No manual activation is needed.

Setup may download tools and dependencies. The `photos` task runs offline once setup is complete. It never installs packages while reading a backup.

For unencrypted backups you can also use Python 3.10 or newer with only the standard library. Replace `mise run photos` below with `python3 -m iphone_backup_photos` from the checkout or `python3 iphone-backup-photos.pyz` from the folder containing the portable app.

## Recover photos

1. **Find the backups.** In Terminal, run the scan below. The default folder is [Apple's local backup location](https://support.apple.com/en-us/108809). For a different location, pass the parent directory or a single device backup as an argument to `scan`.

   ```sh
   mise run photos scan
   ```

   Each result shows the folder name, date if available, manifest format and media counts. Encrypted backups are identified without prompting. If macOS denies access, use Finder to copy the entire device folder into a private local directory you can read and pass that path to the tool.

2. **Choose one backup.** Replace the example folder name with the one from the scan. Use a different new output directory for every phone and backup date. Check the available space first.

   ```sh
   source_dir="$HOME/Library/Application Support/MobileSync/Backup/DEVICE-FOLDER"
   destination="$HOME/Pictures/Recovered-iPhone-2019"
   mise run photos export "$source_dir" "$destination"
   ```

3. **Check the export.** This reads the recovered files again and compares their sizes and SHA-256 hashes with the export report.

   ```sh
   mise run photos verify "$destination"
   ```

   Open some early and late photos at full size, confirm dates and play a few videos. Keep matching Live Photo images and movies together when importing to a photo library. Keep the original backup until you have tested independent copies.

## Encrypted backups

The mise setup includes the optional [iphone-backup-decrypt](https://pypi.org/project/iphone-backup-decrypt/) reader. The library targets iOS 13 and newer. Earlier encrypted formats are untested. Encrypted legacy MBDB backups are unsupported.

For a single encrypted backup, use the paths you chose above.

```sh
mise run photos scan --unlock "$source_dir"
mise run photos export "$source_dir" "$destination"
```

Each command prompts locally for the **original backup password**. Do not put it on the command line. The library makes a temporary decrypted copy of the manifest in the system temp directory and attempts to remove it on exit. Use trusted, encrypted storage for temporary files and output. Exports are ordinary, unencrypted media files. The optional reader integration is tested with a mock. Test a known backup before relying on it.

## What's included

- Modern SQLite `Manifest.db` and legacy unencrypted `Manifest.mbdb` version 5.0. The reader recognizes flat and two-character shard layouts for unencrypted files.
- Camera roll media in `CameraRollDomain` and `MediaDomain` under `Media/DCIM`, plus edits under `Media/PhotoData/Mutations/DCIM`. Images, videos and AAE edit sidecars keep their original filenames and directory structure. Original bytes preserve embedded metadata. Filesystem dates may differ.
- Add `--include-cloud` to both scan and export to also consider **local** files under `Media/PhotoData/CPLAssets`. Quality varies. No files are fetched from iCloud.
- Backup records are filtered by domain, path and extension. Messages, app attachments, shared albums, thumbnails, album membership and the Photos database are outside this release. Some photos [already synced with iCloud or from a computer](https://support.apple.com/en-us/108771) may be absent. Check the original Photos library and iCloud separately.

A Live Photo can count as two files. Files with the same name in different folders are preserved separately. The tool never deduplicates by name or backup file ID. Use the SHA-256 field to compare exact copies across exports.

## Output and failures

```text
Recovered-iPhone-2019/
  CameraRollDomain/Media/DCIM/100APPLE/IMG_0001.HEIC
  CameraRollDomain/Media/DCIM/100APPLE/IMG_0001.MOV
  export.jsonl
```

The first report line contains the expected file count. Each following line records a file's relative path, backup file ID, kind, size and SHA-256, or the error encountered. Treat the report as private. Avoid posting real manifests, logs, photos or phone identifiers in issues.

Existing export directories are refused. Missing or empty files and mismatched recorded lengths are flagged. Where possible, other files are still recovered. Check the return code and report before uploading anything. A partial export or failed verification returns a nonzero status. Correct the source issue and retry into a fresh folder. A passing verification checks the exported bytes against the report. It cannot establish whether the original backup contained all photos, whether the files decode, or whether a cloud upload succeeded.

## Develop

```sh
mise run test
mise run lint
mise run build
```

These tasks run setup first. Tests use synthetic backups. The lint task checks code and formatting with Ruff. The build task writes a Python wheel and `dist/iphone-backup-photos.pyz`. The portable application contains this project's Python sources, README and license. To use it with encrypted backups, install the optional reader in the Python environment that runs it.

After changing dependencies in `pyproject.toml`, run `mise exec -- uv lock` and `mise run setup`. Commit the updated `uv.lock` with the dependency change.

[MIT license](LICENSE)
