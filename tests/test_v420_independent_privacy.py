"""Independent synthetic privacy regressions: no user memory or provider access."""
from contextlib import closing
import json
import os,sqlite3,tempfile,unittest
from pathlib import Path
from link_fixtures import directory_link, hardlink
from unittest.mock import patch
from transitsense import local_memory_control as mod, memory, commutes,point_commutes,auto_commutes
class Review(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory()
  self.root=Path(self.tmp.name); self.db=self.root/'db'/'memory.db';self.db.parent.mkdir();self.out=self.root/'out.json'
 def tearDown(self): self.tmp.cleanup()
 def make(self,collate=''):
  c=sqlite3.connect(self.db)
  c.executescript(f'CREATE TABLE journeys(name TEXT PRIMARY KEY, route_id TEXT NOT NULL, stop_id TEXT); CREATE TABLE obs(name TEXT PRIMARY KEY {collate}, ts INTEGER NOT NULL, summary TEXT NOT NULL);CREATE TABLE history(id INTEGER PRIMARY KEY,name TEXT NOT NULL {collate},ts INTEGER NOT NULL,summary TEXT NOT NULL);')
  # NOCASE obs can't store same-name case variant, hence only other one.
  c.executemany('INSERT INTO journeys VALUES(?,?,?)',[('Morning','r1','s1'),('morning','r2','s2')])
  c.execute('INSERT INTO obs VALUES(?,?,?)',('morning',1,'RAW_HISTORY_NOT_EXPORTED'))
  c.executemany('INSERT INTO history(name,ts,summary) VALUES(?,?,?)',[('Morning',1,'other'),('morning',2,'RAW_HISTORY_NOT_EXPORTED')]); c.commit();c.close()
 def refuse(self, action):
  before=self.db.read_bytes() if self.db.exists() else None
  with self.assertRaises(mod.MemoryControlError): action()
  if before is not None: self.assertEqual(self.db.read_bytes(),before)
  self.assertFalse(self.out.exists())
 def export(self,kind='legacy',name='Morning',**kw):
  return mod.export_preference(self.db,kind,name,self.out,confirm_private_export=True,**kw)
 def delete(self):return mod.forget_legacy(self.db,'Morning','r1',stop_id='s1',confirm_delete=True)
 def test_collation(self):
  self.make('COLLATE NOCASE'); self.refuse(self.delete)
  with closing(sqlite3.connect(self.db)) as db:
   self.assertEqual(db.execute('SELECT name FROM obs').fetchall(),[('morning',)])
 def test_exact(self):
  self.make(); self.delete()
  with closing(sqlite3.connect(self.db)) as c:
   self.assertEqual(c.execute('SELECT name FROM journeys').fetchall(),[('morning',)])
   self.assertEqual(c.execute('SELECT name FROM obs').fetchall(),[('morning',)])
   self.assertEqual(c.execute('SELECT name FROM history').fetchall(),[('morning',)])
 def test_duplicate(self):
  c=sqlite3.connect(self.db); c.executescript('CREATE TABLE commutes(name TEXT,mode TEXT NOT NULL,origin_id TEXT NOT NULL,destination_id TEXT NOT NULL,depart_time TEXT,arrive_by TEXT,max_transfers INTEGER NOT NULL);INSERT INTO commutes VALUES("Morning","bus","a","b","08:00","09:00",0),("Morning","bus","x","y","07:00","09:00",0);');c.commit();c.close()
  self.refuse(lambda:self.export('commute'))
 def test_failed_write(self):
  self.make(); orig=mod.os.fsync
  with patch.object(mod.os,'fsync',side_effect=OSError):
   self.refuse(lambda:self.export())
  self.assertEqual(list(self.root.glob('.private-transitsense-*')),[])
 def test_concurrent_final_file_no_overwrite(self):
  self.make(); real_link=mod._publish_exclusive
  def race(a,b,**kwargs):
   Path(b).write_bytes(b'other file')
   real_link(a,b,**kwargs)
  with patch.object(mod,'_publish_exclusive',side_effect=race):
   with self.assertRaises(mod.MemoryControlError):self.export()
  self.assertEqual(self.out.read_bytes(),b'other file')
  self.assertEqual(list(self.root.glob('.private-transitsense-*')),[])
 def test_links_and_journal(self):
  self.make()
  alias=self.db.parent/'alias.db'
  try:
   alias.symlink_to(self.db)
  except OSError as exc:
   if os.name!='nt' or exc.winerror!=1314:raise
   junction=self.root/'db-alias'
   remove=directory_link(self, junction, self.db.parent)
   try:
    linked=junction/self.db.name
    self.assertEqual(linked.resolve(), self.db.resolve())
    self.refuse(lambda:mod.export_preference(linked,'legacy','Morning',self.out,confirm_private_export=True))
   finally:
    remove()
  else:
   self.refuse(lambda:mod.export_preference(alias,'legacy','Morning',self.out,confirm_private_export=True))
   alias.unlink()
  # Scope the simulated link count to the lifetime of this alias.
  with self.subTest("hardlink"):
   hardlink(self, alias, self.db)
   self.refuse(lambda:self.export())
   alias.unlink()
  with self.assertRaises(mod.MemoryControlError):mod.export_preference('//localhost/path.db','legacy','Morning',self.out,confirm_private_export=True)
  c=sqlite3.connect(self.db); c.execute("BEGIN IMMEDIATE");c.execute("UPDATE journeys SET route_id='new' WHERE name='Morning'")
  self.refuse(lambda:self.export())
  c.rollback();c.close()
  self.export();self.assertNotIn('RAW_HISTORY_NOT_EXPORTED',self.out.read_text())
 def test_existing_output(self):
  self.make();self.out.write_bytes(b'untouched')
  with self.assertRaises(mod.MemoryControlError):self.export()
  self.assertEqual(self.out.read_bytes(),b'untouched')
class FormatAndRollbackReview(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.db=self.root/'db'/'memory.db';self.db.parent.mkdir();self.out=self.root/'out.json'
 def tearDown(self):self.tmp.cleanup()
 def test_four_profile_exports(self):
  c=memory.connect(self.db);memory.save(c,'Morning','r1','s1');c.close()
  saved1=commutes.save_commute(self.db,'Morning','bus','s1','s2','08:00','09:00',0)
  saved2=point_commutes.save_point_commute(self.db,'Morning',{'lat':17.41,'lon':78.48,'name':'origin'},{'lat':17.42,'lon':78.49,'name':'dest'},'08:00','09:00',network='bus_only')
  saved3=auto_commutes.save(self.db,'Morning','s1','s2','08:00','09:00')
  before=self.db.read_bytes()
  for k,expected in [('legacy',{'name':'Morning','route_id':'r1','stop_id':'s1'}),('commute',saved1),('point',saved2),('auto',saved3)]:
   revision=expected.get('revision')
   reply=mod.export_preference(self.db,k,'Morning',self.out,revision=revision,confirm_private_export=True)
   self.assertEqual(reply,{'status':'exported','kind':k,'private':True})
   self.assertEqual(json.loads(self.out.read_bytes())['preference'],expected)
   self.assertEqual(self.db.read_bytes(),before);self.out.unlink()
  with self.assertRaises(mod.MemoryControlError): mod.export_preference(self.db,'auto','Morning',self.out,revision='a'*32,confirm_private_export=True)
  self.assertFalse(self.out.exists())
  self.assertEqual(self.db.read_bytes(),before)
  mod.forget_legacy(self.db,'Morning','r1',stop_id='s1',confirm_delete=True)
  self.assertEqual(commutes.get_commute(self.db,'Morning'),saved1)
  self.assertEqual(point_commutes.get_point_commute(self.db,'Morning'),saved2)
  self.assertEqual(auto_commutes.get(self.db,'Morning'),saved3)
 def test_trigger_and_fk_refusal(self):
  for sql in ['CREATE TRIGGER malicious AFTER DELETE ON journeys BEGIN DELETE FROM history; END;','CREATE TABLE foreign_ref(journey TEXT REFERENCES journeys(name) ON DELETE CASCADE);']:
   c=memory.connect(self.db);memory.save(c,'Morning','r1','s1'); c.executescript(sql); c.close()
   before=self.db.read_bytes()
   with self.assertRaises(mod.MemoryControlError):mod.forget_legacy(self.db,'Morning','r1',stop_id='s1',confirm_delete=True)
   self.assertEqual(self.db.read_bytes(),before);self.db.unlink()
 def test_scope_mismatch_and_rollback(self):
  c=memory.connect(self.db);memory.save(c,'Morning','r1','s1');c.close()
  before=self.db.read_bytes()
  with self.assertRaises(mod.MemoryControlError):mod.forget_legacy(self.db,'Morning','r2',stop_id='s1',confirm_delete=True)
  self.assertEqual(self.db.read_bytes(),before)
  real=mod._db_signature
  def race(p):
   r=real(p)
   # Last identity check occurs only after journal exists (the transaction already deleted).
   if Path(str(p)+'-journal').exists():return (r[0],r[1]+1,*r[2:])
   return r
  with patch.object(mod,'_db_signature',side_effect=race):
   with self.assertRaises(mod.MemoryControlError):mod.forget_legacy(self.db,'Morning','r1',stop_id='s1',confirm_delete=True)
  self.assertEqual(self.db.read_bytes(),before)
