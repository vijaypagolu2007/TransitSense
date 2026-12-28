import copy,json,math,unittest
from transitsense import walking
from transitsense.walk_to_stops_policy import validate_path

def fixture():
    point={'lat':17.4,'lon':78.5,'name':'PRIVATE-POINT'};stop={'lat':17.4,'lon':78.5012,'stop_id':'PRIVATE-STOP'}
    path=[{'lat':17.4,'lon':78.5001,'node_id':'PRIVATE-NODE'},{'lat':17.4,'lon':78.5006},{'lat':17.4,'lon':78.5011}]
    xy=lambda p:(p['lat'],p['lon'])
    d=sum(walking.distance_m(xy(a),xy(b)) for a,b in zip(path,path[1:]));a=walking.distance_m(xy(point),xy(path[0]));b=walking.distance_m(xy(path[-1]),xy(stop))
    raw={'type':'osm_pedestrian_path','path':path,'distance_m':round(d),'estimated_seconds':math.ceil((d+a+b)/walking.WALK_MPS),'origin_snap_m':round(a),'destination_snap_m':round(b),'evidence':{'source':walking.SOURCE,'snapshot':walking.SNAPSHOT,'sha256':walking.SOURCE_SHA256,'attribution':walking.ATTRIBUTION,'license_url':walking.LICENSE_URL,'walking_speed_mps':walking.WALK_MPS,'private':'PRIVATE'} ,'note':'PRIVATE-RAW'}
    return raw,point,stop
class WalkPolicyTests(unittest.TestCase):
    def test_valid_allowlist_and_mapped_only_time(self):
        raw,p,s=fixture();before=copy.deepcopy(raw);out=validate_path(raw,p,s,walking.SOURCE_SHA256)
        self.assertIsNotNone(out);self.assertEqual(raw,before);self.assertEqual(out['mapped_distance_m'],raw['distance_m']);self.assertEqual(out['mapped_walk_seconds'],math.ceil(raw['distance_m']/walking.WALK_MPS));self.assertLess(out['mapped_walk_seconds'],raw['estimated_seconds']);self.assertNotIn('PRIVATE',json.dumps(out));self.assertEqual(set(out['evidence']),{'source','snapshot','sha256','attribution','license_url'});self.assertEqual(set(out['path'][0]),{'lat','lon'})
    def test_distance_gap_and_time_fail_closed(self):
        for mutate in (lambda r:r.update(origin_snap_m=r['origin_snap_m']+1),lambda r:r.update(destination_snap_m=0),lambda r:r.update(distance_m=r['distance_m']-2),lambda r:r.update(distance_m=r['distance_m']+10),lambda r:r.update(estimated_seconds=r['estimated_seconds']+2),lambda r:r.update(estimated_seconds=True),lambda r:r.update(distance_m=1800),lambda r:r.update(origin_snap_m=31),lambda r:r['path'].reverse()):
            raw,p,s=fixture();mutate(raw);self.assertIsNone(validate_path(raw,p,s,walking.SOURCE_SHA256))
    def test_geometry_bounds_and_same_node(self):
        for mutate in (lambda r:r['path'][0].update(lat=True),lambda r:r['path'][0].update(lon=float('nan')),lambda r:r['path'][1].update(lon=99),lambda r:r.update(path=r['path'][:1]),lambda r:r['path'].insert(1,copy.deepcopy(r['path'][0])),lambda r:r.update(path=r['path']*1400)):
            raw,p,s=fixture();mutate(raw);self.assertIsNone(validate_path(raw,p,s,walking.SOURCE_SHA256))
    def test_source_mismatch_and_refresh_provenance(self):
        for mutate in (lambda r:r['evidence'].update(sha256='b'*64),lambda r:r['evidence'].update(snapshot='2026-01-01'),lambda r:r['evidence'].update(source='https://wrong.invalid'),lambda r:r['evidence'].update(license_url='https://wrong.invalid'),lambda r:r['evidence'].update(walking_speed_mps=2.0)):
            raw,p,s=fixture();mutate(raw);self.assertIsNone(validate_path(raw,p,s,walking.SOURCE_SHA256))
        raw,p,s=fixture();digest='b'*64;raw['evidence'].update(sha256=digest,snapshot='2026-12-26T00:00:00Z',snapshot_basis='server_last_modified',retrieved_at='2026-12-26T01:00:00Z')
        self.assertIsNotNone(validate_path(raw,p,s,digest));raw['evidence']['retrieved_at']='2026-12-25T00:00:00Z';self.assertIsNone(validate_path(raw,p,s,digest))
if __name__=='__main__':unittest.main()
