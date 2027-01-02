"""Offline source release audit with synthetic negative controls."""

import stat
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from scripts import audit_release as a


class ReleaseAuditTests(unittest.TestCase):
    def test_source_paths_only(self):
        for name in (
            ".env",
            ".env.example",
            "raw.sqlite3",
            "scripts/stops.txt",
            "transitsense/web/positions.json",
            "evaluation/aggregate.json",
            "data/sample.pbf",
            "screenshots/private.png",
            "archive.zip",
            "transitsense/web/basemap/private.geojson",
            "OTHER.cmd",
            "scripts/start.cmd",
            "START.bat",
            "startup.ps1",
            "scripts/local.exe",
            ".review/test.py",
            ".transitsense/saved.json",
            "candidate-evidence/results.txt",
            "docs/observations.csv",
            "docs/private.md",
            "docs/validation_report.json",
            "docs/commuter_observation_template.py",
            "docs/archive/validation_protocol.md",
        ):
            self.assertFalse(a.allowed_name(name), name)
        for name in (
            ".gitignore",
            "START.cmd",
            "scripts/verify_release.py",
            "docs/commuter_observation_template.md",
            "docs/validation_protocol.md",
            "docs/validation_report.md",
            "tests/test_stop_board.py",
            "transitsense/web/basemap/SOURCE.json",
            "transitsense/web/basemap/hyderabad.geojson",
        ):
            self.assertTrue(a.allowed_name(name), name)

    def test_require_the_reviewed_blank_observation_template(self):
        name = a.OBSERVATION_TEMPLATE
        blank = (a.ROOT / name).read_bytes().replace(b"\r\n", b"\n")
        self.assertTrue(a.VALIDATION_DOCS.issubset(a.REQUIRED))
        self.assertTrue(a.text_audit(name, blank.replace(b"\n", b"\r\n")))
        for edit in (b"", blank + b"attempt-1", blank.replace(b"attempt_code", b"attempt-1")):
            with self.assertRaisesRegex(a.AuditError, "blank commuter"):
                a.text_audit(name, edit)

    def test_unsafe_paths_including_windows_aliases(self):
        for name in (
            "../escape.py",
            "/absolute.py",
            "scripts/../README.md",
            "C:/secret.txt",
            "bad\\path.py",
            "scripts/CON.py",
            "tests/aux.PY",
            "NUL/README.md",
            "COM1/README.md",
            "LPT\u00b2/README.md",
            "CON .py",
            "release./README.md",
            "release /README.md",
            "bad<>/README.md",
            "bad\x1f/README.md",
            "nested//empty",
        ):
            with self.subTest(name=name), self.assertRaises(a.AuditError):
                a.safe_name(name)

    def test_directory_ignores_only_local_tool_directories_at_root(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            (root / "README.md").write_bytes(b"public")
            for name in (".review", ".venv", ".git"):
                (root / name).mkdir()
                (root / name / "local.bin").write_bytes(b"\x00")
            self.assertEqual(a.directory_files(root), ({"README.md": b"public"}, 3))
            (root / "scripts").mkdir()
            for name in ("__pycache__", "scripts/.venv", ".transitsense", "downloads", "evaluation"):
                with self.subTest(name=name):
                    (root / name).mkdir()
                    with self.assertRaises(a.AuditError):
                        a.directory_files(root)
                    (root / name).rmdir()

    def test_archive_path_type_and_case_checks(self):
        link = zipfile.ZipInfo("scripts/fixture.py")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with TemporaryDirectory() as d:
            archive = Path(d) / "review.zip"
            for name in (
                link,
                "../outside.txt",
                "readme.md",
                "raw.sqlite3",
                "NUL/README.md",
                "release./README.md",
                "scripts/CON.py",
                ".review/hidden.py",
                "scripts/",
            ):
                with self.subTest(name=name):
                    with zipfile.ZipFile(archive, "w") as z:
                        z.writestr("README.md", "fixture")
                        z.writestr(name, "unwanted")
                    with self.assertRaises(a.AuditError):
                        a.archive_files(archive)

    def test_size_and_type_fail_before_read(self):
        read = Mock()
        for name, size in (("README.md", a.MAX_FILE + 1), ("trips.txt", 100), (".env", 10)):
            with self.assertRaises(a.AuditError):
                a._entry({}, name, read, size, set())
        read.assert_not_called()

    def test_credentials_and_private_paths_are_rejected_without_echo(self):
        samples = (
            "AIza" + "A" * 35,
            "github_pat_" + "b" * 30,
            "ghp_" + "c" * 25,
            "AKIA" + "D" * 16,
            "sk-" + "X" * 30,
            "Bearer " + "z" * 24,
            "-----BEGIN " + "PRIVATE KEY-----",
            "api_key='" + "m" * 24 + "'",
            "GEMINI_API_KEY=" + "n" * 20,
            "https://" + "user:secret" + "@example.invalid",
            "mail" + "@personal.test",
            "C:" + r"\Users\sample\home",
            "/home" + "/sample/test",
        )
        for i, value in enumerate(samples):
            with self.subTest(index=i), self.assertRaises(a.AuditError) as caught:
                a.text_audit("tests/sample.py", value.encode())
            self.assertNotIn(value, str(caught.exception))
        self.assertTrue(a.text_audit("README.md", b"test@example.org"))

    def test_opaque_archive_keys_rejected_without_echo(self):
        for token in ("AaBb" + "CdEf", "AaBb" + "c12d"):
            with self.assertRaises(a.AuditError) as caught:
                a.text_audit("scripts/example.py", repr(token).encode())
            self.assertNotIn(token, str(caught.exception))

    def test_local_interchanges_and_modified_examples_are_rejected(self):
        self.assertFalse(a.allowed_name(".transitsense/interchanges.json"))
        self.assertFalse(a.allowed_name("interchanges.json"))
        with self.assertRaises(a.AuditError):
            a.text_audit("interchanges.example.json", b"[]")
        with self.assertRaises(a.AuditError):
            a.text_audit("transitsense/multimodal.py", b'{"bus_stop_sha256":"' + b"a"*64 + b'"}')

    def test_binary_or_invalid_source_rejected(self):
        for payload in (b"SQLite format 3\0", b"\xff\xff"):
            with self.assertRaises(a.AuditError):
                a.text_audit("scripts/test.py", payload)

    def test_tree_exact_membership(self):
        entries = dict.fromkeys(a.REQUIRED, b"")
        tree = ("\n".join(sorted(entries)) + "\n").encode()
        entries["TREE.txt"] = tree
        a.check_inventory(entries)
        for changed in (
            {**entries, "TREE.txt": tree + b"README.md\n"},
            {**entries, "scripts/extra.py": b"pass"},
            {k: v for k, v in entries.items() if k != "SECURITY.md"},
            {**entries, "TREE.txt": tree + b".env\n", ".env": b""},
        ):
            with self.assertRaises(a.AuditError):
                a.check_inventory(changed)

    def test_asset_provenance_and_notices_must_remain_intact(self):
        files = {name: (a.ROOT / name).read_bytes() for name in (*a.PINNED, "THIRD_PARTY_NOTICES.md")}
        a.check_assets(files)
        for name in files:
            with self.subTest(name=name), self.assertRaises(a.AuditError):
                a.check_assets({**files, name: b"tampered"})

    def test_launcher_and_invalid_python_refused_without_executing_code(self):
        files = dict.fromkeys(a.REQUIRED, b"")
        for name in (*a.PINNED, a.OBSERVATION_TEMPLATE, "THIRD_PARTY_NOTICES.md",
                     "START.cmd", "interchanges.example.json", "LICENSE"):
            files[name] = (a.ROOT / name).read_bytes()
        files["TREE.txt"] = "\n".join(files).encode()
        files["transitsense/console.py"] = b"raise RuntimeError('must never execute')"
        self.assertEqual(a.audit(files)["status"], "ok")
        with self.assertRaisesRegex(a.AuditError, "LICENSE"):
            a.audit({**files, "LICENSE": b"changed"})
        with self.assertRaisesRegex(a.AuditError, "START.cmd"):
            a.audit({**files, "START.cmd": b"unexpected"})
        with self.assertRaisesRegex(a.AuditError, "Invalid Python"):
            a.audit({**files, "transitsense/console.py": b"def invalid("})


if __name__ == "__main__":
    unittest.main()
