import copy,json,unittest
from datetime import datetime,timedelta,timezone
from transitsense.point_decisions import assess_point,build_memory_summary,compare_memory
from transitsense.point_commutes import sanitize_point_summary
from transitsense.watch_policy import advance_watch,watch_signatures
from transitsense.watch_session import WatchSessions
from test_same_stop_bus_policy import fixture
from test_point_decisions import wrap,plan,NOW,SCOPE

def summary(p,rows=None,when=NOW,live=False):
    d=assess_point(p,rows or [],checked_at=when,live_requested=live)
    return d,build_memory_summary(p,d,when,SCOPE,allow_bus_scope=True)

def tick(state,p,d,s):
    return advance_watch(state,s,checked_at=s['checked_at'],search_truncated=p['coverage']['search_truncated'],**watch_signatures(p,d))

class SavedBusPolicyTests(unittest.TestCase):
    def test_explicit_authorization_and_no_transient_memory(self):
        p=fixture();d=assess_point(p,[],checked_at=NOW,live_requested=False)
        with self.assertRaises(ValueError):build_memory_summary(p,d,NOW,SCOPE)
        with self.assertRaises(ValueError):build_memory_summary(p,d,NOW,SCOPE,allow_bus_scope=1)
        for mutate in (lambda q:q.update(bus_transfers=True),lambda q:q['coverage'].update(max_bus_transfers=0),lambda q:q.update(network='bus_metro')):
            bad=copy.deepcopy(p);mutate(bad)
            with self.assertRaises(ValueError):build_memory_summary(bad,d,NOW,SCOPE,allow_bus_scope=True)
        direct=fixture();direct['bus_transfers']=direct['coverage']['max_bus_transfers']=0;direct['journeys'].pop(0)
        dd=assess_point(direct,[],checked_at=NOW,live_requested=False)
        with self.assertRaises(ValueError):build_memory_summary(direct,dd,NOW,SCOPE)
        _,s=summary(direct);self.assertEqual(s['modes'],['bus']);self.assertEqual(s['bus_transfers'],0)
        legacy=plan();ld=assess_point(legacy,[],checked_at=NOW,live_requested=False);ls=build_memory_summary(legacy,ld,NOW,SCOPE)
        self.assertNotIn('network',ls);self.assertNotIn('candidate_scope_key',ls)
    def test_two_bus_summary_opaque_scope_and_max_count(self):
        p=fixture();p['journeys'][0]['legs'][1]['route_id']='R1'
        d,s=summary(p,[wrap(p,0,n,'route_observed',count=2) for n in (0,1)],live=True)
        self.assertEqual(s['recommendation'],'bus');self.assertEqual(s['modes'],['bus','bus']);self.assertEqual(s['route_ids'],['R1','R1'])
        self.assertEqual(s['network'],'bus_only');self.assertEqual(s['bus_transfers'],1);self.assertEqual(set(s['feed_sha256']),{'bus'})
        self.assertEqual(s['counts']['matched_buses'],2);self.assertEqual(s['counts']['checked_legs'],2)
        self.assertEqual(len(s['candidate_scope_key']),64);self.assertFalse(s['search_truncated'])
        safe=sanitize_point_summary(s,NOW)
        self.assertEqual(safe['candidate_scope_key'],s['candidate_scope_key']);self.assertEqual(safe['modes'],['bus','bus'])
        raw=json.dumps(safe);self.assertNotIn('trip-',raw);self.assertNotIn('17.40',raw);self.assertNotIn('from_stop_id',raw);self.assertNotIn('proof_path',raw)
    def test_empty_candidate_scope_is_deterministic(self):
        p=fixture();p['journeys']=[];d,a=summary(p);_,b=summary(p,when=NOW+30)
        self.assertEqual(a['recommendation'],'none');self.assertEqual(a['candidate_scope_key'],b['candidate_scope_key'])
        self.assertTrue(compare_memory(a,b)['comparable']);self.assertFalse(compare_memory(a,b)['changed'])
        self.assertEqual(tick(None,p,d,a)['event']['kind'],'baseline')
    def test_equal_count_different_candidate_or_partial_not_service_change(self):
        p=fixture();d,a=summary(p);old=tick(None,p,d,a)['state']
        q=copy.deepcopy(p);q['journeys'][1]['legs'][0]['trip_id']='new-exact-dated-trip';dd,b=summary(q,when=NOW+30)
        self.assertEqual(a['counts']['candidate_count'],b['counts']['candidate_count']);self.assertNotEqual(a['candidate_scope_key'],b['candidate_scope_key'])
        c=compare_memory(a,b);self.assertFalse(c['comparable']);self.assertEqual(c['changes'],['search_coverage']);self.assertFalse(c['recommendation_changed']);self.assertFalse(c['evidence_changed'])
        evt=tick(old,q,dd,b)['event'];self.assertEqual(evt['kind'],'search_coverage_changed');self.assertFalse(evt['meaningful'])
        q=copy.deepcopy(p);q['coverage']['search_truncated']=True;dd,b=summary(q,when=NOW+30)
        self.assertFalse(compare_memory(a,b)['comparable']);self.assertEqual(tick(old,q,dd,b)['event']['kind'],'search_coverage_changed')
    def test_candidate_reorder_stable_wait_contract_change_not_comparable(self):
        p=fixture();d,a=summary(p);q=copy.deepcopy(p);q['journeys'].reverse();dd,b=summary(q,when=NOW+30)
        self.assertEqual(a['candidate_scope_key'],b['candidate_scope_key']);self.assertTrue(compare_memory(a,b)['comparable']);self.assertFalse(compare_memory(a,b)['changed'])
        self.assertEqual(watch_signatures(p,d)['candidate_scope'],watch_signatures(q,dd)['candidate_scope'])
        q=copy.deepcopy(p);q['journeys'][0]['transfer'].update(buffer_seconds=360,min_transfer_seconds=360,basis='gtfs_transfer');dd,b=summary(q,when=NOW+30)
        self.assertFalse(compare_memory(a,b)['comparable']);self.assertEqual(compare_memory(a,b)['changes'],['search_coverage'])
    def test_scope_and_bus_source_hash_changes(self):
        p=fixture();d,a=summary(p);old=tick(None,p,d,a)['state']
        q=copy.deepcopy(p);q['evidence']['bus']['sha256']='7'*64
        for j in q['journeys']:j['evidence']['bus']['sha256']='7'*64
        dd,b=summary(q,when=NOW+30);self.assertFalse(compare_memory(a,b)['comparable']);self.assertEqual(tick(old,q,dd,b)['event']['kind'],'scope_changed')
        q=copy.deepcopy(p);q['bus_transfers']=q['coverage']['max_bus_transfers']=0;q['journeys'].pop(0);dd,b=summary(q,when=NOW+30)
        b['scope_key']=a['scope_key'];self.assertFalse(compare_memory(a,b,same_profile=True)['comparable'])
    def test_leg_disruption_changes_and_stale_recovery(self):
        p=fixture();d,a=summary(p,[],live=True);state=tick(None,p,d,a)['state']
        d,b=summary(p,[wrap(p,0,0,'provider_cancellation_reported',stamp=NOW+25,checked=NOW+30)],when=NOW+30,live=True)
        x=tick(state,p,d,b);self.assertEqual(x['event']['kind'],'disruption_reported');self.assertEqual(d['recommended_index'],1)
        d,c=summary(p,[wrap(p,0,1,'provider_cancellation_reported',stamp=NOW+55,checked=NOW+60)],when=NOW+60,live=True)
        y=tick(x['state'],p,d,c);self.assertEqual(y['event']['kind'],'disruption_changed');self.assertEqual(d['recommended_index'],1)
        d,e=summary(p,[wrap(p,0,1,'provider_cancellation_reported',stamp=NOW-100,checked=NOW+90)],when=NOW+90,live=True)
        z=tick(y['state'],p,d,e);self.assertEqual(z['event']['kind'],'evidence_lost');self.assertIn('does not mean cancellation or restored service',z['event']['detail'])
        fresh=[wrap(p,i,n,'no_matched_route_observed',stamp=NOW+115,checked=NOW+120) for i,j in enumerate(p['journeys']) for n in range(len(j['legs']))]
        d,f=summary(p,fresh,when=NOW+120,live=True);z2=tick(z['state'],p,d,f)
        self.assertEqual(z2['event']['kind'],'evidence_recovered');self.assertIn('does not establish service restoration',z2['event']['detail'])
    def test_older_source_snapshot_not_service_change(self):
        p=fixture();d,a=summary(p,[wrap(p,0,0,'route_observed',stamp=NOW-5)],when=NOW,live=True);old=tick(None,p,d,a)['state']
        dd,b=summary(p,[wrap(p,0,0,'provider_cancellation_reported',stamp=NOW-6,checked=NOW+30)],when=NOW+30,live=True)
        self.assertFalse(compare_memory(a,b)['comparable']);self.assertEqual(compare_memory(a,b)['changes'],['source_timestamp_regressed']);self.assertEqual(tick(old,p,dd,b)['event']['kind'],'source_timestamp_regressed')
    def test_watch_pins_saved_network_and_transfer_flag(self):
        now=datetime(2026,12,25,12,0,tzinfo=timezone.utc);m=WatchSessions(lambda:100.0);p={'name':'Saved','revision':'r','network':'bus_only','bus_transfers':1}
        s=m.start(p,now+timedelta(minutes=10),now+timedelta(hours=1),int(now.timestamp()))
        p.update(network='bus_metro',bus_transfers=0);self.assertEqual((s.network,s.bus_transfers),('bus_only',1));self.assertEqual(m.public(s,int(now.timestamp()))['bus_transfers'],1)
        for bad in ({'name':'bad','revision':'r','network':'bus_only'},{'name':'bad','revision':'r','network':'bus_metro','bus_transfers':1},{'name':'bad','revision':'r','bus_transfers':True,'network':'bus_only'}):
            with self.assertRaises(ValueError):WatchSessions(lambda:100.0).start(bad,now+timedelta(minutes=10),None,int(now.timestamp()))
if __name__=='__main__':unittest.main()
