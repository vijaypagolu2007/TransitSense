"""Compare an extracted local installation with a pinned, audited release ZIP.

No extraction, migration, deletion or private runtime/configuration inspection.
Run this trusted verifier from a known-good source before launching the target.
"""
from __future__ import annotations
import argparse
from hashlib import sha256
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import zipfile

from scripts import audit_release

MAX_ZIP_BYTES = 50 * 1024 * 1024
MAX_DIRECTORY_ENTRIES = 1500

class VerifyError(Exception):
    """Only fixed error codes may reach a report."""

def _kind(st):
    if (stat.S_ISLNK(st.st_mode) or
            getattr(st,'st_file_attributes',0) & getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0x400)):
        return 'unsafe'
    if stat.S_ISDIR(st.st_mode):return 'directory'
    if stat.S_ISREG(st.st_mode) and st.st_nlink==1:return 'file'
    return 'unsafe'

def _checked_path(path, requested_kind):
    # Never resolve through user-provided links/junctions.
    path=Path(path)
    if '..' in path.parts:raise VerifyError('unsafe_input_path')
    path=path.absolute()
    for part in (*reversed(path.parents),path):
        want=requested_kind if part==path else 'directory'
        if _kind(part.lstat())!=want:raise VerifyError('unsafe_input_path')
    return path

def _signature(st):
    return (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)

def _open_identity(st):
    # On Windows lstat may expose creation time as ctime while fstat
    # exposes last metadata change. Compare the common creation timestamp
    # across APIs and retain both full ctime checks within their own API.
    if os.name == 'nt' and hasattr(st, 'st_birthtime_ns'):
        return (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_birthtime_ns)
    return _signature(st)

def _hash_file(path, limit, expected_size=None, *, capture=False):
    before=path.lstat()
    if _kind(before)!='file':raise VerifyError('unsafe_source_entry')
    if before.st_size>limit or (expected_size is not None and before.st_size!=expected_size):
        raise VerifyError('size_mismatch')
    flags=os.O_RDONLY | getattr(os,'O_BINARY',0) | getattr(os,'O_NOFOLLOW',0) | getattr(os,'O_NONBLOCK',0)
    fd=os.open(path,flags)
    try:
        current=os.fstat(fd)
        if _kind(current)!='file' or _open_identity(current)!=_open_identity(before):
            raise VerifyError('source_changed_during_check')
        digest=sha256()
        captured=bytearray() if capture else None
        with os.fdopen(fd,'rb',closefd=False) as stream:
            remaining=before.st_size
            while remaining:
                data=stream.read(min(remaining,1024*1024))
                if not data:raise VerifyError('source_changed_during_check')
                digest.update(data);remaining-=len(data)
                if capture:captured.extend(data)
            if stream.read(1):raise VerifyError('source_changed_during_check')
        final_fd,final_path=os.fstat(fd),path.lstat()
        if (_kind(final_fd)!='file' or _kind(final_path)!='file'
                or _signature(final_fd)!=_signature(current) or _signature(final_path)!=_signature(before)
                or _open_identity(final_fd)!=_open_identity(final_path)):
            raise VerifyError('source_changed_during_check')
        return (digest.hexdigest(),_signature(before),bytes(captured)) if capture else (digest.hexdigest(),_signature(before))
    finally:os.close(fd)

class _ArchiveSnapshot(io.BytesIO):
    """Read-only snapshot of the exact file bytes already checked by FD."""
    # Existing safe archive reader expects the Path interface for its regular
    # file guard, then passes directly to zipfile.ZipFile (supports streams).
    def is_symlink(self):return False
    def is_file(self):return True

def _archive(zip_path, expected_sha256):
    if not isinstance(expected_sha256,str) or not re.fullmatch(r'[0-9a-fA-F]{64}',expected_sha256):
        raise VerifyError('invalid_expected_sha256')
    path=_checked_path(zip_path,'file')
    actual,signature,data=_hash_file(path,MAX_ZIP_BYTES,capture=True)
    if actual!=expected_sha256.lower():raise VerifyError('archive_sha256_mismatch')
    try:
        with _ArchiveSnapshot(data) as pinned:
            entries,skipped=audit_release.archive_files(pinned)
        result=audit_release.audit(entries,skipped)
        if not isinstance(result,dict) or result.get('status')!='ok' or skipped:
            raise VerifyError('archive_audit_failed')
    except (audit_release.AuditError,zipfile.BadZipFile,RuntimeError,TypeError,ValueError,KeyError):
        # Existing audit often includes member names. Suppress such data.
        raise VerifyError('archive_audit_failed') from None
    if _hash_file(path,MAX_ZIP_BYTES)!=(actual,signature):
        raise VerifyError('archive_changed_during_check')
    return {name:(len(data),sha256(data).hexdigest()) for name,data in entries.items()}

def _compare(directory, manifest):
    root=_checked_path(directory,'directory')
    expected_dirs={p.as_posix() for name in manifest for p in PurePosixPath(name).parents if p.as_posix()!='.'}
    py_parents={PurePosixPath(name).parent.as_posix() for name in manifest if name.endswith('.py')}
    counts={'expected_source_files':len(manifest),'identical_source_files':0,'modified_source_files':0,
            'missing_source_files':0,'unexpected_entries':0,'unsafe_entries':0,
            'generated_cache_directories_skipped':0,'runtime_directory_skipped':0,
            'local_config_file_skipped':0}
    found=set();seen_names=set();visits=0
    def walk(folder, rel=''):
        nonlocal visits
        start=folder.lstat()
        if _kind(start)!='directory':raise VerifyError('directory_changed_during_check')
        with os.scandir(folder) as rows:
            for row in rows:
                visits+=1
                if visits>MAX_DIRECTORY_ENTRIES:raise VerifyError('directory_entry_budget_exceeded')
                name=rel+'/'+row.name if rel else row.name
                folded=name.casefold()
                if folded in seen_names:
                    counts['unsafe_entries']+=1;continue
                seen_names.add(folded)
                try:audit_release.safe_name(name)
                except audit_release.AuditError:
                    counts['unsafe_entries']+=1;continue
                path=Path(row.path)
                kind=_kind(path.lstat())
                if kind=='unsafe':
                    counts['unsafe_entries']+=1;continue
                # Only entry metadata; private contents never opened/enumerated.
                if name=='.transitsense' and kind=='directory':
                    counts['runtime_directory_skipped']+=1;continue
                if name=='.env' and kind=='file':
                    counts['local_config_file_skipped']+=1;continue
                if (row.name=='__pycache__' and kind=='directory' and
                        (rel or '.') in py_parents):
                    counts['generated_cache_directories_skipped']+=1;continue
                if kind=='directory':
                    if name not in expected_dirs:
                        counts['unexpected_entries']+=1;continue
                    walk(path,name)
                elif name in manifest:
                    found.add(name)
                    size,expected=manifest[name]
                    try:actual,_=_hash_file(_checked_path(path,'file'),audit_release.MAX_FILE,size)
                    except VerifyError as exc:
                        if str(exc)=='size_mismatch':
                            counts['modified_source_files']+=1;continue
                        raise
                    counts['identical_source_files' if actual==expected else 'modified_source_files']+=1
                else:
                    # Unexpected files are rejected without opening, and
                    # unknown directory trees are rejected without traversal.
                    counts['unexpected_entries']+=1
        if _signature(folder.lstat())!=_signature(start):
            raise VerifyError('directory_changed_during_check')
    walk(root)
    counts['missing_source_files']=len(set(manifest)-found)
    fail=any(counts[k] for k in ('modified_source_files','missing_source_files','unexpected_entries','unsafe_entries'))
    return {'status':'failed' if fail else 'passed','archive_sha256_verified':True,
            'archive_audit_passed':True,'counts':counts,
            'scope':'Exact release bytes, local config/runtime/cache contents not inspected. No installation, runtime, licence, migration, malware or publication certification.'}

def verify_installation(zip_path, expected_sha256, directory):
    try:
        manifest=_archive(zip_path,expected_sha256)
        return _compare(directory,manifest)
    except VerifyError as exc:
        return {'status':'failed','failure':str(exc)}
    except (OSError,ValueError,TypeError,RuntimeError,KeyError,zipfile.BadZipFile):
        return {'status':'failed','failure':'input_unavailable_or_changed'}

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--zip',required=True,type=Path)
    p.add_argument('--sha256',required=True)
    p.add_argument('--directory',required=True,type=Path)
    args=p.parse_args(argv)
    report=verify_installation(args.zip,args.sha256,args.directory)
    print(json.dumps(report,sort_keys=True,indent=2,ensure_ascii=True))
    return 0 if report['status']=='passed' else 1

if __name__=='__main__':raise SystemExit(main())
