"""Independent v1.8 route association vs dated trip evidence, synthetic feeds only."""
import json, unittest
from test_v16_transfer_qa import transfer_fixture,req,cancel
from test_v12_point_qa import EPOCH,snapshot
from test_map_snapshot import pos
from transitsense import evidence,map_snapshot

def observation(tag,route,*,trip=None,day=None,start=None,age=5,lat=17.4,lon=78.501):
    row=pos(tag,route,stamp=EPOCH-age,lat=lat,lon=lon)
    desc=row['vehicle']['trip']
    desc.pop('tripId',None);desc.pop('startDate',None)
    if trip is not None:desc['tripId']=trip
    if day is not None:desc['startDate']=day
    if start is not None:desc['startTime']=start
    return row

def provider_snapshot(up,*,version='bus-fixture',status_age=5,rows=None):
    rows=rows if rows is not None else [
        observation('route-only','route1',lat=17.4,lon=78.501),
        observation('wrong-trip','route2',trip='PRIVATE-WRONG-TRIP',day='20261225',lat=17.4,lon=78.520),
        observation('other','other',lat=17.401,lon=78.521),
        observation('unknown',None,lat=17.402,lon=78.522),
        observation('stale','route1',age=120,lat=17.403,lon=78.523)]
    up[map_snapshot.BUS_STATUS]={'ok':True,'feed_time':EPOCH-status_age}
    up[evidence.POSITIONS]=snapshot(rows,'bus',stamp=EPOCH-status_age)
    up[evidence.POSITIONS]['header']['feedVersion']=version

def exact_route_ids(svc,f):
    plan=svc.dispatch('multimodal',req(f,bus_transfers=1))
    assert plan['status']=='ok',plan
    return [l['route_id'] for l in plan['journeys'][0]['legs']]

def selected_snapshot(svc,routes):
    return svc.dispatch('map-snapshot',{'mode':'bus','live':True,'route_ids':routes})

class ExactRouteIntegration(unittest.TestCase):
    def test_only_supported_selected_routes_display_even_without_trip_id(self):
        with transfer_fixture() as (svc,f,calls,up):
            provider_snapshot(up)
            routes=exact_route_ids(svc,f)
            self.assertEqual(calls,[])
            r=selected_snapshot(svc,routes)
            self.assertEqual(r['status'],'fresh_observations')
            self.assertEqual(r['displayed_count'],2)
            self.assertEqual({p['route_id'] for p in r['observations']},set(routes))
            self.assertEqual(r['matched_route_count'],2)
            self.assertEqual(r['other_indexed_route_count'],1)
            self.assertEqual(r['unknown_route_count'],1)
            self.assertEqual(set(r['route_catalog']),set(routes))
            serial=json.dumps(r)
            for disallowed in ('PRIVATE-','17.401','78.521','17.402','78.522','17.403','78.523','trip_id','tripId','bearing','vehicle_id'):
                self.assertNotIn(disallowed,serial)
            self.assertIn('unverified',r['reason'])
            self.assertFalse(svc.memory_db.exists())

    def test_stale_or_mismatched_never_reintroduces_markers(self):
        for version,age,expected in [('unknown-version',5,'fresh_observations'),('bus-fixture',120,'stale_or_unavailable')]:
            with self.subTest(version=version),transfer_fixture() as (svc,f,calls,up):
                provider_snapshot(up,version=version,status_age=age)
                r=selected_snapshot(svc,exact_route_ids(svc,f))
                self.assertEqual(r['status'],expected)
                self.assertEqual(r['observations'],[])
                self.assertEqual(r['route_catalog'],{})
                self.assertNotIn('PRIVATE-',json.dumps(r))
                self.assertFalse(svc.memory_db.exists())

    def test_route_match_not_dated_trip_and_wrong_day_cancellation_ignored(self):
        with transfer_fixture() as (svc,f,calls,up):
            provider_snapshot(up)
            wrong=cancel('FIRST','route1','08:05:00')
            wrong['tripUpdate']['trip']['startDate']='20261224'
            up[evidence.UPDATES]=snapshot([wrong],'bus')
            live=svc.dispatch('multimodal',req(f,bus_transfers=1,live=True))
            self.assertEqual(live['status'],'ok',live)
            self.assertIsNotNone(live['decision']['recommended_index'])
            rows=[leg for x in live['candidate_evidence'] for leg in x['evidence']['legs']]
            self.assertTrue(rows)
            self.assertTrue(all(x['status'] not in ('provider_matched_trip','board_prediction_available','leg_prediction_available','provider_cancellation_reported') for x in rows),rows)
            self.assertTrue(all(x.get('board_prediction') is None and x.get('alight_prediction') is None for x in rows))
            self.assertNotIn('PRIVATE-',json.dumps(live))
            self.assertFalse(svc.memory_db.exists())

    def test_exact_dated_cancellation_with_no_matching_vehicle_is_adverse_not_eta(self):
        with transfer_fixture() as (svc,f,calls,up):
            provider_snapshot(up)
            up[evidence.UPDATES]=snapshot([cancel('SECOND','route2','08:25:00')],'bus')
            live=svc.dispatch('multimodal',req(f,bus_transfers=1,live=True))
            self.assertEqual(live['status'],'ok',live)
            self.assertIsNone(live['decision']['recommended_index'])
            rows=[leg for x in live['candidate_evidence'] for leg in x['evidence']['legs']]
            canceled=[x for x in rows if x['status']=='provider_cancellation_reported']
            self.assertEqual(len(canceled),1)
            self.assertEqual(canceled[0]['route_id'],'route2')
            self.assertIsNone(canceled[0]['board_prediction'])
            self.assertIsNone(canceled[0]['alight_prediction'])
            self.assertNotIn('PRIVATE-',json.dumps(live))
            self.assertFalse(svc.memory_db.exists())

if __name__=='__main__':unittest.main()
