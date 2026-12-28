"""Exercise real links when allowed and model only denied Windows metadata."""
import os
from pathlib import Path
import shutil
from types import SimpleNamespace
from unittest.mock import patch
import warnings


def _denied(exc):
    if os.name != "nt" or getattr(exc, "winerror", None) not in (5, 1314):
        raise exc
    warnings.warn("Windows denied link creation. Testing with synthetic link metadata.",
                  RuntimeWarning, stacklevel=3)


def _metadata(case, paths, *, alias=None, **overrides):
    original = Path.lstat

    def lstat(path):
        st = original(path)
        if path not in paths or (alias is not None and not alias.exists()):
            return st
        fields = {k: getattr(st, k) for k in dir(st) if k.startswith("st_")}
        fields.update(overrides)
        return SimpleNamespace(**fields)

    case.enterContext(patch.object(Path, "lstat", lstat))


def hardlink(case, alias, target):
    try:
        os.link(target, alias)
    except OSError as exc:
        _denied(exc)
        shutil.copyfile(target, alias)
        _metadata(case, {target, alias}, alias=alias, st_nlink=2)


def directory_link(case, alias, target):
    try:
        alias.symlink_to(target, target_is_directory=True)
        return alias.unlink
    except OSError as exc:
        if os.name != "nt" or exc.winerror not in (5, 1314):
            raise
    try:
        import _winapi
        _winapi.CreateJunction(str(target), str(alias))
        return alias.rmdir
    except OSError as exc:
        _denied(exc)
    # Failed junction creation can leave an ordinary empty directory.
    alias.mkdir(exist_ok=True)
    active = {alias}
    _metadata(case, active, st_file_attributes=0x400)
    original = Path.resolve

    def resolve(path, *args, **kwargs):
        if alias in active and path.is_relative_to(alias):
            path = target / path.relative_to(alias)
        return original(path, *args, **kwargs)

    case.enterContext(patch.object(Path, "resolve", resolve))

    def remove():
        active.clear()
        alias.rmdir()

    return remove
