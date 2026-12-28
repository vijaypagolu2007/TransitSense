"""Synthetic bus planner HTTP and geometry proof checks."""
from contextlib import ExitStack, closing
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from scripts.fixture_checks import check_shape
from scripts.evaluate_auto_decision import fixture, FIX_IDS, BASE
from scripts.evaluate_point_bus_auto import metres, coords, ro
from transitsense.console import ConsoleService
import re
import socket
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler
from scripts.evaluate_point_bus_auto import verify_result
from scripts.ui_fixture import server_context

TIMEOUT=35
METRICS=('returned_options','verified_direct_options','verified_transfer_options',
         'deadline_fitting_options','verified_gtfs_legs','directed_walk_edge_occurrences',
         'published_shape_legs','indexed_stops_only_legs','exact_stop_zero_walk_endpoints')
COUNTS=(*METRICS,'candidate_access_count','candidate_egress_count','graph_calls','pair_checks')

class GateError(Exception):
    """Fixed safe error code only."""


def digest(obj):
    return sha256(json.dumps(obj,sort_keys=True,separators=(',',':'),
                            ensure_ascii=True,allow_nan=False).encode('ascii')).hexdigest()


def paths_for(index,walk,shape):
    return (Path(index)/'bus.sqlite3',Path(walk)/'walk.sqlite3',Path(shape)/'bus-shapes.sqlite3')


def resolve(call,endpoint):
    r=call('point-catalog',{'query':endpoint['name'],'limit':20})
    if r.get('status')!='ok':raise GateError('catalogue_unavailable')
    matches=[x for x in r['candidates'] if all(x.get(k)==endpoint[k]
                for k in ('name','kind','entry_type','coordinate_basis'))]
    if len(matches)!=1 or digest(matches[0])!=endpoint['resolved_endpoint_sha256']:
        raise GateError('endpoint_scope_mismatch')
    return {k:matches[0][k] for k in ('name','lat','lon')}


def prove(result,bus,graph,shapes,a,b,case):
    if not __debug__:raise GateError("proof_assertions_disabled")
    # The existing independent evaluator checks exact dated nonfrequency SQL
    # legs, directed OSM node chains, timing, transfers and deadline ranking.
    # In addition validate all delivered map shapes against the sidecar bytes.
    if result.get('status') not in ('ok','no_route','partial_no_option'):
        raise GateError('planner_scope_unavailable')
    coverage=result['coverage']
    if coverage.get('snap_screening') is not True or result.get('saved_profile') is not False:
        raise GateError('planner_scope_mismatch')
    proof=verify_result(result,bus,graph,a,b,datetime.fromisoformat(case['depart_at']),
                        datetime.fromisoformat(case['arrive_by']),case['allow_transfer'])
    proof['published_shape_legs']=proof['indexed_stops_only_legs']=0
    for journey in result['journeys']:
        for leg in journey['legs']:
            geo=leg.get('geometry') or {}
            if geo.get('type') not in ('gtfs_shape','stop_sequence_schematic'):
                raise GateError('unexpected_geometry_type')
            witness=check_shape(leg,bus,shapes)
            if witness['type']=='published_shape':
                if not (2<=len(geo['path']) and
                        metres(coords(geo['path'][0]),coords(geo['points'][0]))<=101 and
                        metres(coords(geo['path'][-1]),coords(geo['points'][-1]))<=101):
                    raise GateError('shape_endpoint_mismatch')
                proof['published_shape_legs']+=1
            else:
                proof['indexed_stops_only_legs']+=1
    proof['source_proof_complete']=True  # every returned option, not completeness of search
    return proof


def run_case(case,paths):
    """One bounded synthetic local memory directory and synthetic schedule."""
    attempts=[]
    def deny(*a,**kw):
        attempts.append(True)
        raise GateError('unpermitted_external_or_memory_access')
    connect=socket.socket.connect
    addrinfo=socket.getaddrinfo
    def local_connect(sock,address):
        if not isinstance(address,tuple) or address[0]!='127.0.0.1':return deny()
        return connect(sock,address)
    def local_getaddrinfo(host,*a,**kw):
        if host!='127.0.0.1':return deny()
        return addrinfo(host,*a,**kw)
    with TemporaryDirectory(prefix='synthetic-planner-') as tmp,ExitStack() as stack:
        mem=Path(tmp)/'never-created.sqlite3'
        stack.enter_context(patch('socket.socket.connect',local_connect))
        stack.enter_context(patch('socket.socket.connect_ex',side_effect=deny))
        stack.enter_context(patch('socket.getaddrinfo',local_getaddrinfo))
        for target in ('transitsense.console.get_json','transitsense.live.get_json',
                       'transitsense.auto_commutes.save','transitsense.auto_commutes.record'):
            stack.enter_context(patch(target,side_effect=deny))
        svc=ConsoleService(paths[0].parent,mem,walk_dir=paths[1].parent,shape_dir=paths[2].parent,
                           model_factory=deny,live_factory=deny)
        origin=stack.enter_context(server_context(svc))
        local_http=build_opener(ProxyHandler({}))
        with local_http.open(origin+'/',timeout=10) as r:
            page=r.read().decode()
        match=re.search(r'<meta\s+name="transitsense-token"\s+content="([^"]+)"',page)
        if match is None:raise GateError('local_token_unavailable')
        token=match.group(1)
        def call(action,payload):
            req=Request(origin+'/api/'+action,data=json.dumps(payload).encode(),headers={
                'Origin':origin,'Content-Type':'application/json','X-TransitSense-Token':token})
            try:
                with local_http.open(req,timeout=25) as r:return json.load(r)
            except HTTPError as exc:
                with exc:
                    if exc.code==503 and action=='auto-point-bus':
                        body=json.load(exc)
                        if body.get('status')=='unavailable':return {'status':'unavailable'}
                raise GateError('local_http_rejected') from None
        a,b=(resolve(call,case[k]) for k in ('origin','destination'))
        request={'origin':a,'destination':b,**{k:case[k] for k in
                 ('depart_at','arrive_by','allow_transfer','snap_screening')}}
        start=time.monotonic()
        result=call('auto-point-bus',request)
        elapsed=round(time.monotonic()-start,3)
        if attempts or mem.exists() or svc._source_cache:raise GateError('offline_or_readonly_invariant_failed')
        if result.get('status')=='unavailable':
            proof={'status':'unavailable','returned_options':0,'source_proof_complete':False}
        else:
            with (closing(ro(paths[0])) as bus,closing(ro(paths[1])) as graph,
                  closing(ro(paths[2])) as shapes):
                proof=prove(result,bus,graph,shapes,a,b,case)
        if attempts or mem.exists() or svc._source_cache:raise GateError('offline_or_readonly_invariant_failed')
        return {'case':case['case'],'cohort':case['cohort'],'allow_transfer':case['allow_transfer'],
                'elapsed_seconds':elapsed,**proof}


def validate_row(row,case):
    """Allowlist the child result; malformed/extra fields fail closed."""
    if type(row) is not dict or row.get('case')!=case['case'] or row.get('cohort')!=case['cohort']:
        raise GateError('case_scope_mismatch')
    base={'case','cohort','status'}
    if row.get('status') in ('verification_failed','timeout'):
        if set(row)!=base:raise GateError('bad_child_report')
        return dict(row)
    common=base|{'allow_transfer','elapsed_seconds','source_proof_complete','returned_options'}
    if row.get('status')=='unavailable':
        if set(row)!=common or row['source_proof_complete'] is not False or type(row['returned_options']) is not int or row['returned_options']!=0:
            raise GateError('bad_child_report')
    elif row.get('status') in ('ok','no_route','partial_no_option'):
        if set(row)!=common|set(COUNTS)|{'search_truncated','mapped_walk_metres'} or row['source_proof_complete'] is not True:
            raise GateError('bad_child_report')
        if type(row['search_truncated']) is not bool or (row['status']=='partial_no_option' and not row['search_truncated']):
            raise GateError('bad_child_report')
        limits={k:10**6 for k in COUNTS}
        limits.update(returned_options=3,verified_direct_options=3,verified_transfer_options=3,
                      deadline_fitting_options=3,verified_gtfs_legs=6,published_shape_legs=6,
                      indexed_stops_only_legs=6,exact_stop_zero_walk_endpoints=6,
                      candidate_access_count=3,candidate_egress_count=3,graph_calls=24,pair_checks=3)
        if any(type(row[k]) is not int or not 0<=row[k]<=limits[k] for k in COUNTS):
            raise GateError('bad_count')
        n=row['returned_options']
        if ((row['status']=='ok')!=(n>0) or n!=row['verified_direct_options']+row['verified_transfer_options']
                or row['verified_gtfs_legs']!=n+row['verified_transfer_options']
                or row['verified_gtfs_legs']!=row['published_shape_legs']+row['indexed_stops_only_legs']
                or row['deadline_fitting_options']>n or row['exact_stop_zero_walk_endpoints']>2*n
                or row['verified_transfer_options'] and not case['allow_transfer']):
            raise GateError('bad_count_relationship')
        v=row['mapped_walk_metres']
        if type(v) not in (int,float) or not math.isfinite(v) or not 0<=v<=20_000:
            raise GateError('bad_walk_distance')
    else:raise GateError('bad_child_status')
    if row['allow_transfer'] is not case['allow_transfer']:
        raise GateError('case_scope_mismatch')
    elapsed=row['elapsed_seconds']
    if type(elapsed) not in (int,float) or not math.isfinite(elapsed) or not 0<=elapsed<=TIMEOUT:
        raise GateError('bad_elapsed')
    return dict(row)


def summarize(rows,cases):
    if len(rows)!=len(cases):raise GateError('missing_cases')
    rows=[validate_row(r,c) for r,c in zip(rows,cases)]
    def counts(sub):
        return {'cases':len(sub),'supported':sum(r['status']=='ok' for r in sub),
                'unsupported':sum(r['status'] in ('no_route','partial_no_option') for r in sub),
                'unavailable':sum(r['status']=='unavailable' for r in sub),
                'verification_failed':sum(r['status']=='verification_failed' for r in sub),
                'timeout':sum(r['status']=='timeout' for r in sub),
                'deadline_fitting_cases':sum(r.get('deadline_fitting_options',0)>0 for r in sub),
                'partial_searches':sum(r.get('search_truncated') is True for r in sub)}
    metrics=counts(rows)
    metrics.update({k:sum(r.get(k,0) for r in rows) for k in METRICS})
    return rows,metrics,{c:counts([r for r in rows if r['cohort']==c]) for c in ('landmark','exact_stop')}



class SyntheticPlannerTests(unittest.TestCase):
    def setUp(self):
        self.cases = [
            {"case": f"{prefix}{i:02d}", "cohort": cohort, "allow_transfer": i % 2 == 0}
            for prefix, cohort in (("L", "landmark"), ("E", "exact_stop"))
            for i in range(1, 7)
        ]
        self.case = self.cases[0] | {"origin": {
            "name": "Fictional test hall", "kind": "landmark", "entry_type": "test",
            "coordinate_basis": "fixture", "resolved_endpoint_sha256": "mismatched"
        }}

    def zero(self,case=None):
        case=case or self.case
        return {'case':case['case'],'cohort':case['cohort'],'status':'partial_no_option',
                'allow_transfer':case['allow_transfer'],'elapsed_seconds':0.2,
                'source_proof_complete':True,'search_truncated':True,'mapped_walk_metres':0,
                **{k:0 for k in COUNTS}}

    def test_no_extra_raw_fields_or_inconsistent_counts(self):
        row=self.zero();self.assertEqual(validate_row(row,self.case),row)
        for extra in ({'raw_position':[]},{'returned_options':1},{'verified_gtfs_legs':1},
                      {'graph_calls':25},{'pair_checks':4},{'search_truncated':False},
                      {'elapsed_seconds':float('nan')},{'source_proof_complete':False},
                      {'allow_transfer':True},{'case':'E06'}):
            with self.subTest(extra=extra),self.assertRaises(GateError):
                validate_row(row|extra,self.case)

    def test_missing_or_changed_endpoint_never_substituted(self):
        e=self.case['origin']
        row={k:e[k] for k in ('name','kind','entry_type','coordinate_basis')}|{'lat':17.4,'lon':78.5}
        with self.assertRaises(GateError):resolve(lambda *_:{'status':'ok','candidates':[row]},e)
        e2=e|{'resolved_endpoint_sha256':digest(row)}
        self.assertEqual(resolve(lambda *_:{'status':'ok','candidates':[row]},e2),{'name':row['name'],'lat':17.4,'lon':78.5})
        with self.assertRaises(GateError):resolve(lambda *_:{'status':'ok','candidates':[row,row]},e2)

    def test_aggregate_keeps_failed_and_negative_denominator(self):
        rows=[self.zero(c) for c in self.cases]
        rows[0]={'case':'L01','cohort':'landmark','status':'timeout'}
        _,m,cohorts=summarize(rows,self.cases)
        self.assertEqual((m['cases'],m['unsupported'],m['timeout']),(12,11,1))
        self.assertEqual((cohorts['landmark']['cases'],cohorts['landmark']['unsupported']),(6,5))
        with self.assertRaises(GateError):summarize(rows[:-1],self.cases)

    def test_real_local_http_fixture_and_corrupted_geometry_rejected(self):
        with TemporaryDirectory() as d:
            root=Path(d)/'fixture';fixture(root)
            shapes=root/'shape';shapes.mkdir()
            with closing(sqlite3.connect(shapes/'bus-shapes.sqlite3')) as c, c:c.execute('CREATE TABLE marker(x)')
            paths=paths_for(root,root/'walk',shapes)
            service=ConsoleService(root,root/'no-memory.sqlite3',walk_dir=root/'walk',shape_dir=shapes)
            def e(name):
                r=service.dispatch('point-catalog',{'query':name,'limit':20})
                row=next(x for x in r['candidates'] if x['name']==name and x['entry_type']=='indexed_bus_stop')
                return {k:row[k] for k in ('name','kind','entry_type','coordinate_basis')}|{'resolved_endpoint_sha256':digest(row)}
            case={'case':'E01','cohort':'exact_stop','origin':e(FIX_IDS[0]),'destination':e(FIX_IDS[-1]),
                  'depart_at':BASE.isoformat(),'arrive_by':BASE.replace(hour=18).isoformat(),
                  'allow_transfer':True,'snap_screening':True}
            row=run_case(case,paths)
            self.assertEqual(row['status'],'ok',row)
            self.assertGreater(row['returned_options'],0)
            self.assertEqual(row['verified_gtfs_legs'],row['indexed_stops_only_legs'])
            self.assertFalse((root/'no-memory.sqlite3').exists())
            a,b=[resolve(service.dispatch,case[k]) for k in ('origin','destination')]
            result=service.dispatch('auto-point-bus',{'origin':a,'destination':b,**{k:case[k] for k in ('depart_at','arrive_by','allow_transfer','snap_screening')}})
            corrupted=deepcopy(result);corrupted['journeys'][0]['legs'][0]['geometry']['path']=[a,b]
            with closing(ro(paths[0])) as bus,closing(ro(paths[1])) as graph,closing(ro(paths[2])) as shape:
                with self.assertRaises((AssertionError,GateError)):prove(corrupted,bus,graph,shape,a,b,case)


if __name__=='__main__':unittest.main()
