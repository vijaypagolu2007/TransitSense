"""Independent v1.5 explicit public access workflow QA on fictional indexed data."""
from contextlib import contextmanager, closing
from pathlib import Path
from unittest.mock import patch
import json
import sqlite3
import unittest

from test_v12_point_qa import service_fixture, AT
from test_v11_walk_multimodal import point
from transitsense import map_geometry
from transitsense.walking import WalkingGraph

LANDMARKS={
 'Fixture West Hall':{'name':'Fixture West Hall','kind':'university','coordinate_basis':'source_point','source':'OpenStreetMap','source_date':'2026-12-25',**point(0,-1)},
 'Fixture East Hall':{'name':'Fixture East Hall','kind':'park','coordinate_basis':'representative_point','source':'OpenStreetMap','source_date':'2026-12-25',**point(42,-1)},
 'Fixture Far Hall':{'name':'Fixture Far Hall','kind':'park','coordinate_basis':'representative_point','source':'OpenStreetMap','source_date':'2026-12-25',**point(0,20)},
}

def exact_landmark(p):return {k:p[k] for k in ('name','kind','lat','lon','coordinate_basis')}
def plan_point(p):return {k:p[k] for k in ('name','lat','lon')}

def fixture_places(q,limit=10):
    return [dict(v) for k,v in LANDMARKS.items() if q.casefold() in k.casefold()][:limit]

@contextmanager
def access_fixture():
    with service_fixture(cancel=False) as (svc,f,calls,_):
        with patch('transitsense.places.search_places',side_effect=fixture_places):
            yield svc,f,calls

def suggestions(svc,landmark,side,radius=400,**extra):
    return svc.dispatch('access-points',{'landmark':exact_landmark(landmark),'side':side,'radius_m':radius,**extra})

def plan(svc,origin,destination,network='bus_only'):
    return svc.dispatch('multimodal',{'origin':plan_point(origin),'destination':plan_point(destination),'depart_at':AT,'arrive_by':'09:15','network':network,'live':False})

def verify_path(conn,path):
    """Independently identify actual directed graph node identities."""
    previous=None
    for p in path:
        ids={id for (id,) in conn.execute('SELECT id FROM nodes WHERE snap IN(0,1) AND lat=? AND lon=?',(p['lat'],p['lon']))}
        assert ids,p
        if previous is None:previous=ids;continue
        reached={b for a in previous for b in ids if conn.execute('SELECT 1 FROM edges WHERE src=? AND dst=?',(a,b)).fetchone()}
        assert reached,('invented edge',p)
        previous=reached

class ExplicitPublicAccessQA(unittest.TestCase):
    def test_original_unroutable_selection_is_transient_and_exact_choice_works(self):
        with access_fixture() as (svc,f,calls):
            origin=LANDMARKS['Fixture West Hall'];dest=LANDMARKS['Fixture East Hall']
            before=plan(svc,origin,dest);self.assertEqual(before['status'],'no_route',before)
            self.assertEqual(before['journeys'],[]);self.assertFalse(svc.memory_db.exists())
            choices={}
            graph=WalkingGraph(f.root/'walk')
            conn=sqlite3.connect((f.root/'walk'/'walk.sqlite3').resolve().as_uri()+'?mode=ro',uri=True)
            self.addCleanup(conn.close)
            bus=sqlite3.connect((f.root/'bus.sqlite3').resolve().as_uri()+'?mode=ro',uri=True)
            self.addCleanup(bus.close)
            for side,landmark in [('origin',origin),('destination',dest)]:
                reply=suggestions(svc,landmark,side)
                self.assertEqual(reply['status'],'ok',reply)
                self.assertTrue(reply['candidates'],reply)
                self.assertEqual(calls,[]);self.assertFalse(svc.memory_db.exists())
                # Asking for suggestions does not auto-substitute the place.
                after=plan(svc,origin,dest)
                self.assertEqual(after['status'],'no_route',after)
                self.assertEqual(reply['candidates'],suggestions(svc,landmark,side)['candidates'])
                chosen=reply['candidates'][0]
                self.assertNotEqual((chosen['lat'],chosen['lon']),(landmark['lat'],landmark['lon']))
                self.assertLessEqual(chosen['straight_line_m'],400)
                exact=bus.execute('SELECT name,lat,lon FROM stops WHERE stop_id=?',(chosen['stop_id'],)).fetchone()
                self.assertEqual(exact,(chosen['stop_name'],chosen['stop_lat'],chosen['stop_lon']))
                start,end=(chosen,{'lat':exact[1],'lon':exact[2]}) if side=='origin' else ({'lat':exact[1],'lon':exact[2]},chosen)
                verified=graph.route(start,end,max_distance_m=1800,max_snap_m=30)
                self.assertIsNotNone(verified,chosen)
                verify_path(conn,verified['path'])
                self.assertNotIn((landmark['lat'],landmark['lon']),[(p['lat'],p['lon']) for p in verified['path']])
                if 'proof_path' in chosen:self.assertEqual(chosen['proof_path'],verified['path'])
                choices[side]=chosen
            result=plan(svc,choices['origin'],choices['destination'])
            self.assertEqual(result['status'],'ok',result)
            self.assertTrue(result['journeys'])
            self.assertEqual(result['coverage']['network_scope'],'bus_only')
            self.assertTrue(all(j['mode']=='bus' and all(l['mode']=='bus' for l in j['legs']) for j in result['journeys']))
            for journey in result['journeys']:
                for walk in journey['walks']:
                    verify_path(conn,walk['path'])
                    self.assertNotIn((origin['lat'],origin['lon']),[(p['lat'],p['lon']) for p in walk['path']])
                    self.assertNotIn((dest['lat'],dest['lon']),[(p['lat'],p['lon']) for p in walk['path']])
            self.assertIsNotNone(result['decision']['recommended_index'])
            self.assertEqual(calls,[]);self.assertFalse(svc.memory_db.exists())

    def test_wrong_landmark_rejected_and_far_identical_query_unavailable(self):
        with access_fixture() as (svc,f,calls):
            p=LANDMARKS['Fixture West Hall']
            for altered in ({**p,'lat':p['lat']+.00001},{**p,'kind':'museum'},{**p,'name':'Unknown place'}):
                r=suggestions(svc,altered,'origin')
                self.assertEqual(r['status'],'invalid_request',r)
            r=suggestions(svc,p,'origin',radius=999)
            self.assertEqual(r['status'],'invalid_request',r)
            r=suggestions(svc,LANDMARKS['Fixture Far Hall'],'origin',radius=800)
            self.assertIn(r['status'],('no_candidates','ok'),r)
            self.assertEqual(r['candidates'],[])
            self.assertEqual(calls,[]);self.assertFalse(svc.memory_db.exists())

    def test_bus_only_does_not_require_metro_index(self):
        with access_fixture() as (svc,f,calls):
            # The read-only metro database remains on disk for fixture
            # cleanup; force its opening to fail and independently prove
            # bus-only mode never attempts that operation.
            original=svc._index
            modes=[]
            def index(mode):
                modes.append(mode)
                if mode=='metro':raise AssertionError('Unexpected metro access in bus-only')
                return original(mode)
            with patch.object(svc,'_index',side_effect=index):
                r=plan(svc,{'name':'Origin',**f.origin},{'name':'Destination',**f.destination})
            self.assertEqual(r['status'],'ok',r)
            self.assertTrue(r['journeys'])
            self.assertEqual(set(modes),{'bus'})
            self.assertTrue(all(l['mode']=='bus' for j in r['journeys'] for l in j['legs']))
            self.assertEqual(calls,[]);self.assertFalse(svc.memory_db.exists())

if __name__=='__main__':unittest.main()
