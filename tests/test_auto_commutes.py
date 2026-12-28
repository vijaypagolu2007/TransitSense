"""Explicit revision/date scoped automatic commute memory; no route/provider calls."""
import copy,json,sqlite3,tempfile,unittest
from contextlib import closing
from pathlib import Path
from transitsense import auto_commutes as mem,memory

DEPART='2026-12-25T14:00:00+05:30';DUE='2026-12-25T15:15:00+05:30'
NOW=1798192800

def observation(revision,checked_at=NOW,**changes):
    out={'checked_at':checked_at,'depart_at':DEPART,'arrive_by':DUE,'feed_sha256':'a'*64,'feed_version':'fixture-v40',
         'graph_sha256':'b'*64,'candidate_scope_key':'c'*64,'search_truncated':False,'state':'schedule_only',
         'deadline_status':'within_schedule_only','recommendation_key':'d'*64,'schedule_best_key':'d'*64,
         'disrupted_candidate_keys':[],'source_timestamps':{},'candidate_count':1,'disrupted_candidates':0,
         'deadline_fitting_candidates':1,'checked_legs':0,'unknown_legs':1}
    out.update(changes);out['scope_key']=mem.scope_key(revision,out['depart_at'],out['arrive_by'])
    return out

class AutoCommuteMemoryTests(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory();self.addCleanup(d.cleanup);self.db=Path(d.name)/'nested'/'memory.sqlite3'

    def save(self,**kwargs):return mem.save(self.db,'college','O','D','14:00','15:15',**kwargs)
    def record(self,p,ts=NOW,**changes):return mem.record(self.db,p['name'],p['revision'],observation(p['revision'],ts,**changes))

    def test_missing_reads_and_stale_mutations_do_not_create(self):
        rev='e'*32
        self.assertIsNone(mem.get(self.db,'college'));self.assertEqual(mem.list_profiles(self.db),[])
        self.assertEqual(mem.history(self.db,'college',rev),[]);self.assertFalse(mem.forget(self.db,'college',rev))
        self.assertFalse(mem.record(self.db,'college',rev,observation(rev))['recorded'])
        with self.assertRaises(ValueError):self.save(expected_revision=rev)
        self.assertFalse(self.db.exists());self.assertFalse(self.db.parent.exists())

    def test_legacy_database_read_only_and_namespace_isolated(self):
        with closing(memory.connect(self.db)) as c:memory.save(c,'college','LEGACY')
        before=self.db.read_bytes();self.assertEqual(mem.list_profiles(self.db),[])
        self.assertIsNone(mem.get(self.db,'college'));self.assertEqual(mem.history(self.db,'college','e'*32),[])
        self.assertFalse(mem.forget(self.db,'college'));self.assertEqual(self.db.read_bytes(),before)
        p=self.save();self.assertEqual(mem.get(self.db,'college'),p)
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("SELECT route_id FROM journeys WHERE name='college'").fetchone()[0],'LEGACY')
            self.assertEqual({r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")},{'journeys','obs','history','auto_commutes','auto_commute_history'})

    def test_idempotent_edit_revision_forget_and_clear_history(self):
        p=self.save();self.assertEqual(self.save(),p);self.assertTrue(self.record(p)['recorded'])
        with self.assertRaises(ValueError):mem.save(self.db,'college','O','X','14:00','15:15')
        q=mem.save(self.db,'college','O','X','14:00','15:15',expected_revision=p['revision'])
        self.assertNotEqual(p['revision'],q['revision']);self.assertEqual(mem.history(self.db,'college',q['revision']),[])
        with self.assertRaises(ValueError):mem.history(self.db,'college',p['revision'])
        self.assertFalse(self.record(p,NOW+1)['recorded']);self.assertFalse(mem.forget(self.db,'college',p['revision']))
        with self.assertRaises(ValueError):self.save(expected_revision=p['revision'])
        self.assertTrue(mem.forget(self.db,'college',q['revision']));r=self.save();self.assertNotEqual(r['revision'],q['revision'])
        self.assertFalse(self.record(q,NOW+2)['recorded'])

    def test_history_bound_and_repeated_check(self):
        p=self.save();first=self.record(p);self.assertTrue(first['recorded']);self.assertFalse(first['comparable'])
        self.assertFalse(self.record(p)['recorded'])
        for i in range(1,26):self.assertTrue(self.record(p,NOW+i)['recorded'])
        rows=mem.history(self.db,'college',p['revision']);self.assertEqual(len(rows),20)
        self.assertEqual([r['checked_at'] for r in rows],list(range(NOW+25,NOW+5,-1)))
        self.assertEqual(set(rows[0]),{'checked_at','summary'});self.assertFalse(self.record(p,NOW+6)['recorded'])

    def test_dated_source_and_candidate_scope_comparison(self):
        p=self.save();self.record(p)
        unchanged=self.record(p,NOW+1);self.assertTrue(unchanged['comparable']);self.assertFalse(unchanged['changed'])
        changed=self.record(p,NOW+2,state='route_observed',checked_legs=1,unknown_legs=0,source_timestamps={'vehicle_positions':NOW})
        self.assertTrue(changed['comparable']);self.assertTrue(changed['evidence_changed']);self.assertFalse(changed['recommendation_changed'])
        old_feed=self.record(p,NOW+3,state='route_observed',checked_legs=1,unknown_legs=0,source_timestamps={'vehicle_positions':NOW-1})
        self.assertFalse(old_feed['comparable']);self.assertFalse(old_feed['changed'])
        for i,kw in enumerate(({'feed_version':'new'},{'candidate_scope_key':'f'*64},{'search_truncated':True},{'depart_at':'2026-12-26T14:00:00+05:30','arrive_by':'2026-12-26T15:15:00+05:30'}),4):
            r=self.record(p,NOW+i,**kw);self.assertFalse(r['comparable']);self.assertTrue(r['scope_changed']);self.assertFalse(r['recommendation_changed'])

    def test_disruption_disappearing_does_not_claim_restoration(self):
        p=self.save();self.record(p,state='confirmed_disruption_no_feasible_alternative',recommendation_key=None,disrupted_candidate_keys=['d'*64],disrupted_candidates=1,checked_legs=1,unknown_legs=0,source_timestamps={'trip_updates':NOW})
        r=self.record(p,NOW+60,state='live_evidence_unknown',checked_legs=1,unknown_legs=1)
        self.assertTrue(r['comparable']);self.assertTrue(r['recommendation_changed']);self.assertIn('does not establish restored service',r['note'])

    def test_strict_allowlist_scope_and_corrupt_history(self):
        p=self.save();r=p['revision'];v=observation(r)
        for mutate in (lambda x:x.update(raw_provider='PRIVATE'),lambda x:x['source_timestamps'].update(vehicle_id=NOW),lambda x:x.update(scope_key='f'*64),lambda x:x.update(recommendation_key='PRIVATE-TRIP'),lambda x:x.update(candidate_count=True),lambda x:x.update(source_timestamps={'trip_updates':NOW-91})):
            value=copy.deepcopy(v);mutate(value)
            with self.assertRaises(ValueError):mem.record(self.db,'college',r,value)
        self.assertEqual(mem.history(self.db,'college',r),[])
        self.assertTrue(self.record(p)['recorded'])
        with closing(sqlite3.connect(self.db)) as c,c:
            original=c.execute('SELECT summary FROM auto_commute_history').fetchone()[0]
            tampered=json.loads(original);tampered['raw_provider']='PRIVATE-RAW-RECORD'
            c.execute('UPDATE auto_commute_history SET summary=?',(json.dumps(tampered),))
        self.assertEqual(mem.history(self.db,'college',r),[])
        new=self.record(p,NOW+1);self.assertTrue(new['recorded']);self.assertFalse(new['comparable'])
        self.assertNotIn('PRIVATE',json.dumps(mem.history(self.db,'college',r)))

    def test_profile_cap_and_invalid_inputs_before_creation(self):
        for args in (('bad\x00name','O','D','14:00',None),('college','O','O','14:00',None),('college','O','D','14:0',None),('college','O','D','14:00','14:00')):
            with self.assertRaises(ValueError):mem.save(self.db,*args)
        self.assertFalse(self.db.exists())
        for i in range(mem.MAX_PROFILES):mem.save(self.db,str(i),'O','D','14:00')
        self.assertEqual(len(mem.list_profiles(self.db)),mem.MAX_PROFILES)
        with self.assertRaises(ValueError):self.save()
        p=mem.get(self.db,'0');self.assertEqual(mem.save(self.db,'0','O','D','14:00'),p)

if __name__=='__main__':unittest.main()
