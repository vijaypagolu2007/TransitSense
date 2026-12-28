"""Final local memory namespace, historical privacy and race regressions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from tempfile import TemporaryDirectory
import json,sqlite3,unittest
from transitsense import auto_commutes as auto,commutes,point_commutes,memory
from test_auto_commutes import observation,NOW

class MemoryQualityTests(unittest.TestCase):
    def setUp(self):
        d=TemporaryDirectory();self.addCleanup(d.cleanup);self.db=Path(d.name)/'memory.sqlite3'

    def legacy(self,name='college'):
        return commutes.save_commute(self.db,name,'bus','O','D','14:00','15:15',0)

    def report(self,stamp=1000):return {'status':'route_observed','matched_buses':2,'feed_timestamp':stamp,'static_route_id':'R280','static_feed_version':'fixture'}

    def test_unrelated_existing_database_no_read_or_absent_write_migration(self):
        with closing(memory.connect(self.db)) as cx:memory.save(cx,'v01','LEGACY')
        before=self.db.read_bytes()
        self.assertIsNone(commutes.get_commute(self.db,'missing'));self.assertEqual(commutes.list_commutes(self.db),[])
        self.assertIsNone(commutes.get_commute_observation(self.db,'missing'))
        self.assertFalse(commutes.forget_commute(self.db,'missing'))
        self.assertFalse(commutes.record_commute_observation(self.db,'missing',self.report(),1010)['changed'])
        self.assertIsNone(point_commutes.get_point_commute(self.db,'missing'));self.assertEqual(point_commutes.list_point_commutes(self.db),[])
        self.assertEqual(point_commutes.history_point_observations(self.db,'missing'),[])
        self.assertIsNone(auto.get(self.db,'missing'));self.assertEqual(auto.list_profiles(self.db),[])
        self.assertEqual(auto.history(self.db,'missing','e'*32),[])
        self.assertEqual(before,self.db.read_bytes())
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual({r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")},{'journeys','obs','history'})

    def test_legacy_public_profiles_never_include_unknown_columns(self):
        original=self.legacy()
        with closing(sqlite3.connect(self.db)) as c,c:
            c.execute('ALTER TABLE commutes ADD COLUMN raw_provider TEXT')
            c.execute("UPDATE commutes SET raw_provider='PRIVATE-RAW-VEHICLE-ID'")
        self.assertEqual(commutes.get_commute(self.db,'college'),original)
        self.assertEqual(commutes.list_commutes(self.db),[original])
        with closing(sqlite3.connect(self.db)) as c,c:c.execute("UPDATE commutes SET depart_time='bad time'")
        self.assertIsNone(commutes.get_commute(self.db,'college'));self.assertEqual(commutes.list_commutes(self.db),[])

    def test_legacy_corrupt_history_never_exposed_and_next_check_replaces(self):
        self.legacy();self.assertTrue(commutes.record_commute_observation(self.db,'college',self.report(),1010)['changed'])
        valid=commutes.get_commute_observation(self.db,'college');self.assertEqual(valid['summary']['static_route_id'],'R280')
        attacks=[json.dumps({**valid['summary'],'vehicle_id':'PRIVATE-RAW','lat':17.4}),'{"status":"route_observed","matched_buses":"PRIVATE-RAW"}',
                 '{"status":"route_observed","matched_buses":2,"matched_buses":2}', '{"status":"route_observed","matched_buses":true}', 'invalid JSON']
        for payload in attacks:
            with self.subTest(payload=payload),closing(sqlite3.connect(self.db)) as c,c:c.execute('UPDATE commute_observations SET summary=?',(payload,))
            self.assertIsNone(commutes.get_commute_observation(self.db,'college'))
        self.assertTrue(commutes.record_commute_observation(self.db,'college',self.report(1030),1040)['changed'])
        safe=commutes.get_commute_observation(self.db,'college');self.assertIsNotNone(safe);self.assertNotIn('PRIVATE',json.dumps(safe))
        self.assertFalse(commutes.record_commute_observation(self.db,'college',self.report(1025),1041)['changed'])

    def test_old_point_schema_read_does_not_migrate(self):
        with closing(sqlite3.connect(self.db)) as c,c:
            c.execute('''CREATE TABLE point_commutes(name TEXT PRIMARY KEY,mode TEXT,origin_lat REAL,origin_lon REAL,origin_name TEXT,
            destination_lat REAL,destination_lon REAL,destination_name TEXT,depart_time TEXT,arrive_by TEXT,revision TEXT)''')
            c.execute('INSERT INTO point_commutes VALUES(?,?,?,?,?,?,?,?,?,?,?)',('legacy','multimodal',17.4,78.5,'A',17.41,78.51,'B','14:00','15:15','e'*32))
        before=self.db.read_bytes()
        profile=point_commutes.get_point_commute(self.db,'legacy');self.assertEqual(profile['revision'],'e'*32);self.assertNotIn('network',profile)
        self.assertEqual(point_commutes.list_point_commutes(self.db),[profile]);self.assertEqual(point_commutes.history_point_observations(self.db,'legacy'),[])
        self.assertEqual(before,self.db.read_bytes())
        with closing(sqlite3.connect(self.db)) as c:self.assertNotIn('network',{r[1] for r in c.execute('PRAGMA table_info(point_commutes)')})

    def test_auto_concurrent_edits_and_remember_cannot_cross_revision(self):
        p=auto.save(self.db,'college','O','D','14:00','15:15')
        r=p['revision'];self.assertTrue(auto.record(self.db,'college',r,observation(r))['recorded'])
        barrier=Barrier(2)
        def edit(dest):
            barrier.wait()
            try:return auto.save(self.db,'college','O',dest,'14:00','15:15',expected_revision=r)
            except ValueError:return None
        with ThreadPoolExecutor(2) as pool:results=list(pool.map(edit,['X','Y']))
        valid=[x for x in results if x is not None];self.assertEqual(len(valid),1);q=valid[0]
        self.assertEqual(auto.get(self.db,'college'),q);self.assertEqual(auto.history(self.db,'college',q['revision']),[])
        self.assertFalse(auto.record(self.db,'college',r,observation(r,NOW+1))['recorded'])
        barrier=Barrier(2)
        def remember():barrier.wait();return auto.record(self.db,'college',q['revision'],observation(q['revision'],NOW+2))
        def replace():barrier.wait();return auto.save(self.db,'college','O','Z','14:00','15:15',expected_revision=q['revision'])
        with ThreadPoolExecutor(2) as pool:
            a=pool.submit(remember);b=pool.submit(replace);a.result();latest=b.result()
        self.assertEqual(auto.history(self.db,'college',latest['revision']),[])
        with self.assertRaises(ValueError):auto.history(self.db,'college',q['revision'])

    def test_invalid_dated_scope_and_overflow_fail_closed(self):
        r='e'*32
        for s in ('2026-02-30T14:00:00+05:30','2026-12-25T14:00:00+25:00','2026-12-25T14:00:00+05:99','2026-12-25T14:00:00+05:30:90','9999-12-31T23:59:59-10:00','2026-12-25T14:00:00','not-date'):
            with self.subTest(s=s),self.assertRaises(ValueError):auto.scope_key(r,s)
        with self.assertRaises(ValueError):auto.scope_key(r,'2026-12-25T14:00:00+05:30','2026-12-27T14:00:00+05:30')
        with self.assertRaises(ValueError):auto.scope_key(r,'2026-12-25T14:00:00+05:30','2026-12-25T13:00:00+05:30')
        self.assertEqual(auto.scope_key(r,'2026-12-25T08:30Z'),auto.scope_key(r,'2026-12-25T14:00:00+05:30'))

if __name__=='__main__':unittest.main()
