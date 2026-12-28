"""Opt-in landmark candidate screening: strict source, no hidden relocation."""
from contextlib import closing
from copy import deepcopy
import math,os,sqlite3,unittest
from unittest.mock import patch
import test_v15_access_security as f
from transitsense import access_points as ap,walking


class AccessScreeningTests(unittest.TestCase):
    def setUp(self):
        self.base=f.AccessSecurityTests();self.base.setUp();self.addCleanup(self.base.doCleanups)
        self.svc=self.base.svc

    def query(self,**kwargs):return self.base.query(**kwargs)

    def decoys(self,kind='ineligible'):
        with closing(sqlite3.connect(self.base.root/'bus.sqlite3')) as conn:
            for j,anchor in enumerate((f.A,f.B)):
                for i in range(6):
                    sid=f'X{j}{i}';lat,lon=anchor
                    if kind=='unsnappable':lon-=.00038 # ~40m from canonical graph
                    conn.execute('INSERT INTO stops VALUES (?,?,?,?,?,?)',(sid,sid,lat,lon,None,0))
                    conn.execute('INSERT INTO trips VALUES (?,?,?,?,?)',(sid,'R','S','Far Stop',0))
                    conn.executemany('INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)',[
                        (sid,1,sid,29000,29000,1,1 if kind=='ineligible' else 0,0),
                        (sid,2,'far',30000,30000,1,0,0)])
            conn.commit()

    def check_candidates(self,r):
        self.assertEqual(r['status'],'ok',r)
        self.assertTrue(r['candidates']);self.assertEqual(r['landmark'],f.LANDMARK)
        with closing(sqlite3.connect(self.base.walk/'walk.sqlite3')) as graph:
            for c in r['candidates']:
                self.assertEqual(c['stop_id'],'platform');self.assertEqual(c['candidate_snap_m'],0)
                self.assertLessEqual(c['stop_snap_m'],30)
                coords=[(p['lat'],p['lon']) for p in c['proof_path']]
                self.assertEqual(coords[0],(c['lat'],c['lon']));self.assertEqual(coords[-1],f.C)
                self.assertNotIn((f.LANDMARK['lat'],f.LANDMARK['lon']),coords)
                for a,b in zip(coords,coords[1:]):
                    self.assertTrue(graph.execute('SELECT 1 FROM edges JOIN nodes a ON a.id=src JOIN nodes b ON b.id=dst WHERE a.lat=? AND a.lon=? AND b.lat=? AND b.lon=?',(*a,*b)).fetchone())
        cov=r['coverage'];self.assertLessEqual(cov['path_checks'],36);self.assertLessEqual(cov['stop_snap_checks'],72)
        self.assertLessEqual(cov['candidate_checks'],24);self.assertLessEqual(cov['independent_directed_proof_checks'],cov['path_checks'])
        self.base.assert_no_side_effects()

    def test_seventh_directional_stop_not_starved(self):
        self.decoys()
        old=self.query();self.assertFalse(old['candidates']);self.assertNotIn('eligible_screening',old['coverage'])
        self.check_candidates(self.query(eligible_screening=True))

    def test_unsnappable_nearest_stops_not_starved(self):
        self.decoys('unsnappable')
        old=self.query();self.assertFalse(old['candidates'])
        self.check_candidates(self.query(eligible_screening=True))

    def test_false_default_and_invalid_bool(self):
        old=self.query();new=self.query(eligible_screening=False)
        self.assertEqual(old['candidates'],new['candidates']);self.assertNotIn('eligible_screening',new['coverage'])
        for bad in (1,0,'true',None,{}):
            self.assertEqual(self.query(eligible_screening=bad)['status'],'invalid_request')

    def test_wrong_direction_never_inferred(self):
        r=self.query(eligible_screening=True,side='destination')
        self.assertEqual(r['status'],'ok');self.assertTrue(r['candidates'])
        for c in r['candidates']:
            self.assertEqual((c['lat'],c['lon']),f.D)
            self.assertEqual([(p['lat'],p['lon']) for p in c['proof_path']],[f.C,f.D])

    def test_fabricated_direct_edge_rejected(self):
        def fake(graph,a,b,**kwargs):
            if (a['lat'],a['lon'])!=f.A or (b['lat'],b['lon'])!=f.C:return None
            metres=walking.distance_m(f.A,f.C)
            return {'type':'osm_pedestrian_path','path':[dict(zip(('lat','lon'),f.A)),dict(zip(('lat','lon'),f.C))],
                    'distance_m':round(metres),'origin_snap_m':0,'destination_snap_m':0,'estimated_seconds':math.ceil(metres/walking.WALK_MPS),
                    'evidence':dict(walking._base_metadata(),walking_speed_mps=walking.WALK_MPS)}
        with patch.object(walking.WalkingGraph,'route',fake):
            r=self.query(eligible_screening=True)
        self.assertFalse(r['candidates']);self.assertGreater(r['coverage']['independent_directed_proof_checks'],0)

    def test_changed_source_discards_result(self):
        orig=ap.suggest_access_points
        def changed(*args,**kw):
            result=orig(*args,**kw);path=self.base.walk/'walk.sqlite3';st=path.stat();os.utime(path,ns=(st.st_atime_ns,st.st_mtime_ns+1_000_000));return result
        with patch.object(ap,'suggest_access_points',side_effect=changed):
            r=self.query(eligible_screening=True)
        self.assertEqual(r['status'],'unavailable');self.assertFalse(r.get('candidates'))
