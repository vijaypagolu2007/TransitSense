"""Scoped v17 local point memory; no provider/model requests."""
from contextlib import closing
import copy, sqlite3, tempfile, unittest
from pathlib import Path
from transitsense import point_commutes as pc
from transitsense.walking import distance_m
ORIGIN={'lat':17.41,'lon':78.44,'name':'Mapped point'}
DEST={'lat':17.45,'lon':78.49,'name':'Destination'}
LAND={'name':'Public Garden','kind':'garden','lat':17.4109,'lon':78.44,'coordinate_basis':'representative_point'}
GAP=round(distance_m((LAND['lat'],LAND['lon']),(ORIGIN['lat'],ORIGIN['lon'])))
ACCESS={'origin':{'landmark':LAND,'gap_m':GAP}}
REV='f'*32

def legacy_summary():
    return {'decision_state':'schedule_only','recommendation':'bus','route_ids':['A'],'modes':['bus'],'deadline_status':'not_requested','feed_sha256':{'bus':'a'*64,'metro':'c'*64},'walk_graph_sha256':'b'*64,'scope_key':'d'*64}

def bus_summary(**changes):
    x={'decision_state':'route_observed','recommendation':'bus','route_ids':['A','B'],'modes':['bus','bus'],'deadline_status':'within_schedule_only','feed_sha256':{'bus':'a'*64},'walk_graph_sha256':'b'*64,'scope_key':'d'*64,'network':'bus_only','bus_transfers':1,'candidate_scope_key':'e'*64,'search_truncated':False,'evidence_statuses':['route_observed'],'counts':{'matched_buses':1},'source_timestamps':{'vehicle_positions':1000}}
    x.update(changes);return x

class ScopedMemoryTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.db=Path(t.name)/'memory.sqlite3'
    def save(self, **changes):
        args={'origin':ORIGIN,'destination':DEST,'depart_time':'08:00','arrive_by':'09:00','network':'bus_only','bus_transfers':1,'access_points':copy.deepcopy(ACCESS)}
        args.update(changes);return pc.save_point_commute(self.db,'college',**args)
    def cols(self):
        with closing(sqlite3.connect(self.db)) as c, c:return {row[1] for row in c.execute('PRAGMA table_info(point_commutes)')}
    def test_legacy_point_schema_reads_do_not_migrate_and_save_retains_history(self):
        with closing(sqlite3.connect(self.db)) as c, c:
            c.executescript('''CREATE TABLE point_commutes(name TEXT PRIMARY KEY,mode TEXT NOT NULL,origin_lat REAL NOT NULL,origin_lon REAL NOT NULL,origin_name TEXT,destination_lat REAL NOT NULL,destination_lon REAL NOT NULL,destination_name TEXT,depart_time TEXT,arrive_by TEXT,revision TEXT NOT NULL); CREATE TABLE point_commute_history(name TEXT NOT NULL REFERENCES point_commutes(name) ON DELETE CASCADE,checked_at INTEGER NOT NULL,summary TEXT NOT NULL,recommendation_signature TEXT NOT NULL,PRIMARY KEY(name,checked_at));''')
            c.execute('INSERT INTO point_commutes VALUES (?,?,?,?,?,?,?,?,?,?,?)',('college','multimodal',ORIGIN['lat'],ORIGIN['lon'],ORIGIN['name'],DEST['lat'],DEST['lon'],DEST['name'],'08:00','09:00',REV))
        self.assertTrue(pc.record_point_observation(self.db,'college',legacy_summary(),1010,REV)['recorded'])
        before=self.db.read_bytes();old=pc.get_point_commute(self.db,'college')
        self.assertNotIn('network',old);self.assertNotIn('bus_transfers',old);self.assertNotIn('access_points',old)
        h=pc.history_point_observations(self.db,'college');self.assertEqual(len(h),1)
        self.assertEqual(pc.list_point_commutes(self.db),[old]);self.assertEqual(self.db.read_bytes(),before)
        self.assertNotIn('network',self.cols())
        self.assertEqual(self.save(network=None,bus_transfers=0,access_points=None),old)
        self.assertTrue({'network','bus_transfers','access_points'}<=self.cols())
        self.assertEqual(pc.history_point_observations(self.db,'college'),h)
    def test_scoped_access_canonical_revision_and_readonly(self):
        p=self.save();self.assertEqual(p['network'],'bus_only');self.assertEqual(p['bus_transfers'],1)
        self.assertEqual(p['access_points'],ACCESS)
        self.assertEqual(p['origin'],ORIGIN);self.assertEqual(p['destination'],DEST)
        self.assertEqual(self.save(access_points={'origin':{'gap_m':GAP,'landmark':dict(reversed(list(LAND.items())))}}),p)
        before=self.db.read_bytes();self.assertEqual(pc.get_point_commute(self.db,'college'),p);self.assertEqual(pc.list_point_commutes(self.db),[p]);self.assertEqual(self.db.read_bytes(),before)
        self.assertTrue(pc.record_point_observation(self.db,'college',bus_summary(),1010,p['revision'])['recorded'])
        changed=self.save(access_points={'origin':{'gap_m':GAP,'landmark':{**LAND,'name':'Renamed Public Garden'}}})
        self.assertNotEqual(changed['revision'],p['revision']);self.assertEqual(pc.history_point_observations(self.db,'college'),[])
        self.assertFalse(pc.record_point_observation(self.db,'college',bus_summary(),1020,p['revision'])['recorded'])
        self.assertFalse(pc.forget_point_commute(self.db,'college',p['revision']))
        legacy=self.save(network=None,bus_transfers=0,access_points=None)
        self.assertNotIn('network',legacy);self.assertNotEqual(legacy['revision'],changed['revision'])
    def test_invalid_scope_before_database_write(self):
        invalid=[{'network':None},{'network':'metro'},{'bus_transfers':True},{'bus_transfers':2},{'access_points':[]},
                 {'access_points':{'other':ACCESS['origin']}},{'access_points':{'origin':{**ACCESS['origin'],'path':[ORIGIN]}}},
                 {'access_points':{'origin':{'landmark':{**LAND,'node_id':'private'},'gap_m':GAP}}},
                 {'access_points':{'origin':{'landmark':LAND,'gap_m':GAP+1}}},
                 {'access_points':{'origin':{'landmark':LAND,'gap_m':True}}},
                 {'access_points':{'origin':{'landmark':{**LAND,'lat':17.43},'gap_m':800}}},
                 {'access_points':{'origin':{'landmark':{**LAND,'kind':'private_home'},'gap_m':GAP}}},
                 {'access_points':{'origin':{'landmark':{**LAND,'coordinate_basis':'entrance'},'gap_m':GAP}}}]
        for case in invalid:
            with self.subTest(case=case),self.assertRaises(ValueError):self.save(**case)
            self.assertFalse(self.db.exists())
    def test_new_summary_requires_scope_revision_and_allowlist(self):
        p=self.save();before=self.db.read_bytes()
        self.assertFalse(pc.record_point_observation(self.db,'college',bus_summary(),1010)['recorded'])
        self.assertFalse(pc.record_point_observation(self.db,'college',legacy_summary(),1010,p['revision'])['recorded'])
        self.assertFalse(pc.record_point_observation(self.db,'college',bus_summary(bus_transfers=0,route_ids=['A'],modes=['bus']),1010,p['revision'])['recorded'])
        self.assertEqual(self.db.read_bytes(),before)
        for malformed in [bus_summary(bus_transfers=0),bus_summary(search_truncated=1),bus_summary(candidate_scope_key='bad'),bus_summary(feed_sha256={'bus':'a'*64,'metro':'c'*64}),bus_summary(source_timestamps={'service_alerts':1000}),bus_summary(recommendation='mixed',modes=['bus','metro']),bus_summary(decision_state='metro_advisory_observed')]:
            with self.subTest(malformed=malformed),self.assertRaises(ValueError):pc.sanitize_point_summary(malformed,1010)
        no_key=bus_summary();del no_key['candidate_scope_key']
        with self.assertRaises(ValueError):pc.sanitize_point_summary(no_key,1010)
        hostile=bus_summary(access_points=ACCESS,route_geometry=[ORIGIN],vehicle_id='PRIVATE-ID',trip_id='PRIVATE-TRIP',path=[ORIGIN],historical_eta='PRIVATE-ETA')
        self.assertTrue(pc.record_point_observation(self.db,'college',hostile,1010,p['revision'])['recorded'])
        h=pc.history_point_observations(self.db,'college')[0]['summary'];self.assertEqual(h['modes'],['bus','bus'])
        self.assertEqual(h['candidate_scope_key'],'e'*64);self.assertIs(h['search_truncated'],False)
        with closing(sqlite3.connect(self.db)) as c, c:stored=c.execute('SELECT summary FROM point_commute_history').fetchone()[0]
        for forbidden in ('PRIVATE-ID','PRIVATE-TRIP','PRIVATE-ETA','access_points','route_geometry','Public Garden','17.41','historical_eta'):
            self.assertNotIn(forbidden,stored)
    def test_transfer_setting_and_candidate_scope_changes(self):
        p=self.save(access_points=None)
        self.assertEqual(p['access_points'],{})
        first=pc.record_point_observation(self.db,'college',bus_summary(),1010,p['revision']);self.assertTrue(first['recorded'])
        second=pc.record_point_observation(self.db,'college',bus_summary(source_timestamps={'vehicle_positions':1001}),1011,p['revision']);self.assertTrue(second['recorded']);self.assertFalse(second['changed'])
        third=pc.record_point_observation(self.db,'college',bus_summary(candidate_scope_key='f'*64,search_truncated=True),1012,p['revision']);self.assertTrue(third['scope_changed'])
        changed=self.save(bus_transfers=0,access_points=None);self.assertNotEqual(changed['revision'],p['revision']);self.assertEqual(pc.history_point_observations(self.db,'college'),[])
        self.assertTrue(pc.record_point_observation(self.db,'college',bus_summary(bus_transfers=0,modes=['bus'],route_ids=['A']),1020,changed['revision'])['recorded'])

if __name__=='__main__':unittest.main()
