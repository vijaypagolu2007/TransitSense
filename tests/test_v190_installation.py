import contextlib
from hashlib import sha256
import io
import json
import os
from pathlib import Path
from link_fixtures import directory_link, hardlink
import stat
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from scripts import verify_installation as verify

class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.target=self.root/'extracted'
        self.target.mkdir()
        self.archive=self.root/'release.zip'
        self.files={'README.md':b'one','scripts/example.py':b'two'}
        self.make_zip()
        for name,data in self.files.items():
            path=self.target/name
            path.parent.mkdir(exist_ok=True,parents=True)
            path.write_bytes(data)
        # Keep the real archive path, member/type/budget checker; only stub
        # full historical release-specific content manifest for a tiny fixture.
        self.audit=patch.object(verify.audit_release,'audit',return_value={'status':'ok'})
        self.audit.start();self.addCleanup(self.audit.stop)

    def make_zip(self,extra=None):
        with zipfile.ZipFile(self.archive,'w') as z:
            for name,data in self.files.items():z.writestr('release/'+name,data)
            if extra:z.writestr(*extra)
        if extra and isinstance(extra[0],str) and '\\' in extra[0]:
            # Windows zipfile normalizes backslashes at write time. Preserve
            # the original hostile name in both local and central records.
            raw = extra[0].encode('ascii')
            payload = self.archive.read_bytes().replace(raw.replace(b'\\',b'/'),raw)
            self.assertEqual(payload.count(raw),2)
            self.archive.write_bytes(payload)
        self.expected=sha256(self.archive.read_bytes()).hexdigest()

    def check(self):
        return verify.verify_installation(self.archive,self.expected,self.target)

    def test_exact_match_and_private_local_entries_not_read(self):
        (self.target/'.env').write_text('PRIVATE KEY TEXT')
        (self.target/'.transitsense').mkdir()
        (self.target/'.transitsense'/'private.sqlite3').write_text('PRIVATE MEMORY')
        (self.target/'scripts'/'__pycache__').mkdir()
        orig_hash=verify._hash_file
        orig_scan=os.scandir
        hashes=[];scans=[]
        def checked_hash(p,*a,**kw):
            hashes.append(Path(p).name)
            self.assertNotIn('.env',str(p))
            self.assertNotIn('.transitsense',str(p))
            self.assertNotIn('__pycache__',str(p))
            return orig_hash(p,*a,**kw)
        def checked_scan(p):
            scans.append(Path(p).name)
            self.assertNotIn('.transitsense',str(p))
            self.assertNotIn('__pycache__',str(p))
            return orig_scan(p)
        with patch.object(verify,'_hash_file',side_effect=checked_hash),patch.object(verify.os,'scandir',side_effect=checked_scan):
            result=self.check()
        self.assertEqual(result['status'],'passed')
        self.assertEqual(result['counts']['identical_source_files'],2)
        self.assertEqual(result['counts']['local_config_file_skipped'],1)
        self.assertEqual(result['counts']['runtime_directory_skipped'],1)
        self.assertEqual(result['counts']['generated_cache_directories_skipped'],1)
        self.assertNotIn('PRIVATE',json.dumps(result))

    def test_hash_mismatch_or_invalid(self):
        self.assertEqual(verify.verify_installation(self.archive,'0'*64,self.target)['failure'],'archive_sha256_mismatch')
        self.assertEqual(verify.verify_installation(self.archive,'private',self.target)['failure'],'invalid_expected_sha256')
        self.assertEqual(verify.verify_installation(self.archive,self.expected.upper(),self.target)['status'],'passed')

    def test_modified_missing_unexpected_and_no_extra_read(self):
        (self.target/'README.md').write_bytes(b'ONE')
        (self.target/'scripts'/'example.py').unlink()
        (self.target/'private-extra.txt').write_text('DO NOT READ')
        (self.target/'extra-folder').mkdir()
        orig=verify._hash_file
        def guard(path,*a,**kw):
            self.assertNotIn('private-extra',str(path));return orig(path,*a,**kw)
        with patch.object(verify,'_hash_file',side_effect=guard):
            result=self.check()
        self.assertEqual(result['status'],'failed')
        counts=result['counts']
        self.assertEqual((counts['modified_source_files'],counts['missing_source_files'],counts['unexpected_entries']),(1,1,2))
        self.assertNotIn('private-extra',json.dumps(result))

    def test_traversal_and_windows_unsafe_archive_member(self):
        for name in ('release/../private.txt','release/scripts/CoN.py','release/scripts/x.py.',
                     'release/scripts/EXAMPLE.py','release/scripts/X:secret.py','release/scripts\\x.py'):
            with self.subTest(name=name):
                self.make_zip((name,b'x'))
                self.assertEqual(self.check()['failure'],'archive_audit_failed')
                self.assertNotIn(name,json.dumps(self.check()))

    def test_archive_symlink_rejected(self):
        member=zipfile.ZipInfo('release/scripts/special.py')
        member.create_system=3
        member.external_attr=(stat.S_IFLNK|0o777)<<16
        self.make_zip((member,b'../private'))
        self.assertEqual(self.check()['failure'],'archive_audit_failed')

    def test_symlink_inputs_and_private_links_rejected(self):
        link=self.root/'link'
        directory_link(self, link,self.target)
        self.assertEqual(verify.verify_installation(self.archive,self.expected,link)['failure'],'unsafe_input_path')
        directory_link(self, self.target/'.transitsense',self.root)
        self.assertEqual(self.check()['counts']['unsafe_entries'],1)
        (self.target/'README.md').unlink()
        try:(self.target/'README.md').symlink_to(self.root/'never-read.txt')
        except OSError as exc:
            if os.name!='nt' or exc.winerror!=1314:raise
            directory_link(self, self.target/'README.md',self.root)
        result=self.check()
        self.assertEqual(result['counts']['unsafe_entries'],2)
        self.assertEqual(result['counts']['missing_source_files'],1)

    def test_descriptor_metadata_change_during_hash_fails_closed(self):
        from types import SimpleNamespace
        original=os.fstat
        calls=0
        def changing(fd):
            nonlocal calls
            st=original(fd)
            calls+=1
            if calls==1:return st
            attrs={key:getattr(st,key) for key in dir(st) if key.startswith('st_')}
            attrs['st_ctime_ns']+=1
            return SimpleNamespace(**attrs)
        with patch.object(os,'fstat',side_effect=changing):
            with self.assertRaisesRegex(verify.VerifyError,'source_changed_during_check'):
                verify._hash_file(self.archive,verify.MAX_ZIP_BYTES)

    def test_hardlink_rejected_and_reparse_classification(self):
        src=self.root/'sensitive'
        src.write_text('PRIVATE')
        (self.target/'README.md').unlink()
        hardlink(self, self.target/'README.md', src)
        self.assertEqual(self.check()['counts']['unsafe_entries'],1)
        from types import SimpleNamespace
        st=SimpleNamespace(st_mode=stat.S_IFDIR,st_file_attributes=0x400,st_nlink=1)
        self.assertEqual(verify._kind(st),'unsafe')

    def test_audit_uses_exact_pinned_snapshot_and_detects_changed_archive(self):
        original=verify.audit_release.archive_files
        def replace_after_snapshot(stream):
            # Audit receives the immutable, checked byte snapshot rather than
            # reopening the ZIP path. The subsequent on-disk comparison fails.
            self.archive.write_bytes(b'changed')
            return original(stream)
        with patch.object(verify.audit_release,'archive_files',side_effect=replace_after_snapshot):
            result=self.check()
        self.assertEqual(result,{'status':'failed','failure':'archive_changed_during_check'})

    def test_no_archive_audit_reason_leak(self):
        with patch.object(verify.audit_release,'audit',side_effect=verify.audit_release.AuditError('PRIVATE SECRET NAME')):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                rc=verify.main(['--zip',str(self.archive),'--sha256',self.expected,'--directory',str(self.target)])
        self.assertEqual(rc,1)
        self.assertEqual(json.loads(out.getvalue()),{'status':'failed','failure':'archive_audit_failed'})

if __name__=='__main__':unittest.main()
