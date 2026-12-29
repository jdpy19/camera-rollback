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

For unencrypted backups you can also use Python 3.10 or newer with only the standard library. Replace `mise run photos --` below with `python3 -m iphone_backup_photos` from the checkout or `python3 iphone-backup-photos.pyz` from the folder containing the portable app.

## Recover photos

1. **Find the backups.** In Terminal, run the scan below. The default folder is [Apple's local backup location](https://support.apple.com/en-us/108809). For a different location, pass the parent directory or a single device backup as an argument to `scan`.

   ```sh
   mise run photos -- scan
   ```

   Each result shows the folder name, date if available, manifest format and media counts. The scan reports excluded local cloud files separately and identifies locked backups without prompting. If you see zero photos, run `diagnose` before you export. If macOS denies access, use Finder to copy the entire device folder into a private local directory you can read and pass that path to the tool.

2. **Choose one backup.** Replace the example folder name with the one from the scan. Use a different new output directory for every phone and backup date. Check the available space first.

   ```sh
   source_dir="$HOME/Library/Application Support/MobileSync/Backup/DEVICE-FOLDER"
   destination="$HOME/Pictures/Recovered-iPhone-2019"
   mise run photos -- export "$source_dir" "$destination"
   ```

3. **Check the export.** This reads the recovered files again and compares their sizes and SHA-256 hashes with the export report.

   ```sh
   mise run photos -- verify "$destination"
   ```

   Open some early and late photos at full size, confirm dates and play a few videos. Keep matching Live Photo images and movies together when importing to a photo library. Keep the original backup until you have tested independent copies.

4. **Optional — copy photos and videos into one folder.** Use the export folder from step 2 as the source. Choose a new destination outside the backup and export folders. Allow space for a second copy of the media.

   ```sh
   flat="$HOME/Pictures/Recovered-iPhone-2019-Flat"
   mise run photos -- flatten "$destination" "$flat"
   mise run photos -- verify "$flat"
   ```

   `flatten` reads the existing `export.jsonl` and checks file sizes and SHA-256 hashes as it copies. You can use a previous complete export without the phone, original backup or password. The original export stays intact. AAE edit sidecars and files absent from the report stay out of the flat folder.

   When two folders contain `IMG_0012.HEIC` and `IMG_0012.MOV`, the first pair keeps its names. The next pair becomes `IMG_0012-2.HEIC` and `IMG_0012-2.MOV`. The tool skips numbers already in use. Pairing uses matching names within each source folder. Identical files are kept as separate copies.

   The flat folder also contains its own `export.jsonl`. Each row maps the new `path` to the original `source_path`. Treat both reports as private. If verification of the source fails, correct the original export before retrying.

## Diagnose a backup with zero photos

Run the first command for all backups in the default folder. The second example checks one backup. Add `--unlock` for encrypted backups.

```sh
mise run photos -- diagnose
mise run photos -- diagnose "$source_dir" --unlock
```

`diagnose` counts every SQLite manifest row, or each regular file in a legacy manifest. It numbers backups in sorted folder order and omits device identifiers, folder names and personal filenames. It checks every supported category without exporting any media.

| Result | What to do |
| --- | --- |
| Locked | Run `diagnose --unlock` and enter the original password in Terminal. |
| Incomplete snapshot or active manifest journal | Use a completed, idle backup. Leave the journal in place. An unknown snapshot status means the status field was absent. |
| Empty manifest | Check that you selected a complete backup copy. |
| Camera roll shows `0/0`, cloud shows `20/20` | Add `--include-cloud` to both scan and export. |
| Camera roll shows `0/20` | The manifest lists 20 files. None passed the source file checks. Check for missing folders or truncated files. |
| Images only in other domains or paths | These can include app icons and unrelated files. Check the category counts before you expand the selection. |
| No local catalog match | Check the original Photos library and iCloud. [Photos synced with iCloud or from a computer](https://support.apple.com/en-us/108771) can be absent from a local backup. |

The first number in each pair counts nonempty source files that pass the size check. The second counts matching manifest entries. The size check uses the recorded length only for unencrypted backups. These checks cannot tell whether an image decodes.

When available, `diagnose` compares paths in the Photos.sqlite `ZASSET` or `ZGENERICASSET` table with local DCIM and CPLAssets files. A missing match can also mean the catalog uses a different layout. The tool counts unknown paths separately and skips unreadable or unsupported catalogs. It uses a private temporary copy for encrypted catalogs and catalogs with a write-ahead log. Allow enough temporary space for the catalog and log. It never replays a journal in the backup.

## Encrypted backups

The mise setup includes the optional [iphone-backup-decrypt](https://pypi.org/project/iphone-backup-decrypt/) reader. The library targets iOS 13 and newer. Earlier encrypted formats are untested. Encrypted legacy MBDB backups are unsupported.

For a single encrypted backup, use the paths you chose above.

```sh
mise run photos -- scan --unlock "$source_dir"
mise run photos -- export "$source_dir" "$destination"
```

Each command prompts locally for the **original backup password**. Do not put it on the command line. The library makes a temporary decrypted copy of the manifest in the system temp directory and attempts to remove it on exit. Use trusted, encrypted storage for temporary files and output. Exports are ordinary, unencrypted media files. The optional reader integration is tested with a mock. Test a known backup before relying on it.

## Choose what to recover

Camera Rollback reads SQLite `Manifest.db` and unencrypted `Manifest.mbdb` version 5.0. It recognizes flat and two-character shard layouts for unencrypted files. By default it selects photos, videos and AAE sidecars in `CameraRollDomain` and `MediaDomain` under `DCIM` and `PhotoData/Mutations/DCIM`, with or without a leading `Media/`. It preserves original bytes and directory structure. Filesystem dates may differ.

Use the same options for `scan` and `export`. Combine only the categories you want. The tool never downloads files from iCloud.

| Option | Additional files |
| --- | --- |
| `--include-cloud` | Local copies under `PhotoData/CPLAssets`. Quality varies. |
| `--include-thumbnails` | Individual thumbnail files. Packed `.ithmb` databases are excluded. |
| `--include-previews` | Individual previews and derivatives. |
| `--include-shared` | Shared album and photo stream files, including previews within those folders. |
| `--include-messages` | Media under `Library/SMS/Attachments` in HomeDomain or MediaDomain. This can include private conversations' attachments. |

```sh
mise run photos -- scan "$source_dir" --include-cloud --include-previews
mise run photos -- export "$source_dir" "$destination" --include-cloud --include-previews
mise run photos -- verify "$destination"
```

For an **unencrypted** backup, add `--detect-signatures` to check up to 64 header bytes when a file has an unknown or missing extension. With `diagnose` this checks all supported categories. With `scan` and `export` it checks only the categories you select. It recognizes common image and video headers, including JPEG, PNG, HEIF, QuickTime and some MP4 variants. A container signature is only a hint. The export appends the inferred extension, such as `image.bin.jpg`, and records it in `detected_extension`. The source stays unchanged. An exact output name collision stops export before the destination is created.

A Live Photo can count as two files. Files with the same name in different folders are preserved separately. The tool never deduplicates by name or backup file ID. Use the SHA-256 field to compare exact copies across exports.

## Output and failures

```text
Recovered-iPhone-2019/
  CameraRollDomain/Media/DCIM/100APPLE/IMG_0001.HEIC
  CameraRollDomain/Media/DCIM/100APPLE/IMG_0001.MOV
  export.jsonl
```

A successful scan or diagnosis returns 0 even when the selected categories are empty. A locked backup that was skipped returns 3. An error or a missing or suspect file in the checked selection returns 1 and takes priority over a skipped backup. Diagnostics check all supported categories. A skipped catalog comparison is a warning. Export requires at least one match.

The first report line contains the expected file count. If some file headers could not be read, it also records `unreadable_headers`. The tool still copies the files it could identify, but export and verification report an incomplete selection. Each following line records a file's relative path, backup file ID, kind, size and SHA-256, or the error encountered. Treat the report as private. Avoid posting real manifests, logs, photos or phone identifiers in issues.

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
