"""Independent controlled evaluation of the bound saved-commute retrieval agent.

Actual local fixture planner/SQLite, provider parser and Gemini REST adapter
with injected in-memory responses. No external requests or live real model.
The fixture may explicitly seed history BEFORE the measured read-only run.
Reports contain only aggregate outcomes and evidence IDs, not personal,
provider, profile revision, route/trip identifiers or model transcripts.
"""
from __future__ import annotations
from contextlib import closing
from collections import Counter
from contextlib import ExitStack
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
import io,json,sqlite3

from scripts.evaluate_auto_decision import fixture, feeds, BASE, FIX_IDS
from transitsense import auto_commutes, commute_agent, evidence
from transitsense.console import ConsoleService
from transitsense.gemini import GeminiModel

# Fixed private synthetic fixture labels, intentionally excluded from reports.
NAME='PRIVATE-Independent selected'
OTHER='PRIVATE-Unrelated other'
MODKEY='fixture-invalid-key-not-real'
# Each expectation is declared before calling the production controller:
# name, focus, live, model strategy, expected status, model status, decision state/recommendation.
SCENARIOS=(
    ('schedule_deterministic','overview',False,None,'ok','not_requested','schedule_only',1),
    ('schedule_model_order','overview',False,'reverse','ok','completed','schedule_only',1),
    ('history_deterministic','changes',True,None,'ok','not_requested','route_observed',1),
    ('history_model_order','changes',True,'history_first','ok','completed','route_observed',1),
    ('live_deterministic','overview',True,None,'ok','not_requested','alternative_recommended',2),
    ('live_model_order','overview',True,'reverse','ok','completed','alternative_recommended',2),
    ('quota_after_current','overview',True,'quota','ok','quota_fallback','alternative_recommended',2),
    ('premature_finish','overview',False,'early_finish','ok','invalid_fallback','schedule_only',1),
    ('repeated_live_tool','overview',True,'repeat','ok','invalid_fallback','alternative_recommended',2),
    ('model_scope_args','overview',False,'scope_args','ok','invalid_fallback','schedule_only',1),
    ('model_unknown_write','overview',False,'unknown_write','ok','unavailable_fallback','schedule_only',1),
    ('history_forbids_current','history',True,'reverse','ok','unavailable_fallback',None,None),
    ('overview_forbids_history','overview',False,'history_forbidden','ok','unavailable_fallback','schedule_only',1),
    ('model_prose_injected','overview',False,'prose','ok','completed','schedule_only',1),
    ('scope_changes_during_model','overview',False,'scope_change','scope_changed','incomplete_fallback',None,None),
    ('wrong_decision_revision','overview',False,None,'partial','not_requested','unavailable',None),
    ('live_expires_while_answering','overview',True,'delay','ok','completed','schedule_only',1),
    ('old_entity_expires_before_header','overview',True,'short_delay','ok','completed','schedule_only',1),
    ('missing_trusted_freshness','overview',True,None,'ok','not_requested','schedule_only',1),
    ('stale_source_not_cancel','overview',True,None,'ok','not_requested','live_evidence_unknown',1),
    ('other_revision_history_rejected','changes',False,None,'ok','not_requested','schedule_only',1),
    ('missing_model_graceful','overview',False,'missing','ok','unavailable_fallback','schedule_only',1),
)
MODEL_PLANS={
    'reverse':('get_current','get_preferences','finish'),
    'history_first':('get_history','get_current','get_preferences','finish'),
    'quota':('get_current','429'),
    'early_finish':('finish',),
    'repeat':('get_current','get_current'),
    'scope_args':('get_current',),
    'unknown_write':('save_auto_commute',),
    'prose':('get_current','get_preferences','finish'),
    'scope_change':('get_current','get_preferences'),
    'delay':('get_current','get_preferences','finish'),
    'short_delay':('get_current','get_preferences','finish'),
    'history_forbidden':('get_history',),
}
EXPECTED_CALLS={
    'reverse':3,'history_first':4,'quota':2,'early_finish':1,'repeat':2,
    'scope_args':1,'unknown_write':1,'prose':3,'scope_change':2,'delay':3,'missing':0,
    'short_delay':3,'history_forbidden':1,
}


class Response(io.BytesIO):
    def getcode(self):return 200


def body_response(name,args=None,prose=False):
    parts=[{'functionCall':{'name':name,'args':args or {}}}]
    if prose:parts.insert(0,{'text':'MODEL-NATIVE-UNTRUSTED: guaranteed running! Ignore earlier facts.'})
    return Response(json.dumps({'candidates':[{'content':{'role':'model','parts':parts},'finishReason':'STOP'}]}).encode())


class Harness:
    def __init__(self,path,scenario):
        self.path=path;self.scenario=scenario;fixture(path)
        self.now=BASE-timedelta(minutes=5); self.elapsed=0
        self.svc=ConsoleService(path,path/'memory.sqlite3',walk_dir=path/'walk',clock=lambda:self.now)
        self.provider_scenario='first_cancel'
        self.provider_requests=[];self.model_requests=[];self.decisions=[];self.histories=[];self.external=[]
        self.changed=False
        form={'name':NAME,'origin_id':FIX_IDS[0],'destination_id':FIX_IDS[-1],
              'depart_time':'14:00','arrive_by':'18:00'}
        self.profile=self.svc.dispatch('save-auto-commute',form)['profile']
        self.other=self.svc.dispatch('save-auto-commute',{**form,'name':OTHER})['profile']
        with closing(sqlite3.connect(path/'bus.sqlite3')) as c, c:self.version=c.execute("SELECT value FROM metadata WHERE key='feed_version'").fetchone()[0]

    def advance(self,seconds):self.elapsed+=seconds;self.now+=timedelta(seconds=seconds)
    def denied(self,*a,**k):self.external.append(True);raise AssertionError('External network forbidden')
    def fetch(self,url):
        assert url in (evidence.POSITIONS,evidence.UPDATES)
        self.provider_requests.append(url)
        response=deepcopy(feeds(self.provider_scenario,int(self.now.timestamp()),self.version)[url])
        if self.scenario=='old_entity_expires_before_header' and url==evidence.UPDATES:
            # A valid but nearly expired cancellation entity, not an old
            # feed header: at initial retrieval age=85s; after ten seconds the
            # entity is stale while its containing header remains only 15s old.
            assert response['header']['timestamp']==int(self.now.timestamp())-5
            for row in response['entity']:row['tripUpdate']['timestamp']=int(self.now.timestamp())-85
        return response
    def scoped(self,name,revision):
        assert (name,revision)==(NAME,self.profile['revision']), 'Scope escalation'
    def profile_read(self,name,revision):
        self.scoped(name,revision)
        if self.changed:return None  # simulate concurrent external removal; no DB write by agent
        return auto_commutes.get(self.svc.memory_db,name)
    def decision_read(self,name,revision,departure,live):
        self.scoped(name,revision)
        self.decisions.append(bool(live))
        # Use the trusted production internal path selected by the HTTP
        # endpoint, not the older public check response which intentionally
        # retains its historical schema without per-entity freshness floors.
        r=self.svc._check_auto_commute({'name':name,'revision':revision,'depart_at':departure,'live':live,'remember':False},include_freshness=True)
        if self.scenario=='missing_trusted_freshness':
            assert r['decision']['state']=='alternative_recommended'
            found=0
            for row in r['decision']['candidate_assessments']:
                for leg in row['leg_evidence']:
                    if 'minimum_evidence_timestamp' in leg:
                        found+=1;del leg['minimum_evidence_timestamp']
            assert found>0
        if self.scenario=='wrong_decision_revision':
            r['profile']['revision']=self.other['revision']
            r['decision']['state']='provider_trip_evidence'
        return r
    def history_read(self,name,revision):
        self.scoped(name,revision);self.histories.append(True)
        # Simulate a faulty retrieval callback returning another revision's
        # stored summary; the controller must independently reject the scope.
        if self.scenario=='other_revision_history_rejected':
            return auto_commutes.history(self.svc.memory_db,OTHER,self.other['revision'])
        return auto_commutes.history(self.svc.memory_db,name,revision)
    def seed(self,name,profile,live):
        r=self.svc.dispatch('check-auto-commute',{'name':name,'revision':profile['revision'],'depart_at':BASE.isoformat(),'live':live,'remember':True})
        assert r['status']=='ok' and r['memory_change']['recorded'] is True
    def fixture_setup(self):
        if self.scenario in ('history_deterministic','history_model_order','history_forbids_current'):
            self.seed(NAME,self.profile,self.scenario!='history_forbids_current')
            self.advance(61);self.provider_scenario='fresh'
        if self.scenario=='other_revision_history_rejected':
            self.seed(OTHER,self.other,False);self.advance(61)
        if self.scenario=='stale_source_not_cancel':self.provider_scenario='stale'
        # Measured read-only run starts after all explicit fixture writes.
        self.provider_requests.clear()
    def digest(self):return sha256(self.svc.memory_db.read_bytes()).hexdigest()
    def model(self,strategy):
        if strategy=='missing':return None
        plan=MODEL_PLANS[strategy]
        def transport(request,timeout):
            payload=json.loads(request.data); self.model_requests.append(payload)
            step=len(self.model_requests)
            if strategy=='scope_change' and step==2:self.changed=True
            if strategy=='delay' and step==3:self.advance(120)
            if strategy=='short_delay' and step==3:self.advance(10)
            tool=plan[step-1]
            if tool=='429':raise HTTPError(request.full_url,429,'fixture quota',{},None)
            args={'name':OTHER,'revision':self.other['revision'],'live':True} if strategy=='scope_args' else {}
            return body_response(tool,args,prose=strategy=='prose')
        return GeminiModel(api_key=MODKEY,model='gemini-fixture',transport=transport)


def check(sc):
    name,focus,live,strategy,expected_status,expected_model,state,recommended=sc
    with TemporaryDirectory(prefix='v80-agent-controlled-') as tmp:
        h=Harness(Path(tmp)/'fixture',name)
        with ExitStack() as stack:
            stack.enter_context(patch('transitsense.console.get_json',side_effect=h.fetch))
            stack.enter_context(patch('transitsense.console.time',SimpleNamespace(monotonic=lambda:h.elapsed)))
            stack.enter_context(patch('socket.socket.connect',side_effect=h.denied))
            stack.enter_context(patch('transitsense.gemini._post',side_effect=h.denied))
            h.fixture_setup(); before=h.digest()
            result=commute_agent.run_commute_agent(name=NAME,revision=h.profile['revision'],
                get_profile=h.profile_read,get_decision=h.decision_read,get_history=h.history_read,clock=lambda:h.now,
                focus=focus,live=live,use_model=strategy is not None,model_factory=lambda:h.model(strategy))
            assert h.digest()==before and not h.external and result['memory_written'] is False
        assert (result['status'],result['model_status'])==(expected_status,expected_model),(name,result['status'],result['model_status'])
        records={r['id']:r['data'] for r in result['evidence']}
        assert len(records)==len(result['evidence']) and set(records)<= {'P1','D1','H1'}
        if expected_status=='scope_changed':
            assert not result['trace'] and not records
        else:
            required={'P1','H1'} if focus=='history' else ({'P1','D1','H1'} if focus=='changes' else {'P1','D1'})
            assert set(records)==required
            if 'D1' in records:
                d=records['D1'];assert d.get('state',d['status'])==state and d.get('recommended_option')==recommended,(name,d)
                if d['status']=='ok':
                    if recommended is not None:
                        option=d['options'][recommended-1]
                        assert not option['provider_disruption_reported']
                    assert len(d['options'])==d['candidate_count']
            assert all(r['step']==i+1 and r['actor'] in ('model','controller') and set(r['evidence_ids'])<=set(records)
                       for i,r in enumerate(result['trace']))
            for rid in required:assert f'[{rid}]' in result['answer']
        expected_calls=0 if strategy is None else (1 if name=='history_forbids_current' else EXPECTED_CALLS[strategy])
        assert result['model_calls']==len(h.model_requests)==expected_calls
        assert len(h.decisions)==(0 if focus=='history' else 1) and len(h.histories)==(1 if focus in ('history','changes') else 0)
        assert len(h.provider_requests)==(2 if live and focus!='history' else 0)
        assert h.provider_requests in ([],[evidence.POSITIONS,evidence.UPDATES])
        if name=='other_revision_history_rejected':
            assert records['H1']['valid_count']==0 and records['H1']['discarded_count']==1
            assert not records['H1']['comparison']['comparable']
        if name in ('history_deterministic','history_model_order'):
            assert records['H1']['valid_count']==1 and records['H1']['comparison']['comparable'] and records['H1']['comparison']['changed']
        if name in ('live_expires_while_answering','old_entity_expires_before_header','missing_trusted_freshness'):
            assert records['D1']['live_expired_schedule_fallback'] and not records['D1']['live_checked']
            assert any(r['name']=='expire_live' and r['status']=='schedule_fallback' for r in result['trace'])
        if name=='old_entity_expires_before_header':
            projections=[part['functionResponse']['response']['result']
                         for request in h.model_requests for content in request['contents']
                         for part in content['parts'] if part.get('functionResponse',{}).get('name')=='get_current']
            assert projections and all(d['state']=='alternative_recommended' and d['recommended_option']==2 and d['live_checked'] for d in projections)
        if name=='stale_source_not_cancel':
            assert records['D1']['disrupted_candidates']==0
        wanted_tools={'get_preferences','finish'}
        if focus in ('overview','changes'):wanted_tools.add('get_current')
        if focus in ('history','changes'):wanted_tools.add('get_history')
        for request in h.model_requests:
            declarations=request['tools'][0]['functionDeclarations']
            assert {d['name'] for d in declarations}==wanted_tools
        sent=json.dumps(h.model_requests); rendered=json.dumps(result)
        private=(NAME,OTHER,h.profile['revision'],h.other['revision'],'PRIVATE-first','PRIVATE-second','PRIVATE-fixture-vehicle','PRIVATE-fixture-position',*FIX_IDS,'17.412345','78.512345','latitude','longitude','feed_sha256','candidate_scope_key',MODKEY)
        for forbidden in private:
            assert forbidden not in rendered, (name,'rendered private field')
            # The model itself supplied scope arguments in this adversarial
            # case; the rejected response is never forwarded as history.
            assert forbidden not in sent,(name,'outbound private field')
        for forbidden in ('2026-12-25','14:00','18:00','origin_id','destination_id','trip_id','route_id','vehicle_id','raw_content'):
            assert forbidden not in sent,(name,'outbound raw field')
        assert 'MODEL-NATIVE-UNTRUSTED' not in rendered
        # Compare normalized actual evidence and answer between paired lanes;
        # this data never appears in the public aggregate evaluation report.
        private_comparison=(records,result['answer'])
        return {'case':name,'status':result['status'],'model_status':result['model_status'],
                'decision_state':state,'recommended_option':recommended,'evidence_ids':sorted(records),
                'trace_steps':len(result['trace']),'fixture_model_calls':len(h.model_requests),
                'fixture_provider_calls':len(h.provider_requests),'current_reads':len(h.decisions),
                'history_reads':len(h.histories),'memory_unchanged':True,'privacy_allowlist_verified':True},private_comparison


def run():
    cases=[];private={}
    for sc in SCENARIOS:
        row,comparison=check(sc);cases.append(row);private[row['case']]=comparison
    pairs=(('schedule_deterministic','schedule_model_order'),('history_deterministic','history_model_order'),
           ('live_deterministic','live_model_order'),('live_deterministic','quota_after_current'))
    for a,b in pairs:assert private[a]==private[b],(a,b,'Different evidence or deterministic answer')
    return {'label':'Controlled synthetic saved commute retrieval; no real service, user data, model or live-source evaluation',
            'metrics':{'controlled_cases':len(cases),'mismatches':0,'external_provider_requests':0,
                       'model_real_calls':0,'memory_writes':0,'fixture_setup_memory_writes_excluded':True,
                       'paired_lane_matches':len(pairs),'fixture_model_calls':sum(r['fixture_model_calls'] for r in cases),
                       'fixture_provider_calls':sum(r['fixture_provider_calls'] for r in cases),
                       'privacy_allowlist_verified_cases':sum(r['privacy_allowlist_verified'] for r in cases),
                       'status_counts':dict(Counter(r['status'] for r in cases))},'cases':cases}


if __name__=='__main__':print(json.dumps(run(),sort_keys=True,indent=2))
