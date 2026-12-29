"""Archive and reinstall explicitly selected files in local workspaces."""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import unicodedata


VERSION = "0.1.0-alpha.2"
MARKER = "reuse-project.json"
MANIFEST = "reuse-module.json"
INDEX = "revision.json"
RECEIPT = ".reuse-installed.json"
TRANSACTION = ".reuse-transaction"
INBOX = "inbox"
PROFILES = ("synthetic", "local")
ROLES = {"module", "test", "license", "support"}
BLOCKED = {
    "auth", "certificate", "config", "configuration", "credential", "credentials",
    "env", "git", "github", "gitlab", "key", "keys", "passwd", "password",
    "passwords", "private", "secret", "secrets", "token", "tokens",
}
BLOCKED_SUFFIXES = {".crt", ".key", ".p12", ".pem", ".pfx", ".ppk"}
LOCAL_BLOCKED = {"contact", "contacts", "cookie", "cookies", "customer", "customers", "personal", "pii"}
DEVICE = re.compile(r"(?i)(CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³])")
MODULE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}")
PACKAGE_NAME = re.compile(r"(?:@[A-Za-z0-9][A-Za-z0-9._-]*/)?[A-Za-z0-9][A-Za-z0-9._-]{0,159}")
VERSION_TEXT = re.compile(r"[A-Za-z0-9^~<>=!*][A-Za-z0-9._+~^<>=!*,| -]{0,159}")
LICENSE_TEXT = re.compile(r"[A-Za-z0-9(][A-Za-z0-9._+(): -]{0,159}")
REVISION = re.compile(r"[a-f0-9]{64}")
PRIVATE_KEY = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
NON_TEXT = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
SENSITIVE_VALUE = re.compile(
    rb"""(?ix)
    \b(?:[a-z][a-z0-9_-]{0,63}[_-])?
    (?:password|passwd|secret|token|api[_-]?key|access[_-]?key|authorization|
       phone|ssn|national[_-]?id|email|address)
    ['"]?\s*[:=]\s*(?:'[^'\r\n]{1,512}'|"[^"\r\n]{1,512}")
    | \bbearer[ \t]+[a-z0-9._~-]{12,}
    | \b(?:AKIA[A-Z0-9]{16}|gh[pousr]_[a-z0-9]{20,}|github_pat_[a-z0-9_]{20,})\b
    | (?<![a-z0-9_.+-])[a-z0-9_.+-]{1,64}@[a-z0-9-]{1,63}
      (?:\.[a-z0-9-]{1,63}){0,7}\.[a-z]{2,24}\b
    """,
)
MAX_FILE = 8 * 1024 * 1024
MAX_TOTAL = 32 * 1024 * 1024
MAX_CONTROL = 1024 * 1024
MAX_FILES = 512


class ReuseError(Exception):
    """A rejected local operation."""


def reject(condition, message):
    if condition:
        raise ReuseError(message)


def error_reason(error):
    if isinstance(error, OSError):
        return error.strerror or "local filesystem operation failed"
    return str(error)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")


def stat_checked(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    reject(
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
        "link or reparse point is unsupported",
    )
    reject(not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)), "special file is unsupported")
    reject(stat.S_ISREG(info.st_mode) and info.st_nlink != 1, "hard link is unsupported")
    return info


def directory(path):
    info = stat_checked(path)
    reject(info is None or not stat.S_ISDIR(info.st_mode), "expected an existing directory")
    return path


def root_path(raw, *, new=False):
    candidate = Path(raw)
    reject(".." in candidate.parts or candidate.drive and not candidate.root, "unsafe project root")
    path = candidate.absolute()
    reject(path == Path(path.anchor) or path.anchor.startswith("\\\\"), "unsafe project root")
    if os.name == "nt":
        from ctypes import windll

        reject(windll.kernel32.GetDriveTypeW(path.anchor) not in {2, 3, 6}, "expected a local drive")
    for parent in reversed(path.parents):
        directory(parent)
    if new:
        reject(stat_checked(path) is not None, "init requires a new directory")
        return path.parent.resolve(strict=True) / path.name
    else:
        directory(path)
        return path.resolve(strict=True)


def disjoint(first, second):
    left, right = (tuple(part.casefold() for part in item.parts) for item in (first, second))
    reject(left == right[:len(left)] or right == left[:len(right)], "roots must be distinct and non-nested")
    reject(first.samefile(second), "roots must be distinct")


def file_bytes(path, limit=MAX_FILE):
    info = stat_checked(path)
    reject(info is None or not stat.S_ISREG(info.st_mode), "expected a regular file")
    reject(info.st_size > limit, "file exceeds size limit")
    with path.open("rb") as file:
        opened = os.fstat(file.fileno())
        reject(not os.path.samestat(info, opened) or opened.st_nlink != 1, "file changed before read")
        data = file.read(limit + 1)
        after = os.fstat(file.fileno())
    reject(
        len(data) > limit or (opened.st_size, opened.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
        or len(data) != after.st_size,
        "file changed during read or exceeds size limit",
    )
    return data


def unique_keys(items):
    result = {}
    for key, value in items:
        reject(key in result, "duplicate JSON key")
        result[key] = value
    return result


def read_json(path):
    try:
        return json.loads(file_bytes(path, MAX_CONTROL).decode("utf-8"), object_pairs_hook=unique_keys)
    except (ValueError, RecursionError) as error:
        raise ReuseError("expected a valid UTF-8 JSON document") from error


def write_bytes(path, data):
    with path.open("xb") as file:
        file.write(data)


def write_json(path, value):
    write_bytes(path, json_bytes(value) + b"\n")


def role_marker(role, profile):
    if profile == "local":
        return {"schema": 1, "profile": "local", "role": role}
    return {"schema": 1, "synthetic": True, "role": role}


def require_role(path, role, profile):
    marker = path / MARKER
    reject(stat_checked(marker) is None, "root requires an explicit opt-in marker")
    data = read_json(marker)
    reject(
        json_bytes(data) != json_bytes(role_marker(role, profile)),
        f"root requires {profile} opt-in for role {role}",
    )


def fields(value, keys, label):
    reject(not isinstance(value, dict) or set(value) != keys, f"invalid {label} fields")


def text_value(value, pattern, label):
    reject(not isinstance(value, str) or pattern.fullmatch(value) is None, f"invalid {label}")
    return value


def manifest_path(value, profile="synthetic"):
    reject(not isinstance(value, str) or not 0 < len(value) <= 240, "unsafe manifest path")
    parts = value.split("/")
    for part in parts:
        lower = part.casefold()
        tokens = set(re.split(r"[^a-z0-9]+", lower))
        reject(
            not part or len(part) > 100 or part.startswith((" ", "."))
            or part.endswith((" ", "."))
            or any(char in '\\:*?"<>|' or unicodedata.category(char).startswith("C") for char in part)
            or unicodedata.normalize("NFC", part) != part
            or DEVICE.fullmatch(part.split(".")[0])
            or re.search(r"~[0-9]+(?:\.|$)", part)
            or lower in {MARKER, MANIFEST, INDEX}
            or Path(part).suffix.casefold() in BLOCKED_SUFFIXES
            or BLOCKED.intersection(tokens)
            or profile == "local" and LOCAL_BLOCKED.intersection(tokens),
            "unsafe manifest path",
        )
    return parts


def manifest_data(value, profile="synthetic"):
    fields(value, {"module", "origin", "license", "dependencies", "files"}, "manifest")
    text_value(value["module"], MODULE_NAME, "module")
    reject(value["module"] in BLOCKED or DEVICE.fullmatch(value["module"]), "unsafe module name")
    text_value(value["origin"], IDENTIFIER, "origin")
    text_value(value["license"], LICENSE_TEXT, "license")

    files = value["files"]
    reject(not isinstance(files, list) or not 0 < len(files) <= MAX_FILES, "invalid file list")
    prefixes = {}
    paths = set()
    roles = set()
    for entry in files:
        fields(entry, {"path", "role"}, "file")
        parts = manifest_path(entry["path"], profile)
        role = entry["role"]
        reject(not isinstance(role, str) or role not in ROLES, "invalid file role")
        roles.add(role)
        for index in range(1, len(parts) + 1):
            path = "/".join(parts[:index])
            identity = path.casefold()
            reject(identity in prefixes and prefixes[identity] != path, "manifest path collision")
            prefixes[identity] = path
        reject(entry["path"] in paths, "manifest path collision")
        paths.add(entry["path"])
    reject(
        any(path.rpartition("/")[0] in paths for path in prefixes.values()),
        "manifest path collision",
    )
    reject(not {"module", "test", "license"} <= roles, "manifest requires module, test and license files")

    dependencies = value["dependencies"]
    reject(not isinstance(dependencies, list) or len(dependencies) > MAX_FILES, "invalid dependencies")
    names = set()
    for dependency in dependencies:
        fields(dependency, {"name", "version", "source", "license"}, "dependency")
        text_value(dependency["name"], PACKAGE_NAME, "dependency name")
        text_value(dependency["version"], VERSION_TEXT, "dependency version")
        text_value(dependency["source"], IDENTIFIER, "dependency source")
        text_value(dependency["license"], LICENSE_TEXT, "dependency license")
        identity = dependency["name"].casefold()
        reject(identity in names, "duplicate dependency name")
        names.add(identity)
    return {
        **value,
        "files": sorted(files, key=lambda entry: entry["path"]),
        "dependencies": sorted(dependencies, key=lambda entry: entry["name"]),
    }


def selected_file(root, relative):
    parts = relative.split("/")
    for part in parts[:-1]:
        root = directory(root / part)
    return root / parts[-1]


@dataclass(frozen=True)
class Snapshot:
    manifest: dict
    inventory: dict
    payloads: dict
    profile: str

    @property
    def index(self):
        index = {"schema": 1, "manifest": self.manifest, "inventory": self.inventory}
        if self.profile == "local":
            index["profile"] = self.profile
        return index

    @property
    def revision(self):
        return sha256(json_bytes(self.index))

    def report(self, *, created):
        return {"revision": self.revision, "created": created,
                "manifest": self.manifest, "inventory": self.inventory}


def read_snapshot(root, manifest, profile):
    payloads = {}
    inventory = {}
    size = 0
    for entry in manifest["files"]:
        relative = entry["path"]
        data = file_bytes(selected_file(root, relative))
        size += len(data)
        reject(size > MAX_TOTAL, "module exceeds size limit")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ReuseError("only UTF-8 text can be reused") from error
        reject(b"\0" in data or PRIVATE_KEY.search(data), "protected or binary file is unsupported")
        if profile == "local":
            reject(NON_TEXT.search(data), "protected or binary file is unsupported")
            reject(SENSITIVE_VALUE.search(data), "file contains recognizable sensitive content")
        payloads[relative] = data
        inventory[relative] = {"role": entry["role"], "bytes": len(data), "sha256": sha256(data)}
    record = Snapshot(manifest, inventory, payloads, profile)
    reject(len(json_bytes(record.index)) + 1 > MAX_CONTROL, "archive index exceeds size limit")
    return record


def tree_files(root, *, extra=()):
    files = set()
    folders = set()
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            relative = path.relative_to(root).as_posix()
            if relative not in extra:
                manifest_path(relative)
            info = stat_checked(path)
            reject(info is None, "directory contents changed during scan")
            if stat.S_ISDIR(info.st_mode):
                folders.add(relative)
                pending.append(path)
            else:
                files.add(relative)
            reject(len(files) + len(folders) > MAX_FILES * 121, "managed tree exceeds entry limit")
    return files, folders


def verify_tree(root, expected, *, extra=()):
    expected = set(expected)
    folders = set()
    for file in expected:
        folders.update(parent.as_posix() for parent in Path(file).parents if parent != Path("."))
    reject(tree_files(root, extra=extra) != (expected | set(extra), folders),
           "file set differs from manifest")


def named_child(parent, name):
    for child in parent.iterdir():
        if child.name.casefold() == name.casefold():
            reject(child.name != name, "portable name collision")
    return parent / name


def archive_module(archive, module):
    text_value(module, MODULE_NAME, "module")
    reject(module in BLOCKED or DEVICE.fullmatch(module), "unsafe module name")
    return named_child(archive, module)


def archive_index(folder, module, revision, profile):
    try:
        reject({path.name for path in folder.iterdir()} != {INDEX, "files"}, "unexpected archive entries")
        index = read_json(folder / INDEX)
        keys = {"schema", "manifest", "inventory"}
        if profile == "local":
            keys.add("profile")
        fields(index, keys, "archive index")
        reject(type(index["schema"]) is not int or index["schema"] != 1
               or index.get("profile", "synthetic") != profile, "archive format or profile differs")
        reject(sha256(json_bytes(index)) != revision, "archive index hash differs")
        manifest = manifest_data(index["manifest"], profile)
        reject(manifest["module"] != module, "archive module differs")
        roles = {entry["path"]: entry["role"] for entry in manifest["files"]}
        inventory = index["inventory"]
        fields(inventory, roles.keys(), "archive inventory")
        for path, role in roles.items():
            entry = inventory[path]
            fields(entry, {"role", "bytes", "sha256"}, "archive file")
            reject(entry["role"] != role or type(entry["bytes"]) is not int
                   or not 0 <= entry["bytes"] <= MAX_FILE, "invalid archive file")
            text_value(entry["sha256"], REVISION, "archive file hash")
        reject(sum(entry["bytes"] for entry in inventory.values()) > MAX_TOTAL, "module exceeds size limit")
        payload = directory(folder / "files")
    except (ReuseError, OSError) as error:
        raise ReuseError(f"archive contents failed verification: {error_reason(error)}") from error
    return manifest, payload


def archived(archive, module, revision, profile):
    text_value(revision, REVISION, "revision")
    folder = directory(named_child(directory(archive_module(archive, module)), revision))
    manifest, payload = archive_index(folder, module, revision, profile)
    try:
        verify_tree(payload, (entry["path"] for entry in manifest["files"]))
        snapshot = read_snapshot(payload, manifest, profile)
        reject(snapshot.revision != revision, "archive payload hashes differ")
    except (ReuseError, OSError) as error:
        raise ReuseError(f"archive contents failed verification: {error_reason(error)}") from error
    return snapshot


def catalog_entries(parent, pattern):
    entries = {}
    for path in parent.iterdir():
        name = path.name.casefold()
        if pattern.fullmatch(name) is None:
            continue
        reject(name in entries, "portable name collision")
        entries[name] = path
    return [path for name, path in sorted(entries.items()) if name == path.name]


def catalog(args):
    archive = root_path(args.archive)
    require_role(archive, "archive", args.profile)
    if args.module is None:
        modules = catalog_entries(archive, MODULE_NAME)
    else:
        modules = [directory(archive_module(archive, args.module))]
    entries = []
    for folder in modules:
        name = folder.name
        if name in BLOCKED or DEVICE.fullmatch(name):
            continue
        info = stat_checked(folder)
        if info is None or not stat.S_ISDIR(info.st_mode):
            continue
        revisions = []
        for version in catalog_entries(folder, REVISION):
            archive_index(directory(version), name, version.name, args.profile)
            revisions.append(version.name)
        if revisions:
            entries.append({"module": name, "revisions": revisions})
    return {"modules": entries}


@contextmanager
def transaction(root):
    work = root / TRANSACTION
    try:
        work.mkdir()
    except FileExistsError as error:
        raise ReuseError("operation in progress or interrupted transaction requires recovery") from error
    try:
        yield work
    finally:
        # Retain the previous live directory whenever restoration has not completed.
        if stat_checked(work / "previous") is None:
            shutil.rmtree(work)


def write_payload(root, snapshot):
    root.mkdir()
    for relative, contents in snapshot.payloads.items():
        path = root / relative
        path.parent.mkdir(exist_ok=True, parents=True)
        write_bytes(path, contents)


def init(args):
    path = root_path(args.root, new=True)
    path.mkdir()
    if args.profile == "local" and args.role == "source":
        (path / INBOX).mkdir()
    write_json(path / MARKER, role_marker(args.role, args.profile))
    return {"role": args.role}


def snapshot(args):
    source = root_path(args.source)
    archive = root_path(args.archive)
    disjoint(source, archive)
    require_role(source, "source", args.profile)
    require_role(archive, "archive", args.profile)
    if args.profile == "local":
        reject(args.module is None, "local snapshot requires --module")
        reject(not args.preview and args.expected_revision is None,
               "local snapshot requires --expected-revision from a preview before writing")
    if args.expected_revision is not None:
        text_value(args.expected_revision, REVISION, "expected revision")
    manifest = manifest_data(read_json(source / MANIFEST), args.profile)
    if args.module is not None:
        text_value(args.module, MODULE_NAME, "requested module")
        reject(args.module != manifest["module"], "requested module does not match manifest")
    payload_root = directory(source / INBOX) if args.profile == "local" else source
    record = read_snapshot(payload_root, manifest, args.profile)
    reject(args.expected_revision is not None and args.expected_revision != record.revision,
           "source revision changed after preview")
    if args.preview:
        return record.report(created=False)

    with transaction(archive) as work:
        module = archive_module(archive, record.manifest["module"])
        module.mkdir(exist_ok=True)
        directory(module)
        destination = named_child(module, record.revision)
        if stat_checked(destination) is not None:
            archived(archive, record.manifest["module"], record.revision, args.profile)
            return record.report(created=False)
        staged = work / "next"
        staged.mkdir()
        write_payload(staged / "files", record)
        write_json(staged / INDEX, record.index)
        staged.rename(destination)
    return record.report(created=True)


def differences(before, after):
    old = before.inventory if before else {}
    new = after.inventory
    metadata = {}
    for key in ("origin", "license", "dependencies"):
        previous = before.manifest[key] if before else None
        if previous != after.manifest[key]:
            metadata[key] = {"before": previous, "after": after.manifest[key]}
    added = sorted(new.keys() - old.keys())
    removed = sorted(old.keys() - new.keys())
    changed = sorted(path for path in old.keys() & new.keys() if old[path] != new[path])
    return {
        "added": added, "removed": removed, "changed": changed,
        "files": {path: {"before": old.get(path), "after": new.get(path)}
                  for path in sorted(added + removed + changed)},
        "metadata": metadata,
    }


def diff(args):
    archive = root_path(args.archive)
    require_role(archive, "archive", args.profile)
    before = archived(archive, args.module, args.before, args.profile)
    after = archived(archive, args.module, args.after, args.profile)
    return {"before": args.before, "after": args.after, "changes": differences(before, after)}


def receipt_revision(path, module):
    data = read_json(path / RECEIPT)
    fields(data, {"module", "revision"}, "installation receipt")
    reject(data["module"] != module, "installation receipt module differs")
    return text_value(data["revision"], REVISION, "installed revision")


def verify_installed(path, previous):
    try:
        reject(receipt_revision(path, previous.manifest["module"]) != previous.revision,
               "installation receipt revision differs")
        verify_tree(path, previous.inventory, extra=(RECEIPT,))
        for relative, info in previous.inventory.items():
            reject(sha256(file_bytes(selected_file(path, relative))) != info["sha256"],
                   "installed file differs from archive")
    except (ReuseError, OSError) as error:
        raise ReuseError(f"local changes prevent installation: {error_reason(error)}") from error


def target_plan(archive, target, module, next_snapshot):
    parent = named_child(target, "modules")
    if stat_checked(parent) is None:
        live = parent / module
    else:
        live = named_child(directory(parent), module)
    previous = None
    if stat_checked(live) is not None:
        directory(live)
        reject(stat_checked(live / RECEIPT) is None, "unmanaged target directory already exists")
        revision = receipt_revision(live, module)
        previous = archived(archive, module, revision, next_snapshot.profile)
        verify_installed(live, previous)
    action = "install" if previous is None else "update"
    if previous and previous.revision == next_snapshot.revision:
        action = "unchanged"
    report = {
        "action": action, "applied": False, "revision": next_snapshot.revision,
        "current_revision": previous.revision if previous else None,
        "changes": differences(previous, next_snapshot),
    }
    return live, previous, report


def install(args):
    archive = root_path(args.archive)
    target = root_path(args.target)
    disjoint(archive, target)
    require_role(archive, "archive", args.profile)
    require_role(target, "target", args.profile)
    reject(args.profile == "local" and args.apply and args.expected_current is None,
           "local install requires --expected-current from a preview")
    if args.expected_current is not None and args.expected_current != "empty":
        text_value(args.expected_current, REVISION, "expected current revision")
    next_snapshot = archived(archive, args.module, args.revision, args.profile)
    if not args.apply:
        reject(stat_checked(target / TRANSACTION) is not None,
               "operation in progress or interrupted transaction requires recovery")
        _, _, report = target_plan(archive, target, args.module, next_snapshot)
        return report
    with transaction(target) as work:
        live, previous, report = target_plan(archive, target, args.module, next_snapshot)
        if args.expected_current is not None:
            reviewed = None if args.expected_current == "empty" else args.expected_current
            reject(report["current_revision"] != reviewed, "target revision changed after preview")
        if report["action"] == "unchanged":
            return report
        staged, backup = work / "next", work / "previous"
        write_payload(staged, next_snapshot)
        write_json(staged / RECEIPT, {"module": args.module, "revision": args.revision})
        live.parent.mkdir(exist_ok=True)
        directory(live.parent)
        try:
            if previous:
                live.rename(backup)
                verify_installed(backup, previous)
            reject(stat_checked(live) is not None, "target changed during installation")
            staged.rename(live)
        except BaseException:
            if stat_checked(backup) is not None and stat_checked(live) is None:
                backup.rename(live)
            raise
        if previous:
            shutil.rmtree(backup)
        report["applied"] = True
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(prog="module-harbor", description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    commands = parser.add_subparsers(dest="command", required=True)
    initialize = commands.add_parser("init", help="create a new root in the selected profile")
    initialize.add_argument("role", choices=("source", "archive", "target"))
    initialize.add_argument("root")
    capture = commands.add_parser("snapshot", help="preview or archive a source manifest")
    capture.add_argument("source")
    capture.add_argument("archive")
    capture.add_argument("--module", help="match the exact module name in the manifest")
    capture.add_argument("--preview", action="store_true", help="compute revision without writing")
    capture.add_argument("--expected-revision", metavar="SHA256", help="reject if the reviewed source changed")
    listing = commands.add_parser("list", help="list archived modules and indexed revisions")
    listing.add_argument("archive")
    listing.add_argument("module", nargs="?", help="only list this exact module name")
    compare = commands.add_parser("diff", help="compare two verified archive revisions")
    for name in ("archive", "module", "before", "after"):
        compare.add_argument(name)
    deploy = commands.add_parser("install", help="plan or apply an archived revision")
    for name in ("archive", "module", "revision", "target"):
        deploy.add_argument(name)
    deploy.add_argument("--apply", action="store_true", help="apply the plan if the target is clean")
    deploy.add_argument("--expected-current", metavar="SHA256|empty",
                        help="require the target revision seen in the preview")
    for command in (initialize, capture, listing, compare, deploy):
        command.add_argument("--profile", choices=PROFILES, default="synthetic")
    handler = {"init": init, "snapshot": snapshot, "list": catalog, "diff": diff, "install": install}
    args = parser.parse_args(argv)
    try:
        report = handler[args.command](args)
    except (ReuseError, OSError) as error:
        print(f"module-harbor: {error_reason(error)}", file=sys.stderr)
        return 2
    print(json_bytes(report).decode("ascii"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
