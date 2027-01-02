"""Offline source inventory, credential screen and bundled asset verification.

Directory mode counts and omits only root .git, .venv and .review directories.
ZIP mode accepts a flat tree or a single wrapper and never extracts or executes
members. Use a clean, stationary tree. Review findings and permissions manually.
"""

from __future__ import annotations

import argparse
import json
import re
import stat
import sys
import zipfile
from hashlib import sha256
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
MAX_FILE = 20 * 1024 * 1024
MAX_TOTAL = 40 * 1024 * 1024
MAX_ENTRIES = 500
START_WRAPPER_SHA256 = "90c6dce459750dc8817f8c55d8e0c22ef9404ee81c2ed29241619577ea265e1d"
VENDOR = "transitsense/web/vendor/"
BASEMAP = "transitsense/web/basemap/"
PINNED = {
    VENDOR + "LICENSE.txt": "ee5fc05a0677eaf69601d2c7db0d9ecd6cc27c3abc1d0733bc9ed34707cf8ef2",
    VENDOR
    + "maplibre-gl-csp-worker.js": "50c2677e0289262d4cbf21086c171fa273e01f634e1eef90b3e0a5bb628ffe96",
    VENDOR + "maplibre-gl-csp.js": "1cfc43c1efc96199b5a76b055084a86a61682a8351ee6ed13ffd2271dfc882ee",
    VENDOR + "maplibre-gl.css": "43c1d886b5fdf0aac4e7135bd6f84b823d9f48283a648012665f9be52c01389f",
    BASEMAP + "ODbL-1.0.txt": "77d2692c3d64efdd4db18dce2407699baf62930e2b50d6e5ed90b48acf16b7c1",
    BASEMAP + "hyderabad.geojson": "afb88ee4c46e6c76f6d55c638c4a278930d495a5afe8c7b87ea2953b54765d30",
    BASEMAP + "SOURCE.json": "618263c0e5471f24db93ec06f3e69af079ae889561f943f8fabeacd9c3d61c4e",
    BASEMAP + "README.md": "671a33e3af05bce7bf473585de2220c0743b6844caa43db21f9d33046a47f5c4",
}

ROOT_FILES = {
    "LICENSE",
    ".gitignore",
    "interchanges.example.json",
    ".gitattributes",
    "START.cmd",
    "TREE.txt",
    "README.md",
    "SETUP.md",
    "ARCHITECTURE.md",
    "SECURITY.md",
    "DATA_SOURCES.md",
    "CHANGELOG.md",
    "RELEASE.md",
    "THIRD_PARTY_NOTICES.md",
}
OBSERVATION_TEMPLATE = "docs/commuter_observation_template.md"
BLANK_TEMPLATE_SHA256 = "3e463d31e29c303c6b3bb5d3e664be255a144f1ecf84940dd49d5c6b3336b549"
VALIDATION_DOCS = {OBSERVATION_TEMPLATE, "docs/validation_protocol.md", "docs/validation_report.md"}
SOURCE_DIRS = {"scripts", "tests", "transitsense"}
DIRECTORIES = SOURCE_DIRS | {"docs", "transitsense/web", BASEMAP.rstrip("/"), VENDOR.rstrip("/")}
WEB = {
    "transitsense/web/" + name for name in ("index.html", "app.js", "style.css", "map.js", "map.css")
}
REQUIRED = (
    ROOT_FILES
    | VALIDATION_DOCS
    | WEB
    | set(PINNED)
    | {
        "scripts/audit_release.py",
        "scripts/check_commute_gtfs.py",
        "scripts/check_commute_recovery.py",
        "scripts/check_routing_differential.py",
        "scripts/commute_reference.py",
        "scripts/validate_commutes.py",
        "scripts/benchmark_routing.py",
        "scripts/routing_reference.py",
        "tests/test_commute_validation.py",
        "scripts/verify_release.py",
        "scripts/launch.py",
        "transitsense/__init__.py",
        "transitsense/__main__.py",
        "transitsense/console.py",
        "transitsense/webserver.py",
        "tests/test_release_audit.py",
    }
)

SECRET_PATTERNS = (
    re.compile(r"AIza[0-9A-Za-z_-]{35}"),
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"gh[pousr]_[0-9A-Za-z]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[A-Z0-9]{16}"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(
        r"(?i)(?:[A-Z]:\\Users\\[^\\\r\n]+|/home/[A-Za-z0-9._-]{1,64}/|/workspace/scratch/[0-9a-f]+/)"
    ),
    re.compile(r"eyJ[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"),
    re.compile(r"(?i)(?:/Users/[a-z0-9_.-]+/|[A-Z]:/Users/[^/\\\r\n]+/)"),
    re.compile(r"(?i)https?://[^\s/@:]+:[^\s/@]+@"),
    re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]{20,}"),
)
# Known literal canaries used in the offline credential isolation tests.
DUMMY_KEYS = {
    "NOT_A_REAL_KEY_UI_QA",
    "NOT_A_REAL_BROWSER_KEY",
    "PRIVATE-KEY-SENTINEL",
    "different-fixture-key",
    "PRIVATE-injection",
    "PRIVATE-fixture-key",
    "fixture-not-a-real-secret",
}
KEY_LITERAL = re.compile(
    r"""(?imx)\b(?:gemini_api_key|api_?key|access_token|client_secret|password)
             ['"]?\s*[:=]\s*(?:['"]([a-z0-9_./+=-]{12,})['"]|([a-z0-9_./+=-]{20,})\s*$)"""
)
EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


class AuditError(ValueError):
    pass


def _fail(message):
    raise AuditError(message)


def safe_name(name):
    if (
        not isinstance(name, str)
        or not name
        or "\\" in name
        or "\0" in name
        or name.startswith("/")
        or ":" in name
        or any(p in ("", ".", "..") for p in name.split("/"))
    ):
        _fail("Unsafe or ambiguous release entry name.")
    # The delivered ZIP is extracted on Windows as well as POSIX. Win32
    # strips trailing spaces/dots and treats device basenames (even with a
    # file extension) specially; a superficially allowed .py name or outer
    # archive root must not be able to alias a device or another member.
    for component in name.split("/"):
        if (
            component.endswith((" ", "."))
            or any(ord(c) < 32 or ord(c) == 127 or c in '<>"|?*' for c in component)
            or re.fullmatch(
                r"(?i:CON|PRN|AUX|NUL|CLOCK\$|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])",
                component.split(".", 1)[0].rstrip(" "),
            )
        ):
            _fail("Unsafe Windows release entry name.")
    return PurePosixPath(name).as_posix()


def allowed_name(name):
    if name in VALIDATION_DOCS:
        return True
    if name in PINNED or name in ROOT_FILES or name in WEB or name == "scripts/ui_harness.js":
        return True
    parts = name.split("/")
    return (
        len(parts) == 2
        and parts[0] in SOURCE_DIRS
        and re.fullmatch(r"[a-zA-Z0-9_]+\.py", parts[1]) is not None
    )


def _entry(entries, name, read, size, seen):
    name = safe_name(name)
    folded = name.casefold()
    if folded in seen:
        _fail("Duplicate or case-colliding release entry: " + name)
    seen.add(folded)
    if not allowed_name(name):
        _fail("Unexpected release file.")
    if type(size) is not int or size < 0 or size > MAX_FILE:
        _fail("Oversized release file: " + name)
    if len(entries) >= MAX_ENTRIES or sum(len(v) for v in entries.values()) + size > MAX_TOTAL:
        _fail("Release exceeds source size/member budget.")
    data = read()
    if len(data) != size:
        _fail("File changed during release audit: " + name)
    entries[name] = data


def _checked_stat(path):
    info = path.lstat()
    if (
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        _fail("Symlinks and reparse points are not allowed.")
    return info


def directory_files(root):
    if not stat.S_ISDIR(_checked_stat(root).st_mode):
        _fail("Expected a regular source directory.")
    entries, seen, skipped = {}, set(), 0

    def walk(directory):
        nonlocal skipped
        for path in sorted(directory.iterdir()):
            name = path.relative_to(root).as_posix()
            info = _checked_stat(path)
            if stat.S_ISDIR(info.st_mode):
                if name in {".git", ".venv", ".review"}:
                    skipped += 1
                    continue
                if name not in DIRECTORIES:
                    _fail("Unexpected source directory.")
                walk(path)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                _entry(entries, name, path.read_bytes, info.st_size, seen)
            else:
                _fail("Special files and hard links are not allowed.")

    walk(root)
    return entries, skipped


def archive_files(path):
    if path.is_symlink() or not path.is_file():
        _fail("Expected a regular ZIP file.")
    with zipfile.ZipFile(path) as z:
        infos = z.infolist()
        if len(infos) > MAX_ENTRIES * 2:
            _fail("Too many archive members.")
        files = []
        all_names = set()
        for item in infos:
            if item.orig_filename != item.filename:
                _fail("Noncanonical ZIP member name.")
            raw_name = item.filename[:-1] if item.is_dir() else item.filename
            name = safe_name(raw_name)
            folded = name.casefold()
            if folded in all_names:
                _fail("Duplicate or case-colliding archive member.")
            all_names.add(folded)
            mode = (item.external_attr >> 16) & 0xFFFF
            kind = stat.S_IFMT(mode)
            if kind not in ((0, stat.S_IFDIR) if item.is_dir() else (0, stat.S_IFREG)):
                _fail("Symlink or special archive member.")
            if item.flag_bits & 1:
                _fail("Encrypted archive member cannot be reviewed.")
            if item.is_dir() and item.file_size:
                _fail("Archive directory contains hidden data.")
            if not item.is_dir():
                files.append((name, item))
        names = {n for n, _ in files}
        prefix = ""
        if "README.md" not in names and files:
            roots = {PurePosixPath(n).parts[0] for n, _ in files}
            if len(roots) == 1:
                prefix = next(iter(roots)) + "/"
        entries = {}
        seen = set()
        for name, item in files:
            if prefix and not name.startswith(prefix):
                _fail("Unexpected archive root.")
            short = name[len(prefix) :]
            _entry(entries, short, lambda item=item: z.read(item), item.file_size, seen)
        # Reject empty directories that mask private/generated content or
        # unrelated root paths, even though directory entries hold no bytes.
        file_parents = {
            p.as_posix() for n in names for p in PurePosixPath(n).parents if p.as_posix() != "."
        }
        for item in infos:
            if item.is_dir() and item.filename.rstrip("/") not in file_parents:
                _fail("Unexpected empty archive directory.")
    return entries, 0


def text_audit(name, data):
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        _fail("Non-text source file: " + name)
    if "\0" in text:
        _fail("Binary or null-containing source file: " + name)
    if name == OBSERVATION_TEMPLATE and sha256(data.replace(b"\r\n", b"\n")).hexdigest() != BLANK_TEMPLATE_SHA256:
        _fail("Only the reviewed blank commuter observation template may be distributed.")
    if any(p.search(text) for p in SECRET_PATTERNS):
        _fail("Potential credential or machine-specific path in " + name)
    if any((match[1] or match[2]) not in DUMMY_KEYS for match in KEY_LITERAL.finditer(text)):
        _fail("Possible hardcoded credential in " + name)
    # Catch quoted opaque stop keys of the mixed-case shape used in old
    # schedule controls. This heuristic supplements manual fixture review.
    for token in re.findall(r"""['"]([a-zA-Z0-9]{8})['"]""", text):
        if sum(c.isupper() for c in token) >= 2 and sum(c.islower() for c in token) >= 2:
            if any(c.isdigit() for c in token) or sum(c.isupper() for c in token) >= 3:
                _fail("Review possible source-derived identifier in " + name)
    if name == "interchanges.example.json":
        expected = [{
            "bus_stop_sha256": sha256(b"B1").hexdigest(),
            "metro_stop_sha256": sha256(b"M0").hexdigest(),
            "facility": "Fictional interchange",
            "source": "https://example.invalid/facility",
        }]
        if text.replace("\r\n", "\n") != json.dumps(expected, indent=2) + "\n":
            _fail("Interchange example must contain only the reviewed fictional pair.")
    elif re.search(r"""(?:bus|metro)_stop_sha256['"]?\s*[:=]\s*['"][a-fA-F0-9]{64}""", text):
        _fail("Embedded interchange fingerprint in " + name)
    if EMAIL.search(text):
        # Source package contains no personal mail records. The upstream pinned
        # licence text/vendor assets are independently verified and skipped.
        for match in EMAIL.finditer(text):
            domain = match.group().rsplit("@", 1)[1].lower()
            if domain not in {"example.com", "example.org", "example.net"} and not domain.endswith(
                (".example", ".invalid")
            ):
                _fail("Unexpected e-mail address in " + name)
    return text


def check_inventory(entries):
    missing = REQUIRED.difference(entries)
    if missing:
        _fail("Missing required release source: " + ", ".join(sorted(missing)))
    names = text_audit("TREE.txt", entries["TREE.txt"]).splitlines()
    if len(names) != len(entries) or set(names) != set(entries):
        _fail("TREE.txt must list each release file exactly once, including itself.")
    if not all(allowed_name(safe_name(name)) for name in names):
        _fail("Unexpected release file in inventory.")


def check_assets(entries):
    for name, expected in PINNED.items():
        if sha256(entries[name]).hexdigest() != expected:
            _fail("Pinned asset or provenance checksum mismatch: " + name)
    manifest = json.loads(entries[BASEMAP + "SOURCE.json"])
    geographic = entries[BASEMAP + "hyderabad.geojson"]
    if (
        manifest["output_sha256"] != sha256(geographic).hexdigest()
        or manifest["output_size_bytes"] != len(geographic)
        or "ODbL" not in manifest["license"]
        or "OpenStreetMap contributors" not in manifest["attribution"]
    ):
        _fail("OSM provenance does not match the bundled geographic database.")
    notices = entries["THIRD_PARTY_NOTICES.md"]
    for reference in (
        b"OpenStreetMap contributors",
        b"ODbL",
        b"MapLibre",
        b"vendor/LICENSE.txt",
        b"basemap/SOURCE.json",
        b"basemap/ODbL-1.0.txt",
    ):
        if reference not in notices:
            _fail("Missing third-party credit or licence reference.")


def audit(entries, skipped=0):
    check_inventory(entries)
    check_assets(entries)
    if sha256(entries["LICENSE"].replace(b"\r\n", b"\n")).hexdigest() != "89a3da59d01c5e68934d313eee9ed7827335551b430b832429213234e3eb9769":
        _fail("LICENSE differs from the reviewed MIT licence.")
    if sha256(entries["START.cmd"].replace(b"\r\n", b"\n")).hexdigest() != START_WRAPPER_SHA256:
        _fail("START.cmd differs from the reviewed local launcher wrapper.")
    python_files = 0
    for name, data in entries.items():
        if name in PINNED:
            continue
        text = text_audit(name, data)
        if name.endswith(".py"):
            try:
                compile(text, name, "exec", dont_inherit=True)
            except (SyntaxError, ValueError, OverflowError):
                _fail("Invalid Python source: " + name)
            python_files += 1
    return {
        "status": "ok",
        "files": len(entries),
        "uncompressed_bytes": sum(map(len, entries.values())),
        "directory_local_folders_skipped": skipped,
        "verified_pinned_assets": len(PINNED),
        "text_files_screened": len(entries) - len(PINNED),
        "python_files_compiled": python_files,
        "limitations": "Static checks cannot establish every secret is absent or grant distribution rights.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--directory", type=Path, default=None)
    group.add_argument("--zip", type=Path)
    args = parser.parse_args(argv)
    try:
        entries, skipped = (
            archive_files(args.zip) if args.zip else directory_files(args.directory or ROOT)
        )
        result = audit(entries, skipped)
    except (AuditError, OSError, zipfile.BadZipFile, RuntimeError, TypeError, ValueError) as exc:
        # Never print raw credential matches, unexpected member names or paths
        # outside the source roots. AuditError messages contain safe names.
        reason = (
            str(exc)
            if isinstance(exc, AuditError)
            else "Could not read or validate the release source."
        )
        print(json.dumps({"status": "failed", "reason": reason}, indent=2), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
