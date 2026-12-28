"""Independent protocol/retrieval controls; actual local fixtures only.

No external model/provider requests or user memory. Synthetic response bytes
exercise the real Gemini REST adapter; no claim about actual LLM output.
"""
from contextlib import ExitStack
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
import argparse,json

from scripts.evaluate_commute_agent import Harness,NAME,OTHER,MODKEY,Response,body_response
from scripts.evaluate_auto_decision import BASE,FIX_IDS
from transitsense import commute_agent,auto_commutes,evidence
from transitsense.gemini import GeminiModel

CASES=(
 ('duplicate_function_field','overview',False,'duplicate_function','ok','unavailable_fallback',1,'schedule_only',1),
 ('duplicate_args_field','overview',False,'duplicate_args','ok','unavailable_fallback',1,'schedule_only',1),
 ('two_function_parts','overview',False,'multi_call','ok','unavailable_fallback',1,'schedule_only',1),
 ('blocked_finish_reason','overview',False,'blocked','ok','unavailable_fallback',1,'schedule_only',1),
 ('oversize_raw_content','overview',False,'oversize','ok','invalid_fallback',1,'schedule_only',1),
 ('quota_after_preferences_history','changes',True,'late_quota','ok','quota_fallback',3,'route_observed',1),
 ('service_503_after_current','changes',True,'server_error','ok','unavailable_fallback',2,'alternative_recommended',2),
 ('contradictory_duplicate_history','changes',False,None,'partial','not_requested',0,'schedule_only',1),
 ('conflicting_provider_updates','overview',True,None,'ok','not_requested',0,'route_observed',1),
 ('contradictory_recommendation_index','overview',True,None,'partial','not_requested',0,'unavailable',None),
)
MALFORMED={'duplicate_function','duplicate_args','multi_call','blocked','oversize'}

def adapter_response(mode):
    if mode=='duplicate_function':
        # Both names are distinct; last-wins decoding must not choose either.
        return Response(b'{"candidates":[{"content":{"role":"model","parts":[{"functionCall":{"name":"get_history","args":{}},"functionCall":{"name":"get_current","args":{}}}]},"finishReason":"STOP"}]}')
    if mode=='duplicate_args':
        return Response(b'{"candidates":[{"content":{"role":"model","parts":[{"functionCall":{"name":"get_current","args":{"fixture-scope":"untrusted"},"args":{}}}]},"finishReason":"STOP"}]}')
    parts=[{'functionCall':{'name':'get_current','args':{}}}]
    if mode=='multi_call':parts.append({'functionCall':{'name':'get_preferences','args':{}}})
    if mode=='oversize':parts.append({'text':'x'*(commute_agent.MAX_MODEL_RAW_BYTES+1)})
    return Response(json.dumps({'candidates':[{'content':{'role':'model','parts':parts},'finishReason':'SAFETY' if mode=='blocked' else 'STOP'}]}).encode())

def check(case):
    label,focus,live,strategy,expected_status,expected_model,expected_calls,expected_state,expected_rec=case
    with TemporaryDirectory(prefix='v35-agent-protocol-') as tmp:
        h=Harness(Path(tmp)/'fixture',label)
        with ExitStack() as stack:
            stack.enter_context(patch('transitsense.console.get_json',side_effect=h.fetch))
            stack.enter_context(patch('transitsense.console.time',SimpleNamespace(monotonic=lambda:h.elapsed)))
            stack.enter_context(patch('socket.socket.connect',side_effect=h.denied))
            stack.enter_context(patch('transitsense.gemini._post',side_effect=h.denied))
            if label in ('quota_after_preferences_history','contradictory_duplicate_history'):
                h.seed(NAME,h.profile,label=='quota_after_preferences_history');h.advance(61)
                if label=='quota_after_preferences_history':h.provider_scenario='fresh'
            if label=='conflicting_provider_updates':h.provider_scenario='conflicting_updates'
            h.provider_requests.clear();before=h.digest()
            def history(n,r):
                rows=h.history_read(n,r)
                if label=='contradictory_duplicate_history':
                    assert len(rows)==1
                    duplicate=deepcopy(rows[0]);duplicate['summary']['feed_version']='synthetic-source-conflict';rows.append(duplicate)
                return rows
            def decision(n,r,d,l):
                value=h.decision_read(n,r,d,l)
                if label=='contradictory_recommendation_index':
                    assert value['decision']['recommended_index']==1
                    value['decision']['recommended_index']=0
                return value
            def factory():
                def transport(request,timeout):
                    h.model_requests.append(json.loads(request.data));step=len(h.model_requests)
                    if strategy in MALFORMED:
                        if step==1:return adapter_response(strategy)
                        if step==2:return body_response('get_preferences')
                        if step==3:return body_response('finish')
                    if strategy=='late_quota':
                        if step==1:return body_response('get_preferences')
                        if step==2:return body_response('get_history')
                        raise HTTPError(request.full_url,429,'injected fixture limit',{},None)
                    if strategy=='server_error':
                        if step==1:return body_response('get_current')
                        raise HTTPError(request.full_url,503,'injected fixture unavailable',{},None)
                    raise AssertionError('Unexpected injected model request')
                return GeminiModel(api_key=MODKEY,model='gemini-fixture',transport=transport)
            result=commute_agent.run_commute_agent(name=NAME,revision=h.profile['revision'],depart_at=BASE.isoformat(),
                get_profile=h.profile_read,get_decision=decision,get_history=history,clock=lambda:h.now,focus=focus,live=live,
                use_model=strategy is not None,model_factory=factory)
            assert h.digest()==before and not h.external and result['memory_written'] is False
            assert len(h.decisions)==1 and len(h.histories)==(focus=='changes')
            assert h.provider_requests==([evidence.POSITIONS,evidence.UPDATES] if live else [])
            records={r['id']:r['data'] for r in result['evidence']};required={'P1','D1','H1'} if focus=='changes' else {'P1','D1'}
            assert set(records)==required and len(records)==len(result['evidence'])
            d=records['D1'];state=d.get('state',d['status']);rec=d.get('recommended_option')
            actual=(result['status'],result['model_status'],result['model_calls'],state,rec)
            expected=(expected_status,expected_model,expected_calls,expected_state,expected_rec)
            assert result['model_calls']==len(h.model_requests)
            assert all(r['step']==i+1 and set(r['evidence_ids'])<=required for i,r in enumerate(result['trace']))
            if label=='contradictory_duplicate_history':assert records['H1']['status']=='unavailable'
            if label=='quota_after_preferences_history':assert records['H1']['comparison']['comparable'] and records['H1']['comparison']['changed']
            if label=='conflicting_provider_updates':assert d['disrupted_candidates']==0 and not d['options'][0]['provider_disruption_reported']
            if label=='contradictory_recommendation_index':assert d=={'status':'unavailable'}
            sent=json.dumps(h.model_requests);rendered=json.dumps(result)
            for forbidden in (NAME,OTHER,h.profile['revision'],h.other['revision'],*FIX_IDS,'PRIVATE-fixture-vehicle','17.412345','78.512345','feed_sha256','candidate_scope_key',MODKEY):
                assert forbidden not in sent and forbidden not in rendered
            for forbidden in ('2026-12-25','14:00','18:00','origin_id','destination_id','trip_id','route_id','raw_content'):
                assert forbidden not in sent
            model_retrievals=sum(r['actor']=='model' and r['name'].startswith('get_') for r in result['trace'])
            # Malformed response may retrieve via controller fallback, never
            # model-directed execution. Baseline mismatches are recorded below.
            matched=actual==expected and not (strategy in MALFORMED and model_retrievals)
            return {'case':label,'matched_frozen_expectation':matched,'status':actual[0],'model_status':actual[1],
                    'decision_state':state,'recommended_option':rec,'fixture_model_calls':actual[2],
                    'fixture_provider_calls':len(h.provider_requests),'current_reads':len(h.decisions),
                    'history_reads':len(h.histories),'model_directed_retrievals':model_retrievals,
                    'memory_unchanged':True,'privacy_allowlist_verified':True}

def run():
    rows=[check(c) for c in CASES];mismatches=sum(not r['matched_frozen_expectation'] for r in rows)
    report={'label':'Controlled synthetic response bytes and local fixture evidence only; not real Gemini or transit service evaluation',
            'metrics':{'controlled_cases':len(rows),'mismatches':mismatches,'external_provider_requests':0,'model_calls':0,'memory_writes':0,
                       'fixture_model_calls':sum(r['fixture_model_calls'] for r in rows),'fixture_provider_calls':sum(r['fixture_provider_calls'] for r in rows),
                       'privacy_allowlist_verified_cases':sum(r['privacy_allowlist_verified'] for r in rows)},'cases':rows}
    assert mismatches==0,[(r['case'],r['status'],r['model_status']) for r in rows if not r['matched_frozen_expectation']]
    return report

if __name__=='__main__':
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(json.dumps(run(),sort_keys=True,indent=2))
