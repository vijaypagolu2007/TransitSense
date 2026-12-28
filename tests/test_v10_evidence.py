"""Independent v1.0 evidence QA fixtures: no provider, API key or personal data."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import csv
import io
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from transitsense import gtfs, map_geometry
from transitsense.console import ConsoleService
from test_agent import FILES

IST=timezone(timedelta(hours=5,minutes=30))
NOW=datetime(2026,12,25,8,0,tzinfo=IST)

# Every point is synthetic and labeled as such. A genuine source shape should
# preserve the bends between selected stops, not draw stop-to-stop diagonals.
CURVED=[
    (17.4,78.5),
    (17.4,78.51),
    (17.41,78.52),
    (17.42,78.52),
    (17.42,78.526),
    (17.425,78.526),
    (17.425,78.53),
    (17.43,78.53),
]

def _csv(rows):
    output=io.StringIO()
    csv.writer(output,lineterminator='\n').writerows(rows)
    return output.getvalue()

def archive_with_shape(path, points=CURVED, *, shape_id='curve-T', shape_trip='T', extra=None):
    files=dict(FILES)
    trips=list(csv.reader(io.StringIO(files['trips.txt'])))
    trips[0].append('shape_id')
    for row in trips[1:]:
        row.append(shape_id if row[0]==shape_trip else '')
    files['trips.txt']=_csv(trips)
    files['shapes.txt']=_csv([['shape_id','shape_pt_lat','shape_pt_lon','shape_pt_sequence']]
        +[[shape_id,lat,lon,i+1] for i,(lat,lon) in enumerate(points)])
    if extra:files.update(extra)
    with ZipFile(path,'w') as archive:
        for name,data in files.items():archive.writestr(name,data)
    return path

def leg_for(trip='T',route='R',begin=2,end=3,origin='beta',destination='gamma'):
    return {'trip_id':trip,'route_id':route,'from_sequence':begin,'to_sequence':end,
        'from_stop_id':origin,'to_stop_id':destination}

class V10ShapeEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.index=self.root/'index';self.index.mkdir()
        self.shapes=self.root/'shapes';self.shapes.mkdir()
        self.mem=self.root/'memory.sqlite3'

    def build(self, points=CURVED, *, shape_trip='T', extra=None):
        from transitsense.shape_geometry import build_shape_index
        arc=archive_with_shape(self.root/'exact.zip',points,shape_trip=shape_trip,extra=extra)
        gtfs.build_index('bus',self.index/'bus.sqlite3',arc)
        build_shape_index('bus',self.index,self.shapes,arc)
        return arc

    def geometry(self, leg=None, shapes=None):
        from transitsense.shape_geometry import load_shape_geometry
        leg=leg or leg_for()
        with closing(gtfs.open_index(self.index/'bus.sqlite3')) as conn:
            original=map_geometry.leg_geometry(conn,leg)
            if original is None:return original,None
            shaped=load_shape_geometry(conn,leg,original,shapes or self.shapes)
            return original,shaped

    def service(self,shape_dir=None):
        def fail_provider(*args,**kwargs):
            raise AssertionError('Unrequested model/provider calls forbidden')
        return ConsoleService(self.index,self.mem,clock=lambda:NOW,
            live_factory=fail_provider,model_factory=fail_provider,shape_dir=shape_dir or self.shapes)

    def plan(self,service):
        with patch('transitsense.console.get_json',side_effect=AssertionError('network prohibited')):
            return service.dispatch('plan',{'mode':'bus','origin_id':'beta','destination_id':'gamma',
                'depart_at':NOW.isoformat(),'arrive_by':'08:20','max_transfers':0})

    def test_partial_leg_path_is_source_curve_and_stop_markers_unchanged(self):
        archive=self.build()
        original,shape=self.geometry()
        self.assertIsNotNone(shape)
        self.assertEqual(shape['type'],'gtfs_shape')
        self.assertEqual(shape['points'],original['points'])
        coords=[(p['lat'],p['lon']) for p in shape['path']]
        self.assertGreaterEqual(len(coords),5)
        self.assertAlmostEqual(coords[0][0],17.42,places=5)
        self.assertAlmostEqual(coords[0][1],78.52,places=5)
        self.assertAlmostEqual(coords[-1][0],17.43,places=5)
        self.assertAlmostEqual(coords[-1][1],78.53,places=5)
        self.assertTrue(all(any(abs(p[0]-q[0])<1e-6 and abs(p[1]-q[1])<1e-6 for q in coords) for p in CURVED[4:7]),coords)
        self.assertNotIn(CURVED[0],coords,'partial journey must not include earlier trip portions')
        self.assertEqual(shape['evidence']['shape_id'],'curve-T')
        import hashlib
        self.assertEqual(shape['evidence']['sha256'],hashlib.sha256(archive.read_bytes()).hexdigest())
        self.assertEqual(shape['evidence']['feed_version'],'agent-fixture-v1')
        self.assertNotIn('guaranteed',shape['note'].casefold())
        self.assertIn('live',shape['note'].casefold())
        result=self.plan(self.service())
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual(result['journeys'][0]['legs'][0]['geometry'],shape)
        self.assertEqual(result['live_evidence']['status'],'not_evaluated')
        self.assertFalse(self.mem.exists())

    def test_missing_and_wrong_index_hash_fall_back_to_exact_stop_geometry(self):
        self.build()
        result=self.plan(self.service(self.root/'missing'))
        self.assertEqual(result['journeys'][0]['legs'][0]['geometry']['type'],'stop_sequence_schematic')
        # Different archive with same trip IDs and even same version: shape
        # identity is provenance-bound and cannot be reused just by ID/name.
        other=archive_with_shape(self.root/'different.zip',extra={'agency.txt':'agency_name,agency_timezone\nOther fixture,Asia/Kolkata\n'})
        gtfs.build_index('bus',self.index/'bus.sqlite3',other)
        result=self.plan(self.service())
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual(result['journeys'][0]['legs'][0]['geometry']['type'],'stop_sequence_schematic')
        self.assertFalse(self.mem.exists())

    def test_mismatched_trip_or_route_identity_cannot_supply_shape(self):
        self.build()
        self.assertEqual(self.geometry(leg_for(route='WRONG')),(None,None))
        self.assertEqual(self.geometry(leg_for(origin='alpha-east')),(None,None))
        original,shape=self.geometry(leg_for(trip='V',route='S',begin=1,end=2,origin='market-a',destination='gamma'))
        self.assertIsNotNone(original)
        self.assertIsNone(shape,'shape cannot be borrowed from another trip sharing stops')

    def test_reverse_shape_not_direction_guessed(self):
        self.build(list(reversed(CURVED)))
        original,shape=self.geometry()
        self.assertIsNotNone(original)
        self.assertIsNone(shape)
        result=self.plan(self.service())
        self.assertEqual(result['journeys'][0]['legs'][0]['geometry']['type'],'stop_sequence_schematic')

    def test_leg_on_valid_reverse_trip_has_source_path(self):
        curve=[(17.43,78.53),(17.428,78.52),(17.41,78.52),(17.41,78.51)]
        self.build(curve,shape_trip='U')
        original,shape=self.geometry(leg_for(trip='U',route='R',begin=1,end=2,origin='gamma',destination='alpha-west'))
        self.assertIsNotNone(shape)
        self.assertEqual(shape['points'],original['points'])
        self.assertAlmostEqual(shape['path'][0]['lat'],17.43,places=5)
        self.assertAlmostEqual(shape['path'][-1]['lat'],17.41,places=5)
        self.assertGreater(len(shape['path']),2)

    def test_unalignable_or_ambiguous_loop_keeps_stop_schematic(self):
        ambiguous=CURVED[:4]+[(17.421,78.521),(17.423,78.522),CURVED[3]]+CURVED[4:]
        self.build(ambiguous)
        original,shape=self.geometry()
        self.assertIsNotNone(original)
        self.assertIsNone(shape,'equal-cost repeated exact stop on a loop cannot be guessed')

class V10PlaceEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)
        self.index=self.path/'index';self.index.mkdir()
        self.mem=self.path/'memory.sqlite3'
        arc=self.path/'fixture.zip'
        with ZipFile(arc,'w') as archive:
            for name,data in FILES.items():archive.writestr(name,data)
        gtfs.build_index('bus',self.index/'bus.sqlite3',arc)
        def fail(*args,**kwargs):raise AssertionError('network/model/live not allowed')
        self.s=ConsoleService(self.index,self.mem,clock=lambda:NOW,live_factory=fail,model_factory=fail,
            shape_dir=self.path/'missing-shapes')

    def test_real_named_place_search_and_nearby_stops_require_explicit_selection(self):
        with patch('transitsense.console.get_json',side_effect=AssertionError('network prohibited')):
            result=self.s.dispatch('places',{'query':'Hussain Sagar','limit':8})
            self.assertEqual(result['status'],'ok',result)
            matches=[p for p in result['candidates'] if 'hussain sagar' in p['name'].casefold()]
            self.assertTrue(matches,result)
            place=matches[0]
            self.assertEqual(place['source'],'OpenStreetMap')
            self.assertTrue(map_geometry.inside_bbox(place['lat'],place['lon']))
            self.assertNotIn('stop_id',place)
            near=self.s.dispatch('nearby',{'mode':'bus','lat':place['lat'],'lon':place['lon'],'limit':6})
            self.assertEqual(near['status'],'ok',near)
            self.assertIn('not walking',near['note'])
            self.assertTrue(near['candidates'])
            self.assertEqual([p['distance_m'] for p in near['candidates']],sorted(p['distance_m'] for p in near['candidates']))
            attempted=self.s.dispatch('plan',{'mode':'bus','origin_id':place['name'],'destination_id':'gamma','depart_at':NOW.isoformat()})
            self.assertEqual(attempted['status'],'invalid_request',attempted)
        self.assertFalse(self.mem.exists())

    def test_invalid_and_unknown_queries_no_private_echo_or_guessed_places(self):
        with patch('transitsense.console.get_json',side_effect=AssertionError('network prohibited')):
            for payload in ({'query':123},{'query':'x'*101},{'query':'Hussain Sagar','limit':True},
                            {'query':'Hussain Sagar','limit':11},{'query':'Hussain Sagar','send':True}):
                with self.subTest(payload=payload):
                    r=self.s.dispatch('places',payload)
                    self.assertEqual(r['status'],'invalid_request',r)
            r=self.s.dispatch('places',{'query':'ZZZ_PRIVATE_UNMATCHABLE_HOME_ADDRESS_37','limit':8})
            self.assertEqual(r['status'],'ok',r)
            self.assertEqual(r['candidates'],[])
            self.assertNotIn('ZZZ_PRIVATE_UNMATCHABLE_HOME_ADDRESS_37',str(r),'raw unmatched query should not be returned')
        self.assertFalse(self.mem.exists())
