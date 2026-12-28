from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from transitsense import memory, commutes, point_commutes, auto_commutes
from transitsense import local_memory_control as control


class V420MemoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.runtime=self.root/'runtime';self.runtime.mkdir()
        self.db=self.runtime/'memory.sqlite3';self.out=self.root/'private.json'
        with closing(memory.connect(self.db)) as c, c:
            memory.save(c,'Morning','R1','S1');memory.save(c,'morning','R2','S2')
            for n in ('Morning','morning'):
                c.execute('INSERT INTO obs VALUES(?,?,?)',(n,1,'{"sensitive-history":"raw-marker"}'))
                c.execute('INSERT INTO history(name,ts,summary) VALUES(?,?,?)',(n,1,'{"sensitive-history":"raw-marker"}'))
        self.exact=commutes.save_commute(self.db,'Morning','bus','S1','S2','08:00','09:00',1)
        self.auto=auto_commutes.save(self.db,'Morning','S1','S2','08:00','09:00')
        self.point=point_commutes.save_point_commute(self.db,'Morning',{'lat':17.4,'lon':78.5,'name':'Private home'},{'lat':17.42,'lon':78.52},'08:00','09:00',network='bus_only')

    def export(self,kind='legacy',**extra):
        return control.export_preference(self.db,kind,'Morning',self.out,confirm_private_export=True,**extra)

    def snapshot(self):
        with closing(sqlite3.connect(self.db)) as c, c:
            return {t:c.execute(f'SELECT * FROM {t} ORDER BY rowid').fetchall() for t in ('journeys','obs','history','commutes','point_commutes','auto_commutes')}

    def test_all_profiles_are_explicit_projected_and_read_only(self):
        before=self.db.read_bytes()
        for kind,rev in [('legacy',None),('commute',None),('auto',self.auto['revision']),('point',self.point['revision'])]:
            result=self.export(kind,revision=rev)
            self.assertEqual(result,{'status':'exported','kind':kind,'private':True})
            data=json.loads(self.out.read_text())
            self.assertEqual(data['preference']['name'],'Morning')
            self.assertEqual(set(data),{'format','kind','preference'})
            raw=self.out.read_text();self.assertNotIn('raw-marker',raw);self.assertNotIn('sensitive-history',raw)
            if os.name=='posix':self.assertEqual(self.out.stat().st_mode & 0o777,0o600)
            self.out.unlink()
            self.assertEqual(self.db.read_bytes(),before)

    def test_current_revision_required(self):
        for kind in ('auto','point'):
            for rev in (None,'0'*32,'not-a-revision'):
                with self.assertRaises(control.MemoryControlError):self.export(kind,revision=rev)
                self.assertFalse(self.out.exists())

    def test_no_implicit_creation_no_overwrite_and_scope(self):
        with self.assertRaises(control.MemoryControlError):control.export_preference(self.db,'legacy','Morning',self.out)
        with self.assertRaises(control.MemoryControlError):control.export_preference(self.runtime/'missing.db','legacy','Morning',self.out,confirm_private_export=True)
        self.assertFalse((self.runtime/'missing.db').exists())
        with self.assertRaises(control.MemoryControlError):control.export_preference(self.db,'legacy','Morning',self.runtime/'x.json',confirm_private_export=True)
        self.out.write_bytes(b'existing')
        with self.assertRaises(control.MemoryControlError):self.export()
        self.assertEqual(self.out.read_bytes(),b'existing')
        self.out.unlink()
        with self.assertRaises(control.MemoryControlError):control.export_preference(self.db,'legacy','MORNING',self.out,confirm_private_export=True)

    def test_forget_exact_legacy_preserves_case_variant_and_modern(self):
        before=self.snapshot()
        result=control.forget_legacy(self.db,'Morning','R1',stop_id='S1',confirm_delete=True)
        self.assertEqual(result['preferences_deleted'],1)
        after=self.snapshot()
        for t in ('commutes','point_commutes','auto_commutes'):self.assertEqual(after[t],before[t])
        for t in ('journeys','obs'):self.assertEqual(after[t],[r for r in before[t] if r[0]!='Morning'])
        self.assertEqual(after['history'],[r for r in before['history'] if r[1]!='Morning'])

    def test_mismatch_confirmation_and_no_stop(self):
        before=self.snapshot()
        for kwargs in ({'stop_id':'S1'}, {'stop_id':'S2','confirm_delete':True},{'no_stop':True,'confirm_delete':True},{'confirm_delete':True},{'no_stop':True,'stop_id':'S1','confirm_delete':True}):
            with self.assertRaises(control.MemoryControlError):control.forget_legacy(self.db,'Morning','R1',**kwargs)
        self.assertEqual(self.snapshot(),before)
        c=memory.connect(self.db)
        try:memory.save(c,'No stop','R3')
        finally:c.close()
        self.assertEqual(control.forget_legacy(self.db,'No stop','R3',no_stop=True,confirm_delete=True)['status'],'deleted')

    def test_case_collation_malformed_schema_refuses_without_scope_loss(self):
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute('ALTER TABLE history RENAME TO old_history')
            c.execute('CREATE TABLE history(id INTEGER PRIMARY KEY,name TEXT COLLATE NOCASE NOT NULL,ts INTEGER NOT NULL,summary TEXT NOT NULL)')
            c.execute('INSERT INTO history SELECT * FROM old_history');c.execute('DROP TABLE old_history')
        before=self.snapshot()
        with self.assertRaises(control.MemoryControlError):control.forget_legacy(self.db,'Morning','R1',stop_id='S1',confirm_delete=True)
        self.assertEqual(self.snapshot(),before)

    def test_duplicate_malformed_modern_table_is_refused(self):
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute('ALTER TABLE commutes RENAME TO original_commutes')
            c.execute('CREATE TABLE commutes AS SELECT * FROM original_commutes')
            c.execute('INSERT INTO commutes SELECT * FROM original_commutes')
        with self.assertRaises(control.MemoryControlError):self.export('commute')
        self.assertFalse(self.out.exists())

    def test_trigger_and_fk_dependencies_refused(self):
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute('CREATE TRIGGER wipe AFTER DELETE ON journeys BEGIN DELETE FROM commutes; END')
        before=self.snapshot()
        with self.assertRaises(control.MemoryControlError):control.forget_legacy(self.db,'Morning','R1',stop_id='S1',confirm_delete=True)
        self.assertEqual(self.snapshot(),before)
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute('DROP TRIGGER wipe');c.execute('CREATE TABLE legacy_dependency(n TEXT REFERENCES journeys(name) ON DELETE CASCADE)')
        with self.assertRaises(control.MemoryControlError):control.forget_legacy(self.db,'Morning','R1',stop_id='S1',confirm_delete=True)
        self.assertEqual(self.snapshot(),before)

    def test_partial_write_and_exclusive_publication(self):
        with mock.patch.object(control.os,'fsync',side_effect=OSError('simulated disk error')):
            with self.assertRaises(control.MemoryControlError):self.export()
        self.assertFalse(self.out.exists());self.assertEqual(list(self.root.glob('.private-transitsense-*')),[])
        real_link=control._publish_exclusive
        def competitor(src,dst,**kw):
            Path(dst).write_bytes(b'competitor won')
            return real_link(src,dst,**kw)
        with mock.patch.object(control,'_publish_exclusive',side_effect=competitor):
            with self.assertRaises(control.MemoryControlError):self.export()
        self.assertEqual(self.out.read_bytes(),b'competitor won');self.assertEqual(list(self.root.glob('.private-transitsense-*')),[])

    def test_links_and_sidecars_refused(self):
        for suffix in ('-wal','-shm','-journal'):
            side=Path(str(self.db)+suffix);side.touch()
            with self.assertRaises(control.MemoryControlError):self.export()
            side.unlink()
        if os.name=='posix':
            alias=self.runtime/'alias.db';alias.symlink_to(self.db)
            with self.assertRaises(control.MemoryControlError):control.export_preference(alias,'legacy','Morning',self.out,confirm_private_export=True)
            alias.unlink();alias.hardlink_to(self.db)
            with self.assertRaises(control.MemoryControlError):self.export()
            alias.unlink()
        self.assertFalse(self.out.exists())

    def test_cli_private_output_does_not_echo_preference(self):
        run=subprocess.run([sys.executable,'-B','-m','scripts.manage_local_memory','--db',str(self.db),'export','--kind','legacy','--name','Morning','--out',str(self.out),'--confirm-private-export'],capture_output=True,text=True,check=True)
        self.assertEqual(json.loads(run.stdout)['status'],'exported');self.assertNotIn('Morning',run.stdout+run.stderr)
        self.assertEqual(json.loads(self.out.read_text())['preference']['route_id'],'R1')


if __name__=='__main__':unittest.main()
