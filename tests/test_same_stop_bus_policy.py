import copy,unittest
from transitsense.point_decisions import assess_point,build_memory_summary,static_leg_key
from test_point_decisions import leg,wrap,candidate,plan,META,NOW,GRAPH,SCOPE
def stamp(hm):return '2026-12-25T'+hm+':00+05:30'
def fixture():
    a=leg('bus','R1',1);a.update(from_stop_id='A',to_stop_id='X',departure=stamp('14:05'),arrival=stamp('14:20'))
    b=leg('bus','R2',2);b.update(from_stop_id='X',to_stop_id='B',departure=stamp('14:26'),arrival=stamp('14:40'))
    start={'lat':17.40,'lon':78.45};stop_a={'lat':17.401,'lon':78.451,'stop_id':'A'};stop_b={'lat':17.42,'lon':78.46,'stop_id':'B'};end={'lat':17.421,'lon':78.461}
    def walk(kind,src,dst,dep,arr,secs):
        return {'kind':kind,'type':'osm_pedestrian_path','from':src,'to':dst,'path':[{'lat':x['lat'],'lon':x['lon']} for x in (src,dst)],'distance_m':100,'estimated_seconds':secs,'elapsed_seconds':secs,'origin_snap_m':0,'destination_snap_m':0,'station_access_allowance_seconds':0,'departure':stamp(dep),'arrival':stamp(arr),'evidence':{'sha256':GRAPH}}
    j={'mode':'bus','transfers':1,'route_validity':'static_network_with_same_stop_bus_transfer','legs':[a,b],
       'walks':[walk('access',start,stop_a,'14:00','14:03',180),walk('egress',stop_b,end,'14:40','14:45',300)],
       'transfer':{'kind':'same_stop_wait','from_mode':'bus','to_mode':'bus','from_stop_id':'X','to_stop_id':'X','buffer_seconds':300,'min_transfer_seconds':300,'station_access_allowance_seconds':0,'actual_minimum_wait_seconds':360,'departure':stamp('14:20'),'arrival':stamp('14:26'),'basis':'same_stop_assumed_buffer'},
       'depart_at':stamp('14:00'),'arrival':stamp('14:45'),'arrival_window':[stamp('14:45')]*2,'evidence':{'bus':META['bus'].copy()}}
    direct=candidate([leg('bus','R3',3)],stamp('14:55'));direct.update(mode='bus',transfers=0)
    return {'network':'bus_only','bus_transfers':1,'coverage':{'network_scope':'bus_only','max_bus_transfers':1,'search_truncated':False},'depart_at':stamp('14:00'),'arrive_by':stamp('15:15'),'walk_graph_sha256':GRAPH,'evidence':{'bus':META['bus'].copy()},'journeys':[j,direct]}
class SameStopBusPolicyTests(unittest.TestCase):
    def test_valid_opted_bus_transfer_schedule_only(self):
        p=fixture();d=assess_point(p,[],checked_at=NOW,live_requested=False)
        self.assertEqual(d['recommended_index'],0);self.assertEqual(d['state'],'schedule_only')
        first=d['candidate_assessments'][0]
        self.assertTrue(first['same_stop_transfer']);self.assertEqual(first['transfer_buffer_seconds'],300)
        self.assertFalse(first['live_transfer_verified']);self.assertEqual(len(first['leg_evidence']),2)
        self.assertIn('does not verify actual boarding or a live transfer',d['reason'])
    def test_cancel_either_exact_leg_reranks_and_no_alt(self):
        for n in (0,1):
            p=fixture();r=wrap(p,0,n,'provider_cancellation_reported')
            d=assess_point(p,[r],checked_at=NOW)
            self.assertEqual(d['recommended_index'],1);self.assertEqual(d['state'],'alternative_recommended')
            a=d['candidate_assessments'][0];self.assertTrue(a['disrupted']);self.assertTrue(a['leg_evidence'][n]['disrupted'])
            self.assertFalse(a['leg_evidence'][1-n]['disrupted'])
            p['journeys'].pop();d=assess_point(p,[r],checked_at=NOW)
            self.assertIsNone(d['recommended_index']);self.assertEqual(d['state'],'confirmed_disruption_no_feasible_alternative')
    def test_stale_and_wrong_same_route_leg_id_no_false_block(self):
        p=fixture();p['journeys'][0]['legs'][1]['route_id']='R1'
        stale=wrap(p,0,1,'provider_cancellation_reported',stamp=NOW-100)
        wrong=wrap(p,0,1,'provider_cancellation_reported');wrong['static_leg_key']=static_leg_key(p['journeys'][0]['legs'][0])
        for r in (stale,wrong):
            d=assess_point(p,[r],checked_at=NOW);self.assertEqual(d['recommended_index'],0);self.assertFalse(d['candidate_assessments'][0]['disrupted'])
    def test_valid_frequency_windows_use_latest_first_and_earliest_second(self):
        p=fixture();j=p['journeys'][0];a,b=j['legs']
        a.update(timing_basis='frequency_estimated',departure=None,arrival=None,departure_window=[stamp('14:05'),stamp('14:10')],arrival_window=[stamp('14:20'),stamp('14:25')])
        b.update(timing_basis='frequency_estimated',departure=None,arrival=None,departure_window=[stamp('14:31'),stamp('14:36')],arrival_window=[stamp('14:45'),stamp('14:50')])
        j['transfer'].update(departure=stamp('14:25'),arrival=stamp('14:31'),actual_minimum_wait_seconds=360)
        j['walks'][1].update(departure=stamp('14:50'),arrival=stamp('14:55'))
        j.update(arrival=None,arrival_window=[stamp('14:50'),stamp('14:55')]);p['journeys'].pop()
        d=assess_point(p,[],checked_at=NOW,live_requested=False);self.assertEqual(d['recommended_index'],0)
        b.update(departure_window=[stamp('14:26'),stamp('14:31')],arrival_window=[stamp('14:40'),stamp('14:45')])
        j['transfer'].update(arrival=stamp('14:26'),actual_minimum_wait_seconds=60)
        j['walks'][1].update(departure=stamp('14:45'),arrival=stamp('14:50'));j.update(arrival_window=[stamp('14:45'),stamp('14:50')])
        self.assertIsNone(assess_point(p,[],checked_at=NOW,live_requested=False)['recommended_index'])
    def test_bad_transfer_variants_fail_closed(self):
        mutations=[lambda p,j:p.update(bus_transfers=0),lambda p,j:p.update(network='bus_metro'),lambda p,j:p['coverage'].update(max_bus_transfers=0),lambda p,j:j['transfer'].update(to_stop_id='nearby_not_same'),lambda p,j:j['legs'][1].update(trip_id=j['legs'][0]['trip_id']),lambda p,j:j['transfer'].update(buffer_seconds=299,min_transfer_seconds=299),lambda p,j:j['transfer'].update(actual_minimum_wait_seconds=361),lambda p,j:j['transfer'].update(departure=stamp('14:19')),lambda p,j:j['transfer'].update(path=[{'lat':17.4,'lon':78.45}]),lambda p,j:j['walks'].insert(1,copy.deepcopy(j['walks'][0])),lambda p,j:j['walks'][0].update(station_access_allowance_seconds=480),lambda p,j:j['legs'][0].update(service_date='invalid'),lambda p,j:j['walks'][1].update(departure=stamp('14:39')),lambda p,j:j['walks'][1]['evidence'].update(sha256='f'*64),lambda p,j:j['evidence']['bus'].update(sha256='e'*64),lambda p,j:j.update(arrival_window=[stamp('14:44')]*2,arrival=stamp('14:44'))]
        for mut in mutations:
            p=fixture();p['journeys'].pop();mut(p,p['journeys'][0])
            with self.subTest(mutation=mut):
                d=assess_point(p,[],checked_at=NOW,live_requested=False);self.assertIsNone(d['recommended_index']);self.assertEqual(d['candidate_assessments'],[])
    def test_no_double_count_and_no_transient_memory(self):
        p=fixture();p['journeys'][0]['legs'][1]['route_id']='R1'
        d=assess_point(p,[wrap(p,0,n,'route_observed',count=2) for n in (0,1)],checked_at=NOW)
        a=d['candidate_assessments'][0];self.assertEqual([l['matched_buses'] for l in a['leg_evidence']],[2,2]);self.assertNotIn('matched_buses',a)
        self.assertIn('counts can overlap',d['reason'])
        with self.assertRaises(ValueError):build_memory_summary(p,d,NOW,SCOPE)
        legacy=plan();x=assess_point(legacy,[],checked_at=NOW,live_requested=False);self.assertEqual(x['recommended_index'],0);self.assertIsInstance(build_memory_summary(legacy,x,NOW,SCOPE),dict)
    def test_latest_door_to_door_deadline_not_transfer_arrival(self):
        p=fixture();p['journeys'].pop();p['arrive_by']=stamp('14:44')
        d=assess_point(p,[],checked_at=NOW,live_requested=False);self.assertIsNone(d['recommended_index']);self.assertEqual(d['state'],'deadline_estimated_missed');self.assertEqual(d['inspection_index'],0)
if __name__=='__main__':unittest.main()
