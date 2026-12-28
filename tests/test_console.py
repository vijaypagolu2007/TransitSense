"""Offline ConsoleService integration using indexed synthetic GTFS and fake tools."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import test_agent as fixture
from transitsense.console import ConsoleService
from transitsense.commutes import get_commute, get_commute_observation
from transitsense.gtfs import build_index

IST=timezone(timedelta(hours=5,minutes=30))
NOW=datetime(2026,12,25,8,0,tzinfo=IST)
AT=NOW.isoformat()
SECRET='PRIVATE_CONSOLE_TEST_MARKER_NOT_A_REAL_SECRET'


class FakeLive:
    def __init__(self,parent):self.parent=parent
    def check(self,mode,itinerary,conn):
        self.parent.live_calls.append((mode,itinerary))
        result=self.parent.live_result
        if isinstance(result,Exception):raise result
        return result


class ConsoleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.index=Path(cls.temp.name)/'indexes'
        cls.index.mkdir()
        cls.hashes={}
        for mode in ('bus','metro'):
            files=dict(fixture.FILES)
            files['feed_info.txt']='feed_version\nconsole-'+mode+'-v1\n'
            arc=Path(cls.temp.name)/(mode+'.zip')
            with ZipFile(arc,'w') as z:
                for name,value in files.items():z.writestr(name,value)
            cls.hashes[mode]=hashlib.sha256(arc.read_bytes()).hexdigest()
            build_index(mode,cls.index/(mode+'.sqlite3'),arc)

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.memory=Path(self.tmp.name)/'memory.sqlite3'
        self.now=NOW
        self.live_created=0
        self.model_created=0
        self.live_calls=[]
        self.model_steps=[]
        self.live_result=self.observed()
        self.service=ConsoleService(self.index,self.memory,clock=lambda:self.now,
                                    live_factory=self.make_live,model_factory=self.make_model)

    def make_live(self,**kwargs):
        self.live_created+=1
        return FakeLive(self)

    def make_model(self):
        self.model_created+=1
        return fixture.ScriptedModel(self.model_steps)

    def observed(self,count=2,*,status='route_observed',source_status='fresh',version_matches=True,age=5):
        now=int(self.now.timestamp())
        return {'status':status,'mode':'bus','checked_at':now,'sources':[],
                'static_feed_version':'console-bus-v1','static_sha256':self.hashes['bus'],
                'source_details':{'vehicle_positions':{'status':source_status,'version_matches':version_matches,
                                                        'timestamp':now-age}},
                'legs':[{'status':status,'route_id':'R','matched_buses':count,
                         'board_prediction':now+60,'alight_prediction':now+1200}]}

    def save(self,mode='metro',name='morning',origin='beta',destination='gamma',deadline='08:20',**extra):
        payload={'name':name,'mode':mode,'origin_id':origin,'destination_id':destination,
                 'depart_time':'08:00','arrive_by':deadline,'max_transfers':0}
        payload.update(extra)
        response=self.service.dispatch('save',payload)
        self.assertEqual(response['status'],'ok',response)
        return response['commute']

    def check(self,name='morning',**kwargs):
        return self.service.dispatch('check',{'name':name,'depart_at':AT,**kwargs})

    def assert_no_external(self):
        self.assertEqual(self.live_created,0)
        self.assertEqual(self.model_created,0)
        self.assertEqual(self.live_calls,[])

    def test_state_missing_index_does_not_create_files_or_fetch(self):
        missing=Path(self.tmp.name)/'absent-index'
        service=ConsoleService(missing,self.memory,clock=lambda:self.now,
                               live_factory=self.make_live,model_factory=self.make_model)
        r=service.state()
        self.assertEqual(r['status'],'ok')
        self.assertFalse(r['indexes']['bus']['available'])
        self.assertFalse(r['indexes']['metro']['available'])
        self.assertFalse(self.memory.exists())
        self.assertFalse(missing.exists())
        self.assert_no_external()

    def test_state_reports_index_provenance_and_commutes_without_secrets(self):
        saved=self.save()
        with patch.dict(os.environ,{'GEMINI_API_KEY':SECRET,'GEMINI_MODEL':'gemini-test'}):
            r=self.service.state()
        self.assertEqual(r['status'],'ok')
        self.assertIsInstance(r['model_configured'],bool)
        for mode in ('bus','metro'):
            self.assertTrue(r['indexes'][mode]['available'])
            self.assertEqual(r['indexes'][mode]['metadata']['sha256'],self.hashes[mode])
        self.assertIn(saved,r['commutes'])
        self.assertNotIn(SECRET,json.dumps(r))
        self.assert_no_external()

    def test_search_ambiguity_retains_distinct_stop_ids(self):
        r=self.service.dispatch('search',{'mode':'bus','query':'Market'})
        self.assertEqual(r['status'],'ok',r)
        self.assertEqual({x['stop_id'] for x in r['candidates']},{'market-a','market-b'})
        self.assertFalse(self.memory.exists())
        self.assert_no_external()

    def test_exact_stop_save_persists_across_service_instances(self):
        saved=self.save()
        reopened=ConsoleService(self.index,self.memory,clock=lambda:self.now,
                                live_factory=self.make_live,model_factory=self.make_model)
        self.assertEqual(reopened.state()['commutes'],[saved])
        self.assertEqual(get_commute(self.memory,'morning')['origin_id'],'beta')
        self.assert_no_external()

    def test_invalid_stop_name_does_not_create_memory(self):
        for invalid in ('Beta','Market','fake-id','BETA'):
            with self.subTest(invalid=invalid):
                r=self.service.dispatch('save',{'name':'bad','mode':'bus','origin_id':invalid,
                                'destination_id':'gamma','depart_time':'08:00','max_transfers':0})
                self.assertEqual(r['status'],'invalid_request',r)
                self.assertFalse(self.memory.exists())
        self.assert_no_external()

    def test_save_cannot_use_same_exact_stop(self):
        r=self.service.dispatch('save',{'name':'bad','mode':'bus','origin_id':'beta','destination_id':'beta'})
        self.assertEqual(r['status'],'invalid_request')
        self.assertFalse(self.memory.exists())

    def test_forget_only_named_commute(self):
        self.save(name='morning'); other=self.save(name='other')
        r=self.service.dispatch('forget',{'name':'morning'})
        self.assertEqual(r['status'],'ok')
        self.assertTrue(r['forgotten'])
        self.assertEqual(self.service.state()['commutes'],[other])
        self.assert_no_external()

    def test_check_defaults_to_static_only_and_deadline_boundary(self):
        self.save()
        r=self.check()
        self.assertEqual(r['status'],'ok',r)
        self.assertEqual(r['selected'],0)
        j=r['journeys'][0]
        self.assertEqual(j['transfers'],0)
        self.assertEqual(j['legs'][0]['from_stop_id'],'beta')
        self.assertEqual(j['legs'][-1]['to_stop_id'],'gamma')
        self.assertEqual(datetime.fromisoformat(j['legs'][-1]['arrival']),NOW+timedelta(minutes=20))
        self.assertIn(self.hashes['metro'],json.dumps(r))
        self.assertEqual(r['live_evidence']['status'],'not_evaluated')
        self.assertIsNone(get_commute_observation(self.memory,'morning'))
        self.assert_no_external()

    def test_impossible_deadline_excludes_candidate_and_skips_live(self):
        self.save(deadline='08:10')
        r=self.check(live=True)
        self.assertEqual(r['status'],'no_route',r)
        self.assertEqual(r['journeys'],[])
        self.assertIsNone(r['selected'])
        self.assertGreaterEqual(r['deadline_excluded'],1)
        self.assert_no_external()

    def test_no_saved_commute_never_fetches(self):
        r=self.check(live=True)
        self.assertIn(r['status'],('invalid_request','not_found','unavailable'))
        self.assert_no_external()
        self.assertFalse(self.memory.exists())

    def test_fresh_live_without_remember_does_not_write(self):
        self.save(mode='bus')
        r=self.check(live=True)
        self.assertEqual(r['status'],'ok',r)
        self.assertEqual(len(self.live_calls),1)
        self.assertEqual(r['live_evidence']['status'],'route_observed')
        self.assertIsNone(get_commute_observation(self.memory,'morning'))
        self.assertEqual(self.model_created,0)

    def test_remember_with_live_false_never_implicitly_fetches(self):
        self.save(mode='bus')
        r=self.check(live=False,remember=True)
        self.assertIn(r['status'],('ok','invalid_request'))
        self.assert_no_external()
        self.assertIsNone(get_commute_observation(self.memory,'morning'))

    def test_explicit_remember_stores_only_derived_positive_aggregate(self):
        self.save(mode='bus')
        self.live_result['raw_positions']=[{'vehicle_id':SECRET,'latitude':17.123456}]
        r=self.check(live=True,remember=True)
        self.assertEqual(r['status'],'ok',r)
        self.assertTrue(r['observation_change']['changed'])
        obs=get_commute_observation(self.memory,'morning')
        self.assertEqual(obs['summary']['status'],'route_observed')
        self.assertEqual(obs['summary']['matched_buses'],2)
        self.assertEqual(obs['summary']['static_route_id'],'R')
        self.assertEqual(obs['summary']['static_feed_version'],'console-bus-v1')
        self.assertNotIn('prediction',json.dumps(obs))
        self.assertNotIn(SECRET,json.dumps(obs))
        self.assertNotIn(SECRET.encode(),self.memory.read_bytes())

    def test_no_match_unknown_and_stale_inputs_do_not_replace_trustworthy_memory(self):
        self.save(mode='bus')
        first=self.check(live=True,remember=True)
        self.assertEqual(first['status'],'ok',first)
        old=get_commute_observation(self.memory,'morning')
        self.assertIsNotNone(old)
        cases=[{'status':'no_matched_route_observed','count':0},
               {'status':'unknown_source','source_status':'stale','age':120},
               {'status':'route_observed','age':120},
               {'status':'source_version_mismatch','version_matches':False},
               {'status':'route_observed','version_matches':False}]
        for case in cases:
            with self.subTest(case=case):
                self.now+=timedelta(minutes=1)
                self.live_result=self.observed(**case)
                r=self.check(live=True,remember=True)
                self.assertEqual(r['status'],'ok',r)
                self.assertEqual(get_commute_observation(self.memory,'morning'),old)
                self.assertFalse(r['observation_change']['changed'])
        # No matched vehicle is not a verified current absence of service.
        self.live_result=self.observed(count=0,status='no_matched_route_observed')
        r=self.check(live=True)
        self.assertEqual(r['decision']['state'],'insufficient_live_evidence')

    def test_live_provider_exception_not_leaked(self):
        self.save(mode='bus')
        self.live_result=RuntimeError(SECRET)
        r=self.check(live=True)
        self.assertIn(r['status'],('ok','unavailable','partial'))
        self.assertNotIn(SECRET,json.dumps(r))
        self.assertIsNone(get_commute_observation(self.memory,'morning'))

    def test_repeated_same_timestamp_does_not_write_duplicate(self):
        self.save(mode='bus')
        self.assertTrue(self.check(live=True,remember=True)['observation_change']['changed'])
        old=get_commute_observation(self.memory,'morning')
        self.assertFalse(self.check(live=True,remember=True)['observation_change']['changed'])
        self.assertEqual(get_commute_observation(self.memory,'morning'),old)

    def test_replay_all_scenarios_synthetic_and_nonmutating(self):
        self.save(mode='bus')
        before=self.memory.read_bytes()
        cases={'observed':'route_observed','no_match':'insufficient_live_evidence',
               'stale':'insufficient_live_evidence','cancellation':'do_not_rely',
               'metro_advisory':'caution_advisory','version_mismatch':'insufficient_live_evidence'}
        for scenario,decision in cases.items():
            with self.subTest(scenario=scenario):
                r=self.service.dispatch('replay',{'scenario':scenario})
                self.assertTrue(r['synthetic'],r)
                self.assertEqual(r['scenario'],scenario)
                self.assertEqual(r['decision']['state'],decision)
                self.assertTrue(r['changed'])
                self.assertEqual(self.memory.read_bytes(),before)
        self.assert_no_external()

    def test_replay_without_saved_data_never_creates_memory(self):
        r=self.service.dispatch('replay',{'scenario':'observed'})
        self.assertTrue(r['synthetic'])
        self.assertFalse(self.memory.exists())
        self.assert_no_external()

    def test_mock_model_saved_commute_no_api_key(self):
        self.save()
        self.model_steps=[fixture.action('get_commute',name='morning'),fixture.plan(depart=AT),fixture.finish_found]
        with patch.dict(os.environ,{},clear=True):
            r=self.service.dispatch('ask',{'name':'morning','depart_at':AT,'live':False})
        self.assertEqual(r['status'],'ok',r)
        self.assertEqual(self.model_created,1)
        self.assertEqual([t['name'] for t in r['trace']],['get_commute','plan_journey','finish'])
        self.assertEqual(self.live_created,0)
        self.assertIn(self.hashes['metro'],json.dumps(r['evidence']))

    def test_ask_live_false_forbids_model_live_action(self):
        self.save()
        self.model_steps=[fixture.action('get_commute',name='morning'),fixture.plan(depart=AT),fixture.check_found,fixture.finish_found]
        r=self.service.dispatch('ask',{'name':'morning','depart_at':AT,'live':False})
        self.assertNotEqual(r['status'],'ok',r)
        self.assertEqual(self.live_created,0)
        self.assertEqual(self.live_calls,[])

    def test_agent_cannot_substitute_different_saved_commute(self):
        self.save(name='morning');self.save(name='private-commute')
        self.model_steps=[fixture.action('get_commute',name='private-commute')]
        r=self.service.dispatch('ask',{'name':'morning','depart_at':AT,'live':False})
        self.assertNotEqual(r['status'],'ok',r)
        self.assertNotIn('private-commute',json.dumps(r.get('evidence',[])))
        self.assertEqual(self.live_created,0)

    def test_model_factory_error_redacted(self):
        self.save()
        def bad_factory():raise RuntimeError(SECRET)
        service=ConsoleService(self.index,self.memory,clock=lambda:self.now,model_factory=bad_factory,
                               live_factory=self.make_live)
        r=service.dispatch('ask',{'name':'morning','depart_at':AT,'live':False})
        self.assertNotEqual(r['status'],'ok',r)
        self.assertNotIn(SECRET,json.dumps(r))
        self.assertEqual(self.live_calls,[])

    def test_invalid_action_fields_and_types_fail_without_external_calls(self):
        cases=[('unknown',{}),('search',{'mode':'../secret','query':'A'}),
               ('search',{'mode':'bus','query':'A','url':'https://example.org'}),
               ('search',{'mode':'bus','query':['A']}),('forget',{'name':True}),
               ('check',{'name':'missing','depart_at':AT,'live':'true'}),
               ('check',{'name':'missing','depart_at':AT,'remember':1}),
               ('save',{'name':'wrong','mode':'metro','origin_id':'beta','destination_id':'gamma','max_transfers':True}),
               ('replay',{'scenario':'not-real'}),('ask',{'name':'missing','depart_at':AT,'live':None})]
        for action,payload in cases:
            with self.subTest(action=action,payload=payload):
                r=self.service.dispatch(action,payload)
                self.assertEqual(r['status'],'invalid_request',r)
        self.assert_no_external()
        self.assertFalse(self.memory.exists())


if __name__=='__main__':unittest.main()
