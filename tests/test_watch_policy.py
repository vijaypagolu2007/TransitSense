import copy,unittest
from transitsense.watch_policy import advance_watch,watch_signatures,MAX_EVENTS
BASE=1798181315;SCOPE='a'*64;A='b'*64;B='c'*64;EMPTY='d'*64;BLOCK='e'*64
def derived(t,*,states=('route_observed',),decision='route_observed',recommendation='bus',route='R1',old=False,disruption=0,advisory=0,count=2,unknown=0,buses=1,stamp=None,scope='1'*64,feed='2'*64):
    return {'decision_state':decision,'recommendation':recommendation,'route_ids':[] if recommendation=='none' else [route],
           'modes':[] if recommendation=='none' else [recommendation],'deadline_status':'within_schedule_only','evidence_statuses':list(states),
           'counts':{'candidate_count':count,'checked_legs':count,'unknown_legs':unknown,'matched_buses':buses,'confirmed_disruption_legs':disruption,'advisory_no_service_candidates':advisory,'disrupted_candidates':disruption,'matching_advisories':advisory,'deadline_fitting_candidates':count},
           'source_timestamps':{} if old else {'vehicle_positions':stamp if stamp is not None else t-4,'trip_updates':stamp if stamp is not None else t-4},
           'scope_key':scope,'feed_sha256':{'bus':feed,'metro':'3'*64},'walk_graph_sha256':'4'*64,'checked_at':t,'raw_gps':{'lat':17.1,'lon':78.2},'vehicle_id':'private','eta':123}
def tick(state,value,*,candidate=SCOPE,rec=A,disruption=EMPTY,partial=False):
    return advance_watch(state,value,candidate_scope=candidate,recommendation_scope=rec,disruption_scope=disruption,search_truncated=partial)
def cancel(t,**kwargs):return derived(t,states=('provider_cancellation_reported','route_observed'),decision='alternative_recommended',route='R2',disruption=1,**kwargs)
class WatchPolicyTests(unittest.TestCase):
    def test_count_and_timestamp_refresh_not_alert(self):
        a=tick(None,derived(BASE));self.assertEqual(a['event']['kind'],'baseline');self.assertFalse(a['event']['meaningful'])
        b=tick(a['state'],derived(BASE+30,buses=5));self.assertIsNone(b['event']);self.assertEqual(len(b['state']['events']),1);self.assertNotIn('private',str(b));self.assertNotIn('raw_gps',b['state']['last_summary'])
    def test_disruption_stale_then_fresh(self):
        a=tick(None,derived(BASE));b=tick(a['state'],cancel(BASE+30),rec=B,disruption=BLOCK)
        self.assertEqual(b['event']['kind'],'disruption_reported');self.assertTrue(b['event']['recommendation_changed'])
        c=tick(b['state'],cancel(BASE+60),rec=B,disruption=BLOCK);self.assertIsNone(c['event'])
        d=tick(c['state'],derived(BASE+90,states=('stale_or_future',),decision='live_evidence_unknown',old=True,unknown=2));self.assertEqual(d['event']['kind'],'evidence_lost');self.assertIn('does not mean cancellation or restored service',d['event']['detail'])
        e=tick(d['state'],derived(BASE+120,states=('no_matched_route_observed',),decision='live_evidence_unknown',unknown=2));self.assertEqual(e['event']['kind'],'evidence_recovered');self.assertIn('does not establish service restoration',e['event']['detail'])
    def test_fresh_omission_not_restoration(self):
        a=tick(None,cancel(BASE),rec=B,disruption=BLOCK);b=tick(a['state'],derived(BASE+30));self.assertEqual(b['event']['kind'],'disruption_no_longer_confirmed');self.assertIn('not confirmation of restoration',b['event']['detail'])
    def test_metro_notice_distinct(self):
        a=tick(None,derived(BASE));n=derived(BASE+30,states=('metro_no_service_advisory','relevant_advisory_observed'),decision='alternative_due_to_advisory',advisory=1)
        b=tick(a['state'],n,disruption=BLOCK);self.assertEqual(b['event']['kind'],'disruption_reported');self.assertIn('not an exact-train cancellation',b['event']['detail'])
    def test_candidate_scope_and_partial_changes_not_live_change(self):
        a=tick(None,derived(BASE));b=tick(a['state'],cancel(BASE+30),candidate='f'*64,rec=B,disruption=BLOCK)
        self.assertEqual(b['event']['kind'],'search_coverage_changed');self.assertFalse(b['event']['meaningful']);self.assertFalse(b['event']['comparable'])
        c=tick(b['state'],cancel(BASE+60),candidate='f'*64,rec=B,disruption=BLOCK,partial=True);self.assertEqual(c['event']['kind'],'search_coverage_changed')
    def test_scope_or_version_changed(self):
        a=tick(None,derived(BASE))
        for x in (cancel(BASE+30,scope='7'*64),cancel(BASE+30,feed='8'*64)):
            b=tick(a['state'],x,rec=B,disruption=BLOCK);self.assertEqual(b['event']['kind'],'scope_changed');self.assertFalse(b['event']['comparable'])
    def test_same_route_exact_recommendation(self):
        a=tick(None,derived(BASE));b=tick(a['state'],derived(BASE+30),rec=B);self.assertEqual(b['event']['kind'],'recommendation_changed')
    def test_same_route_changed_disruption(self):
        a=tick(None,cancel(BASE),rec=B,disruption=BLOCK);b=tick(a['state'],cancel(BASE+30),rec=B,disruption='6'*64);self.assertEqual(b['event']['kind'],'disruption_changed')
    def test_timestamp_regression_not_live_change(self):
        a=tick(None,derived(BASE));b=tick(a['state'],cancel(BASE+30,stamp=BASE-5),rec=B,disruption=BLOCK);self.assertEqual(b['event']['kind'],'source_timestamp_regressed');self.assertFalse(b['event']['meaningful'])
    def test_out_of_order_and_duplicate_ignored(self):
        a=tick(None,derived(BASE));original=copy.deepcopy(a['state'])
        for t in (BASE,BASE-1):
            b=tick(a['state'],cancel(t),rec=B,disruption=BLOCK);self.assertEqual(b['state'],original);self.assertIsNone(b['event'])
    def test_cap_and_copy(self):
        r=tick(None,derived(BASE))
        for i in range(1,25):
            t=BASE+30*i;r=tick(r['state'],cancel(t) if i%2 else derived(t),rec=B if i%2 else A,disruption=BLOCK if i%2 else EMPTY)
        self.assertEqual(len(r['state']['events']),MAX_EVENTS);r['event']['detail']='mutated';self.assertNotEqual(r['state']['events'][-1]['detail'],'mutated')
    def test_missing_scope_suppresses_change(self):
        a=tick(None,derived(BASE),candidate=None);b=tick(a['state'],cancel(BASE+30),candidate=None,rec=B,disruption=BLOCK);self.assertIsNone(b['event'])
    def test_deadline_distinct(self):
        a=tick(None,derived(BASE));late=derived(BASE+30,decision='deadline_estimated_missed',recommendation='none');late['deadline_status']='after_schedule_only'
        b=tick(a['state'],late,rec=None);self.assertEqual(b['event']['kind'],'deadline_changed');self.assertTrue(b['event']['deadline_changed']);self.assertTrue(b['event']['recommendation_changed'])
