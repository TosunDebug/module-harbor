# Module Harbor

[Connect an MCP client](MCP.md)

[Türkçe rehber](README.tr.md)

Bundle explicitly selected source files, their tests and license text in a verified local snapshot. Record where the module came from and which dependencies it declares. Preview changes before installing a revision into a separate workspace, preserve local edits, and go back to a verified earlier revision when the target is clean.

Module Harbor uses Python 3.12 and its standard library. This source is the `0.1.0-alpha.2` candidate. The default `synthetic` profile is for examples. Choose `--profile local` when you have permission to reuse specific files and want to prepare them yourself in an isolated inbox. Both profiles use local file operations and treat selected code and tests as data.

## Try the synthetic example

Run the following in PowerShell from this directory. The example creates a fresh local archive and consumer.

```powershell
$demo = Join-Path (Get-Location) ("reuse-demo-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $demo | Out-Null
$archive = Join-Path $demo "archive"
$target = Join-Path $demo "consumer"

py -3.12 -B reuse_tool.py init archive $archive
py -3.12 -B reuse_tool.py init target $target
$review = py -3.12 -B reuse_tool.py snapshot examples/source $archive --preview | ConvertFrom-Json
$review.inventory | ConvertTo-Json -Depth 5
$saved = py -3.12 -B reuse_tool.py snapshot examples/source $archive --expected-revision $review.revision | ConvertFrom-Json

py -3.12 -B reuse_tool.py install $archive labels $saved.revision $target
py -3.12 -B reuse_tool.py install $archive labels $saved.revision $target --apply
Get-ChildItem -LiteralPath (Join-Path $target "modules/labels") -Recurse
```

The preview of the first installation reports `action: install` and `applied: false`. Explicit application writes `modules/labels`. You can separately run the copied example test from that directory with `py -3.12 -B -m unittest discover -s tests`.

## Use your own selected files locally

Initialize fresh intake, archive and consumer directories in a separate working area. Put each approved file in the source's `inbox/` and create `reuse-module.json` in the source root. Manifest paths are relative to the inbox. Use neutral source and dependency identifiers in metadata. Leave private code, personal records, credentials and configuration outside the inbox. The local CLI requires the exact requested module name and the SHA-256 revision from the preview to write a snapshot.

This example uses the bundled synthetic files to exercise the local profile. Run it from this directory in PowerShell.

```powershell
$work = Join-Path (Get-Location) ("harbor-local-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $work | Out-Null
$source = Join-Path $work "intake"
$archive = Join-Path $work "archive"
$target = Join-Path $work "consumer"
py -3.12 -B reuse_tool.py init source $source --profile local
py -3.12 -B reuse_tool.py init archive $archive --profile local
py -3.12 -B reuse_tool.py init target $target --profile local

$inbox = Join-Path $source "inbox"
New-Item -ItemType Directory -Path (Join-Path $inbox "src"), (Join-Path $inbox "tests") | Out-Null
Copy-Item -LiteralPath "examples/source/reuse-module.json" -Destination $source
Copy-Item -LiteralPath "examples/source/src/labels.py" -Destination (Join-Path $inbox "src/labels.py")
Copy-Item -LiteralPath "examples/source/tests/test_labels.py" -Destination (Join-Path $inbox "tests/test_labels.py")
Copy-Item -LiteralPath "examples/source/LICENSE.txt" -Destination $inbox

$first = py -3.12 -B reuse_tool.py snapshot $source $archive --profile local --module labels --preview | ConvertFrom-Json
py -3.12 -B reuse_tool.py snapshot $source $archive --profile local --module labels --expected-revision $first.revision
py -3.12 -B reuse_tool.py install $archive labels $first.revision $target --profile local
py -3.12 -B reuse_tool.py install $archive labels $first.revision $target --profile local --apply --expected-current empty

Add-Content -LiteralPath (Join-Path $inbox "src/labels.py") -Value "# A reviewed example change." -Encoding utf8
$second = py -3.12 -B reuse_tool.py snapshot $source $archive --profile local --module labels --preview | ConvertFrom-Json
py -3.12 -B reuse_tool.py snapshot $source $archive --profile local --module labels --expected-revision $second.revision
py -3.12 -B reuse_tool.py diff $archive labels $first.revision $second.revision --profile local
$update = py -3.12 -B reuse_tool.py install $archive labels $second.revision $target --profile local | ConvertFrom-Json
py -3.12 -B reuse_tool.py install $archive labels $second.revision $target --profile local --apply --expected-current $update.current_revision

$rollback = py -3.12 -B reuse_tool.py install $archive labels $first.revision $target --profile local | ConvertFrom-Json
py -3.12 -B reuse_tool.py install $archive labels $first.revision $target --profile local --apply --expected-current $rollback.current_revision
```

Review the preview before running each write command. Target paths remain inside `consumer/modules/labels`. A first install preview has `current_revision: null`, represented by `empty` when applying. An update or rollback uses the current revision reported in its preview.

## Find a saved module or revision

Use the archive from the local example to find the full revision IDs for later `diff` or `install` commands. The first command lists every archived module, and the second selects `labels`.

```powershell
py -3.12 -B reuse_tool.py list $archive --profile local
py -3.12 -B reuse_tool.py list $archive labels --profile local
```

The catalog returns `modules` with `module` names and arrays of `revisions`. Names and revision IDs are sorted lexicographically. SHA-256 IDs convey content identity, so their order is unrelated to when you saved them. The command reads the archive index and verifies its hash and layout. A later `diff` or `install` verifies the payload files. Use the archive's existing profile.

## Commands

| Command | Behavior |
| --- | --- |
| `init {source,target,archive} ROOT [--profile local]` | Creates a fresh directory with its role marker. Its parent must exist. A local source receives an empty `inbox/`. |
| `snapshot SOURCE ARCHIVE --preview` | Reports the manifest, projected revision and SHA-256 inventory. Creates no directories or files. |
| `snapshot SOURCE ARCHIVE [--expected-revision REVISION]` | Saves a version once. With an expected revision, changes since preview cause a refusal before any archive write. |
| `list ARCHIVE [MODULE]` | Lists indexed module revisions locally. The optional exact module name narrows the result. |
| `diff ARCHIVE MODULE FROM TO` | Reports added, removed and changed paths with before/after hashes and metadata. It verifies both revisions. |
| `install ARCHIVE MODULE REVISION TARGET [--apply]` | Reports a dry run by default. With `--apply`, installs or selects an existing archived revision only on a clean target. |

The commands also accept `--profile local`. Each participating root must have the same profile. Local snapshot preview and commit require `--module MODULE`. Local snapshot commit additionally requires `--expected-revision SHA256`. Local installation with `--apply` requires `--expected-current SHA256|empty`.

Success writes one JSON object to stdout. Rejections return exit code 2 and report a reason to stderr. A revision is a SHA-256 digest of the canonical manifest and file inventory. Reordering manifest files or dependencies preserves the revision. Snapshotting identical contents keeps the existing archive revision. Reinstalling the current revision leaves the installed files untouched.

## Manifest and target ownership

Every root has a `reuse-project.json` marker containing `schema: 1` and its `role`. Synthetic roots record `synthetic: true`. Local roots record `profile: "local"`. Each source has a `reuse-module.json`. The bundled manifest shows the complete schema. Supply the module identifier, origin identifier, declared license, dependency entries and explicit portable relative file paths. Each dependency records `name`, `version`, `source` and `license`. Every manifest needs at least one file for each of the `module`, `test` and `license` roles. Use `support` for related files.

An installation owns one directory, `TARGET/modules/MODULE`. Its receipt points to the currently installed archive revision. Keep that archive available. Before written updates and rollbacks, the tool checks the receipt, every installed file hash and the full file and directory set. A missing, edited or extra file blocks the whole operation. It also refuses an existing module directory without its receipt. For a clean rollback, pass the desired older revision to `install` and then apply the preview.

## Local safety and boundaries

- Use separate, explicitly initialized roots. The local intake reads the manifest and its exact selected files in the inbox. The developer supplies and reviews the intended source files, tests and license text and is responsible for permission and completeness. Treat role markers as workspace declarations.
- Roots cannot coincide or contain each other. The tool rejects symbolic links, Windows reparse points such as junctions, hard links, traversal, absolute manifest paths, portable name collisions, dotfiles and common sensitive configuration or credential paths. It also refuses private key headers in selected text. Review the manifest and selected contents for sensitive material before use.
- The CLI accepts UTF-8 text, up to 512 selected files, 8 MiB per file and 32 MiB of selected payload per module. The manifest and serialized archive index are each limited to 1 MiB. The local profile additionally rejects common personal-data paths, non-text control bytes, recognizable credentials and common personal identifiers such as email addresses and literal phone fields. These checks are limited. Review selected text and identifiers yourself, and store archives in a directory with access controls appropriate for their contents. The tool preserves bytes and relative paths and uses default permissions for new files.
- Stop other programs from editing the synthetic trees during a command. Write operations use a root-local transaction directory. Target replacement stages a complete directory and may briefly make the module path unavailable between two renames. Operating-system faults, abrupt termination and power loss can leave an interrupted transaction that needs manual recovery.
- For interrupted work, first confirm every reuse-tool process using that root has stopped. Preserve the `.reuse-transaction` directory. If the target module directory is missing and `.reuse-transaction/previous` exists, restore that intact previous directory to the expected module path. If the live module already exists, keep it and preserve the interrupted copy separately. Move the remaining transaction directory to a separate synthetic recovery location before running a fresh preview. For interrupted snapshots, retain the interrupted directory separately and rerun the preview against the existing archive.
- SHA-256 checks for consistency against the selected revision. This prototype assumes operator-controlled local directories. It cannot prove source trust, license validity, protection against hostile concurrent local changes, or resilience to physical storage failure. Binary archives, dependency installation, automatic project integration and automatic merge are outside the prototype.

Run the local core tests with `py -3.12 -B -m unittest -v test_reuse_tool`.

## Paid companion

[Module Review](https://tools.webboss.com.tr/tools/module-review) is a separate paid product. Compare two lock files. See new packages, install scripts, license changes, downgrades and changed sources, and post the review to your pull request. Sales are not open yet. This repository stays free under the MIT license.
