import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch


CLI = Path(__file__).with_name("reuse_tool.py")
MODULE = "sample"
CODE = "src/sample.py"
TEST = "tests/test_sample.py"
LICENSE = "LICENSE.txt"


class ReuseToolTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="reuse-tool-test-", dir=CLI.parent)
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.source = self.base / "source"
        self.archive = self.base / "archive"
        self.target = self.base / "target"
        for role, root in (("source", self.source), ("archive", self.archive), ("target", self.target)):
            self.run_cli("init", role, root)
        self.manifest = {
            "module": MODULE,
            "origin": "synthetic-demo",
            "license": "LicenseRef-Synthetic",
            "dependencies": [{"name": "demo-parser", "version": "1.0.0", "source": "synthetic", "license": "MIT"}],
            "files": [
                {"path": CODE, "role": "module"},
                {"path": TEST, "role": "test"},
                {"path": LICENSE, "role": "license"},
            ],
        }
        self.write_manifest()
        self.original = b'raise RuntimeError("Only copy this fixture.")\n'
        self.write_fixture(CODE, self.original)
        self.write_fixture(TEST, b"# Synthetic test fixture.\n")
        self.write_fixture(LICENSE, b"Synthetic demonstration license metadata.\n")

    def run_cli(self, *args, error=None):
        result = subprocess.run(
            [sys.executable, "-B", str(CLI), *(str(arg) for arg in args)],
            cwd=self.base,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        if error:
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn(error, result.stderr)
            self.assertFalse(result.stdout)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def write_manifest(self):
        (self.source / "reuse-module.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def write_fixture(self, path, payload):
        file = self.source / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(payload)

    def snapshot(self):
        return self.run_cli("snapshot", self.source, self.archive)

    def install(self, version, *args, error=None):
        return self.run_cli("install", self.archive, MODULE, version, self.target, *args, error=error)

    @property
    def installed(self):
        return self.target / "modules" / MODULE

    def test_catalog_lists_modules_and_sorted_revisions_without_a_source_or_target(self):
        self.assertEqual({"modules": []}, self.run_cli("list", self.archive))
        first = self.snapshot()["revision"]
        self.write_fixture(CODE, b"VALUE = 2\n")
        second = self.snapshot()["revision"]
        self.manifest["module"] = "another"
        self.write_manifest()
        another = self.snapshot()["revision"]
        expected = [{"module": "another", "revisions": [another]},
                    {"module": MODULE, "revisions": sorted([first, second])}]
        self.assertEqual({"modules": expected}, self.run_cli("list", self.archive))
        self.assertEqual({"modules": expected[1:]}, self.run_cli("list", self.archive, MODULE))
        self.assertFalse((self.target / "modules").exists())
        self.assertFalse((self.archive / ".reuse-transaction").exists())
        self.run_cli("list", self.source, error="opt-in")
        self.run_cli("list", self.archive, "../escape", error="invalid module")

    def test_catalog_checks_index_and_leaves_payload_verification_to_install(self):
        revision = self.snapshot()["revision"]
        folder = self.archive / MODULE / revision
        (folder / "files" / CODE).write_bytes(b"Corrupted synthetic payload.\n")
        summary = self.run_cli("list", self.archive, MODULE)
        self.assertEqual([revision], summary["modules"][0]["revisions"])
        self.install(revision, "--apply", error="archive payload hashes differ")
        (folder / "revision.json").write_bytes(b"{}\n")
        self.run_cli("list", self.archive, error="archive contents failed verification")

    def test_catalog_refuses_hardlinked_archive_index(self):
        revision = self.snapshot()["revision"]
        index = self.archive / MODULE / revision / "revision.json"
        other = self.base / "outside-index.json"
        index.rename(other)
        os.link(other, index)
        original = other.read_bytes()
        self.run_cli("list", self.archive, error="hard link")
        self.assertEqual(original, other.read_bytes())

    def test_manifest_snapshot_idempotency_and_install(self):
        self.write_fixture("unselected.txt", b"Do not copy this synthetic file.\n")
        first = self.snapshot()
        self.assertTrue(first["created"])
        revision = first["revision"]
        self.assertRegex(revision, r"^[0-9a-f]{64}$")
        self.assertEqual(first["inventory"][CODE]["sha256"], hashlib.sha256(self.original).hexdigest())
        self.assertEqual(first["inventory"][TEST]["role"], "test")
        self.assertEqual(first["manifest"]["dependencies"][0]["name"], "demo-parser")
        self.assertEqual(first["manifest"]["origin"], "synthetic-demo")
        self.assertEqual(set(first["inventory"]), {CODE, TEST, LICENSE})

        self.manifest["files"].reverse()
        self.write_manifest()
        second = self.snapshot()
        self.assertEqual(second["revision"], revision)
        self.assertFalse(second["created"])
        self.assertEqual(list((self.archive / MODULE).iterdir()), [self.archive / MODULE / revision])

        preview = self.install(revision)
        self.assertEqual(preview["action"], "install")
        self.assertEqual(set(preview["changes"]["added"]), {CODE, TEST, LICENSE})
        self.assertFalse((self.target / "modules").exists())
        result = self.install(revision, "--apply")
        self.assertTrue(result["applied"])
        self.assertEqual((self.installed / CODE).read_bytes(), self.original)
        self.assertEqual((self.installed / TEST).read_bytes(), b"# Synthetic test fixture.\n")
        self.assertEqual((self.installed / LICENSE).read_bytes(), b"Synthetic demonstration license metadata.\n")
        self.assertFalse((self.installed / "unselected.txt").exists())
        mtime = (self.installed / CODE).stat().st_mtime_ns
        self.assertEqual(self.install(revision, "--apply")["action"], "unchanged")
        self.assertEqual((self.installed / CODE).stat().st_mtime_ns, mtime)

    def test_update_diff_and_return_to_earlier_revision(self):
        first = self.snapshot()["revision"]
        self.install(first, "--apply")
        unrelated = self.target / "unrelated.txt"
        unrelated.write_bytes(b"Unrelated fixture.\n")
        self.write_fixture(CODE, b'VALUE = "v2"\n')
        self.write_fixture("docs/notes.txt", b"More context.\n")
        self.manifest["files"][1]["path"] = "tests/renamed.py"
        self.write_fixture("tests/renamed.py", b"# Renamed fixture.\n")
        self.manifest["files"].append({"path": "docs/notes.txt", "role": "support"})
        self.manifest["dependencies"][0]["version"] = "2.0.0"
        self.write_manifest()
        second = self.snapshot()["revision"]
        self.assertNotEqual(first, second)
        diff = self.run_cli("diff", self.archive, MODULE, first, second)
        self.assertEqual(diff["changes"]["changed"], [CODE])
        self.assertEqual(diff["changes"]["removed"], [TEST])
        self.assertEqual(diff["changes"]["added"], ["docs/notes.txt", "tests/renamed.py"])
        self.assertEqual(diff["changes"]["files"][CODE]["before"]["sha256"],
                         hashlib.sha256(self.original).hexdigest())
        self.assertEqual(diff["changes"]["files"][TEST]["after"], None)
        self.assertEqual(diff["changes"]["metadata"]["dependencies"]["after"][0]["version"], "2.0.0")
        self.assertEqual(self.install(second)["action"], "update")
        self.assertEqual((self.installed / CODE).read_bytes(), self.original)
        self.install(second, "--apply")
        self.assertEqual((self.installed / CODE).read_bytes(), b'VALUE = "v2"\n')
        self.assertFalse((self.installed / TEST).exists())
        self.install(first, "--apply")
        self.assertEqual((self.installed / CODE).read_bytes(), self.original)
        self.assertTrue((self.installed / TEST).is_file())
        self.assertFalse((self.installed / "docs").exists())
        self.assertEqual(unrelated.read_bytes(), b"Unrelated fixture.\n")

    def test_snapshot_preview_does_not_write_and_approval_is_revision_bound(self):
        planned = self.run_cli("snapshot", self.source, self.archive, "--preview")
        self.assertFalse(planned["created"])
        self.assertFalse((self.archive / MODULE).exists())
        self.write_fixture(CODE, b"VALUE = 7\n")
        self.run_cli("snapshot", self.source, self.archive, "--expected-revision", planned["revision"],
                     error="source revision changed")
        self.assertFalse((self.archive / MODULE).exists())
        fresh = self.run_cli("snapshot", self.source, self.archive, "--preview")
        committed = self.run_cli("snapshot", self.source, self.archive, "--expected-revision", fresh["revision"])
        self.assertTrue(committed["created"])
        self.assertEqual(committed["revision"], fresh["revision"])

    def test_rollback_or_update_never_overwrites_local_edits(self):
        first = self.snapshot()["revision"]
        self.write_fixture(CODE, b"VALUE = 2\n")
        second = self.snapshot()["revision"]
        self.install(second, "--apply")
        local_file = self.installed / CODE
        local_file.write_bytes(b"VALUE = 123\n")
        for revision in (first, second):
            self.install(revision, "--apply", error="local changes")
            self.assertEqual(local_file.read_bytes(), b"VALUE = 123\n")
        local_file.write_bytes(b"VALUE = 2\n")
        (self.installed / "extra.txt").write_bytes(b"Local fixture.\n")
        self.install(first, "--apply", error="local changes")
        self.assertEqual((self.installed / "extra.txt").read_bytes(), b"Local fixture.\n")
        (self.installed / "extra.txt").unlink()
        (self.installed / TEST).unlink()
        self.install(first, "--apply", error="local changes")
        self.assertFalse((self.installed / TEST).exists())

    def test_snapshot_and_install_refuse_tampered_archive(self):
        revision = self.snapshot()["revision"]
        (self.archive / MODULE / revision / "files" / CODE).write_bytes(b"Changed after archiving.\n")
        self.install(revision, "--apply", error="archive payload hashes differ")
        self.run_cli("snapshot", self.source, self.archive, error="archive payload hashes differ")
        self.assertFalse((self.target / "modules").exists())

    def test_manifest_requires_module_test_and_license_roles(self):
        self.manifest["files"].pop()
        self.write_manifest()
        self.run_cli("snapshot", self.source, self.archive, error="requires module, test and license")
        self.assertFalse((self.archive / MODULE).exists())

    def test_unmarked_wrong_role_and_overlapping_roots(self):
        unmarked = self.base / "unmarked"
        unmarked.mkdir()
        self.run_cli("snapshot", unmarked, self.archive, error="opt-in")
        self.run_cli("snapshot", self.target, self.archive, error="opt-in")
        self.run_cli("snapshot", self.source, self.source, error="distinct")
        nested = self.source / "nested"
        self.run_cli("init", "archive", nested)
        self.run_cli("snapshot", self.source, nested, error="distinct")
        self.assertFalse((self.archive / MODULE).exists())

    def test_refuses_protected_and_nonportable_paths(self):
        bad_paths = [
            "../outside.py", "/absolute.py", "Z:/absolute.py", "src\\other.py",
            "src//other.py", "src/./other.py", "src/other.py:secret", "src/CON.txt",
            ".git/HEAD", "config/app.json", "src/config.json", "src/.env.local",
            "src/api-key.txt", "src/private/entry.py", "src/tokEn.txt",
        ]
        for path in bad_paths:
            with self.subTest(path=path):
                self.manifest["files"][0]["path"] = path
                self.write_manifest()
                self.run_cli("snapshot", self.source, self.archive, error="unsafe manifest path")
        self.assertFalse((self.archive / MODULE).exists())

    def test_refuses_file_and_directory_case_collisions(self):
        for path in ("SRC/SAMPLE.PY", "SRC/other.py", CODE, CODE + "/nested.txt"):
            with self.subTest(path=path):
                self.manifest["files"].append({"path": path, "role": "support"})
                self.write_manifest()
                self.run_cli("snapshot", self.source, self.archive, error="path collision")
                self.manifest["files"].pop()
        self.assertFalse((self.archive / MODULE).exists())

    def test_refuses_target_collision_with_unmanaged_directory(self):
        revision = self.snapshot()["revision"]
        self.installed.mkdir(parents=True)
        unmanaged = self.installed / "user.txt"
        unmanaged.write_bytes(b"Unmanaged fixture.\n")
        self.install(revision, "--apply", error="unmanaged")
        self.assertEqual(unmanaged.read_bytes(), b"Unmanaged fixture.\n")

    def test_interrupted_operation_blocks_preview_and_apply_without_removing_backup(self):
        revision = self.snapshot()["revision"]
        previous = self.target / ".reuse-transaction" / "previous"
        previous.mkdir(parents=True)
        (previous / "keep.txt").write_bytes(b"Synthetic prior file.\n")
        for flags in ((), ("--apply",)):
            self.install(revision, *flags, error="requires recovery")
        self.assertEqual((previous / "keep.txt").read_bytes(), b"Synthetic prior file.\n")
        self.assertFalse((self.target / "modules").exists())

    def test_failed_publish_restores_previous_live_directory(self):
        import reuse_tool

        first = self.snapshot()["revision"]
        self.install(first, "--apply")
        self.write_fixture(CODE, b"VALUE = 6\n")
        second = self.snapshot()["revision"]
        args = SimpleNamespace(archive=self.archive, module=MODULE, revision=second,
                               target=self.target, apply=True, profile="synthetic", expected_current=None)
        rename = Path.rename

        def fail_stage_rename(path, destination):
            if path.name == "next" and destination == self.installed:
                self.assertFalse(self.installed.exists())
                raise PermissionError("synthetic failure publishing staged directory")
            return rename(path, destination)

        with patch.object(Path, "rename", fail_stage_rename):
            with self.assertRaisesRegex(PermissionError, "failure publishing"):
                reuse_tool.install(args)
        self.assertEqual((self.installed / CODE).read_bytes(), self.original)
        self.assertFalse((self.target / ".reuse-transaction").exists())
        self.assertEqual(self.install(first)["action"], "unchanged")

    def test_snapshot_rejects_index_that_exceeds_its_own_read_limit(self):
        prefix = "/".join(["雪" * 76] * 3)
        for index in range(509):
            path = f"{prefix}/{index:03}.txt"
            self.manifest["files"].append({"path": path, "role": "support"})
            self.write_fixture(path, b"A\n")
        (self.source / "reuse-module.json").write_text(
            json.dumps(self.manifest, ensure_ascii=False), encoding="utf-8",
        )
        for flags in (("--preview",), ()):
            self.run_cli("snapshot", self.source, self.archive, *flags, error="archive index exceeds size limit")
        self.assertFalse((self.archive / MODULE).exists())

    def test_refuses_hardlink_to_other_synthetic_file(self):
        other = self.base / "outside.py"
        other.write_bytes(b"Outside fixture.\n")
        selected = self.source / CODE
        selected.unlink()
        os.link(other, selected)
        self.run_cli("snapshot", self.source, self.archive, error="hard link")
        self.assertEqual(other.read_bytes(), b"Outside fixture.\n")
        self.assertFalse((self.archive / MODULE).exists())

    def test_refuses_linked_source_directory_and_target_containers(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "sample.py").write_bytes(b"Outside fixture.\n")
        revision = self.snapshot()["revision"]
        linked = self.source / "linked"
        if os.name == "nt":
            result = subprocess.run(
                [os.environ["COMSPEC"], "/d", "/c", "mklink", "/J", str(linked), str(outside)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            linked.symlink_to(outside, target_is_directory=True)
        self.manifest["files"][0]["path"] = "linked/sample.py"
        self.write_manifest()
        self.run_cli("snapshot", self.source, self.archive, error="link or reparse")
        self.run_cli("snapshot", linked, self.archive, error="link or reparse")
        linked.rename(self.target / "modules")
        self.install(revision, "--apply", error="link or reparse")
        self.assertEqual((outside / "sample.py").read_bytes(), b"Outside fixture.\n")
        self.assertFalse((outside / MODULE).exists())

    def test_rejects_unknown_metadata_keys_and_duplicate_json_keys(self):
        self.manifest["env"] = {"ACCESS_KEY": "synthetic-value"}
        self.write_manifest()
        self.run_cli("snapshot", self.source, self.archive, error="invalid manifest fields")
        (self.source / "reuse-module.json").write_text('{"module":"sample","module":"other"}', encoding="utf-8")
        self.run_cli("snapshot", self.source, self.archive, error="duplicate JSON key")


class LocalProfileTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="harbor-local-test-", dir=CLI.parent)
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.source, self.archive, self.target = (self.base / name for name in ("intake", "store", "consumer"))
        for role, root in (("source", self.source), ("archive", self.archive), ("target", self.target)):
            self.run_cli("init", role, root, "--profile", "local")
        self.manifest = {
            "module": MODULE, "origin": "operator-supplied", "license": "MIT", "dependencies": [],
            "files": [
                {"path": CODE, "role": "module"},
                {"path": TEST, "role": "test"},
                {"path": LICENSE, "role": "license"},
            ],
        }
        self.write_manifest()
        self.write_inbox(CODE, b"VALUE = 1\n")
        self.write_inbox(TEST, b"# Operator-supplied test fixture.\n")
        self.write_inbox(LICENSE, b"License fixture.\n")

    run_cli = ReuseToolTest.run_cli

    def write_manifest(self):
        (self.source / "reuse-module.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def write_inbox(self, relative, data):
        path = self.source / "inbox" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def preview_snapshot(self, name=MODULE, *, error=None):
        return self.run_cli("snapshot", self.source, self.archive, "--profile", "local",
                            "--module", name, "--preview", error=error)

    def commit_snapshot(self, revision, *, error=None):
        return self.run_cli("snapshot", self.source, self.archive, "--profile", "local",
                            "--module", MODULE, "--expected-revision", revision, error=error)

    def install(self, revision, *args, error=None):
        return self.run_cli("install", self.archive, MODULE, revision, self.target,
                            "--profile", "local", *args, error=error)

    def test_explicit_snapshot_apply_update_and_rollback_bind_to_reviewed_revisions(self):
        self.write_inbox("omitted.txt", b"Unselected local fixture.\n")
        first_preview = self.preview_snapshot()
        first = first_preview["revision"]
        self.assertEqual(set(first_preview["inventory"]), {CODE, TEST, LICENSE})
        self.assertFalse((self.archive / MODULE).exists())
        self.run_cli("snapshot", self.source, self.archive, "--profile", "local",
                     "--module", MODULE, error="requires --expected-revision")
        self.assertTrue(self.commit_snapshot(first)["created"])
        self.run_cli("list", self.archive, error="opt-in")
        self.assertEqual({"modules": [{"module": MODULE, "revisions": [first]}]},
                         self.run_cli("list", self.archive, MODULE, "--profile", "local"))
        self.assertFalse(self.commit_snapshot(first)["created"])
        self.assertIsNone(self.install(first)["current_revision"])
        self.assertFalse((self.target / "modules").exists())
        self.install(first, "--apply", error="requires --expected-current")
        self.assertTrue(self.install(first, "--apply", "--expected-current", "empty")["applied"])
        module = self.target / "modules" / MODULE
        self.assertEqual((module / CODE).read_bytes(), b"VALUE = 1\n")
        self.assertFalse((module / "omitted.txt").exists())

        self.write_inbox(CODE, b"VALUE = 2\n")
        self.commit_snapshot(first, error="source revision changed")
        second = self.preview_snapshot()["revision"]
        self.commit_snapshot(second)
        compared = self.run_cli("diff", self.archive, MODULE, first, second, "--profile", "local")
        self.assertEqual(compared["changes"]["changed"], [CODE])
        self.assertEqual(self.install(second)["current_revision"], first)
        self.install(second, "--apply", "--expected-current", "empty", error="target revision changed")
        self.assertEqual((module / CODE).read_bytes(), b"VALUE = 1\n")
        self.install(second, "--apply", "--expected-current", first)
        self.assertEqual((module / CODE).read_bytes(), b"VALUE = 2\n")
        self.install(first, "--apply", "--expected-current", first, error="target revision changed")
        self.install(first, "--apply", "--expected-current", second)
        self.assertEqual((module / CODE).read_bytes(), b"VALUE = 1\n")
        (module / CODE).write_bytes(b"VALUE = 123\n")
        self.install(second, "--apply", "--expected-current", first, error="local changes")
        self.assertEqual((module / CODE).read_bytes(), b"VALUE = 123\n")

    def test_local_inbox_profile_and_module_name_are_separate_gates(self):
        self.run_cli("snapshot", self.source, self.archive, "--preview", error="opt-in")
        self.run_cli("init", "source", self.source, "--profile", "local", error="new directory")
        synthetic = self.base / "synthetic"
        self.run_cli("init", "archive", synthetic)
        self.run_cli("snapshot", self.source, synthetic, "--profile", "local", "--module", MODULE,
                     "--preview", error="opt-in")
        self.run_cli("snapshot", self.source, self.archive, "--profile", "local",
                     "--preview", error="requires --module")
        selected = self.source / "inbox" / CODE
        selected.unlink()
        (self.source / "src").mkdir()
        (self.source / CODE).write_bytes(b"VALUE = 99\n")
        self.preview_snapshot("other", error="requested module does not match")
        self.preview_snapshot(error="expected a regular file")
        self.assertFalse((self.archive / MODULE).exists())

    def test_local_selection_rejects_private_paths_binary_and_sensitive_values(self):
        for path in ("auth.json", ".env", "data/customers.csv", "notes/personal.txt", "keys/signing.txt"):
            with self.subTest(path=path):
                self.manifest["files"][0]["path"] = path
                self.write_manifest()
                self.preview_snapshot(error="unsafe manifest path")
        self.manifest["files"][0]["path"] = CODE
        self.write_manifest()
        for contents, error in (
            (b"a\x00b", "protected or binary"),
            (b"\x89PNG", "only UTF-8 text"),
            (b'PASSWORD = "invented-sample-value"\n', "sensitive content"),
            (b'{"client_secret": "invented-example-value"}\n', "sensitive content"),
            (b'author = "invented-label@example.invalid"\n', "sensitive content"),
            (b'{"phone": "+0 000 0000"}\n', "sensitive content"),
            (b"-----BEGIN PRIVATE KEY-----\n", "protected or binary"),
        ):
            with self.subTest(contents=contents):
                self.write_inbox(CODE, contents)
                self.preview_snapshot(error=error)
        self.assertFalse((self.archive / MODULE).exists())


if __name__ == "__main__":
    unittest.main()
