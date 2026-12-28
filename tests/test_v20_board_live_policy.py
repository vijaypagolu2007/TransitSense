from copy import deepcopy
from datetime import datetime,timezone
import json,sqlite3,unittest
from transitsense.stop_board_live import annotate
from transitsense.evidence import POSITIONS,UPDATES
NOW=1798000000
VERSION='test-version'; SHA='a'*64

def iso(n):return datetime.fromtimestamp(n,timezone.utc).isoformat()
def fixture(n=1):
    rows=[];legs=[]
    for i in range(n):
        dep=iso(NOW+60+i*60)
        rows.append({'route_number':'280','departure':dep,'timing_basis':'schedule'})
        legs.append({'route_id':'PRIVATE-ROUTE','trip_id':'PRIVATE-TRIP-'+str(i),'from_stop_id':'PRIVATE-STOP-A','to_stop_id':'PRIVATE-STOP-B','from_sequence':1,'to_sequence':5,'service_date':'2026-12-25','departure':dep,'arrival':iso(NOW+1800),'timing_basis':'schedule'})
    return {'status':'ok','feed_version':VERSION,'departures':rows,'live_status':'not_evaluated'},legs

def response(status='board_prediction_available',**changes):
    item={'leg_index':0,'route_id':'PRIVATE-ROUTE','matched_buses':1,'status':status,'board_prediction':NOW+120,'alight_prediction':None,'board_status':'estimated','alight_status':'no_matching_stop_update','reason':'PRIVATE-PROVIDER','minimum_evidence_timestamp':NOW-5}
    item.update(changes)
    info={'status':'fresh','timestamp':NOW-5,'age_seconds':5,'version_matches':True,'feed_version':VERSION}
    return {'status':status,'mode':'bus','sources':[POSITIONS,UPDATES],'static_feed_version':VERSION,'static_sha256':SHA,'checked_at':NOW,'source_details':{'vehicle_positions':dict(info),'trip_updates':dict(info)},'legs':[item]}

class Engine:
    def __init__(self,responses):self.responses=list(responses);self.calls=[]
    def check(self,mode,itinerary,conn,*,include_freshness=False):
        assert include_freshness is True
        self.calls.append((mode,itinerary));return self.responses.pop(0)

class BoardLiveTests(unittest.TestCase):
    def setUp(self):
        self.conn=sqlite3.connect(':memory:');self.addCleanup(self.conn.close)
        self.conn.execute('CREATE TABLE metadata(key,value)');self.conn.executemany('INSERT INTO metadata VALUES (?,?)',[('mode','bus'),('feed_version',VERSION),('sha256',SHA)])
    def run_one(self,r):
        board,legs=fixture();result=annotate(board,legs,self.conn,Engine([r]),NOW)
        self.assertNotIn('PRIVATE-',json.dumps(result));return result['departures'][0]['live_evidence']
    def test_bounded_order_preserved(self):
        board,legs=fixture(7);board['departures'][1]['timing_basis']='frequency_exact';legs[1]=None
        before=deepcopy(board);eng=Engine([response() for _ in range(4)])
        out=annotate(board,legs,self.conn,eng,NOW)
        self.assertEqual(board,before);self.assertEqual(len(eng.calls),4);self.assertEqual(out['live_checked_count'],4)
        self.assertEqual([r['departure'] for r in out['departures']],[r['departure'] for r in board['departures']])
        self.assertEqual([r['live_evidence']['status'] for r in out['departures']],['provider_departure_estimate','unsupported_frequency','provider_departure_estimate','provider_departure_estimate','provider_departure_estimate','not_checked','not_checked'])
        self.assertEqual(set(out['live_source_timestamps']),{'vehicle_positions','trip_updates'});self.assertNotIn('PRIVATE-',json.dumps(out))
    def test_trip_wide_and_board_only(self):
        cancel=response('provider_cancellation_reported',matched_buses=0,board_prediction=None,board_status=None,alight_status=None)
        self.assertEqual(self.run_one(cancel)['status'],'provider_cancellation_reported')
        skip=response('provider_stop_skipped_reported',board_prediction=None,board_status='skipped')
        self.assertEqual(self.run_one(skip)['status'],'provider_board_stop_skipped_reported')
        final=response('provider_stop_skipped_reported',board_prediction=None,board_status='no_matching_stop_update',alight_status='skipped')
        self.assertEqual(self.run_one(final)['status'],'unknown')
    def test_prediction_only_exact_board(self):
        good=self.run_one(response());self.assertEqual(good['departure_estimate'],NOW+120)
        for r in (response('route_observed'),response('alight_prediction_available',board_prediction=None,alight_prediction=NOW+150),response(board_status='no_data'),response(board_prediction=NOW-1),response(board_prediction=NOW+14401),response(route_id='WRONG'),response(board_prediction=True),response(matched_buses=0),response(alight_status='conflicting_or_ambiguous_stop_update')):
            with self.subTest(r=r):self.assertEqual(self.run_one(r)['status'],'unknown')
    def test_stale_version_conflicting(self):
        for mutate in (lambda x:x.update(static_sha256='b'*64),lambda x:x['source_details']['vehicle_positions'].update(version_matches=False),lambda x:x['source_details']['trip_updates'].update(timestamp=NOW-91,age_seconds=91),lambda x:x['source_details']['trip_updates'].update(timestamp=NOW+26,age_seconds=-26),lambda x:x.update(status='route_observed')):
            r=response();mutate(r)
            if r['source_details']['trip_updates']['timestamp']==NOW+26:
                r['source_details']['vehicle_positions'].update(timestamp=NOW-90,age_seconds=90)
            self.assertEqual(self.run_one(r)['status'],'unknown')
    def test_cached_pair_final_freshness(self):
        board,legs=fixture(2);a=response();b=response('route_observed');b['checked_at']=NOW+86
        for s in b['source_details'].values():s['age_seconds']=91;s['status']='stale_or_future'
        out=annotate(board,legs,self.conn,Engine([a,b]),NOW)
        self.assertNotIn('live_source_timestamps',out);self.assertEqual(out['departures'][0]['live_evidence']['status'],'unknown')
    def test_bad_alignment_no_checks(self):
        board,legs=fixture();eng=Engine([]);out=annotate(board,[],self.conn,eng,NOW)
        self.assertEqual(out['live_status'],'not_evaluated');self.assertFalse(eng.calls)
        legs[0]['departure']=iso(NOW+900);out=annotate(board,legs,self.conn,eng,NOW)
        self.assertEqual(out['live_checked_count'],0);self.assertFalse(eng.calls)
    def test_real_completion_clock_invalidates_stale_and_future_checked(self):
        board,legs=fixture()
        for completion in (NOW+86,NOW-1):
            out=annotate(board,legs,self.conn,Engine([response()]),NOW,completion_clock=lambda:completion)
            self.assertNotIn('live_source_timestamps',out)
            self.assertEqual(out['departures'][0]['live_evidence']['status'],'unknown')
