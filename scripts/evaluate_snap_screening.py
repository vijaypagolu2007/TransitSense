"""Deterministic controlled proof checks; no benchmark timing or live claims."""
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
import argparse,json,sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'tests'),str(ROOT)]
from test_v130_snap_screening import SnapScreeningTests,fixture
from scripts.evaluate_point_bus_auto import ro,verify_result
from transitsense import point_bus_auto


def run():
    result=[];external=[]
    def deny(*a,**k):external.append(True);raise AssertionError('External calls prohibited')
    with patch('socket.socket.connect',side_effect=deny):
        for case in ('rank_11_connected','reverse_access','reverse_transfer','exact_stops'):
            f=SnapScreeningTests();f.setUp()
            try:
                origin,destination=fixture.ORIGIN,fixture.DEST;allow=case in ('reverse_transfer','exact_stops')
                if case in ('rank_11_connected','reverse_access'):f.decoys()
                if case=='reverse_access':f.base.graph=f.base.make_graph(reverse_access=True)
                if case=='reverse_transfer':f.base.graph=f.base.make_graph(reverse_transfer=True)
                if case=='exact_stops':
                    origin=dict(zip(('lat','lon'),fixture.STOPS['O']));destination=dict(zip(('lat','lon'),fixture.STOPS['D']))
                arms={}
                with closing(ro(f.base.graph.path)) as gc:
                    for name,screen in (('legacy',False),('screened',True)):
                        deadline=fixture.AT+timedelta(hours=4)
                        r=point_bus_auto.plan(f.conn,f.base.graph,origin,destination,fixture.AT,deadline,allow_transfer=allow,snap_screening=screen)
                        proof=verify_result(r,f.conn,gc,origin,destination,fixture.AT,deadline,allow)
                        cov=r['coverage']
                        arms[name]={**proof,**{k:cov[k] for k in ('snap_probes','snap_cache_hits','snap_screen_rejections') if k in cov}}
                assert arms['screened']['returned_options']==(1 if case in ('rank_11_connected','exact_stops') else 0)
                assert arms['legacy']['returned_options']==(1 if case=='exact_stops' else 0)
                if case=='rank_11_connected':assert arms['screened']['graph_calls']<arms['legacy']['graph_calls']
                if case=='exact_stops':assert arms['screened']['exact_stop_zero_walk_endpoints']==2
                result.append({'case':case,'arms':arms})
            finally:f.doCleanups()
    assert not external
    verified=lambda arm,key:sum(row['arms'][arm][key] for row in result)
    return {'label':'Fictional controlled graph/schedule proofs, no real coverage or latency claim',
            'metrics':{'controlled_cases':len(result),'mismatches':0,'external_provider_requests':0,'model_calls':0,'memory_writes':0,
                       'legacy_verified_options':verified('legacy','returned_options'), 'screened_verified_options':verified('screened','returned_options'),
                       'legacy_graph_calls':verified('legacy','graph_calls'),'screened_graph_calls':verified('screened','graph_calls'),
                       'screened_verified_gtfs_legs':verified('screened','verified_gtfs_legs'),
                       'screened_directed_walk_edge_occurrences':verified('screened','directed_walk_edge_occurrences')},'cases':result}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path);a=p.parse_args()
    rendered=json.dumps(run(),sort_keys=True,indent=2)+'\n'
    if a.output is None:
        sys.stdout.write(rendered)
    else:
        with a.output.open('x') as f:f.write(rendered)

if __name__=='__main__':main()
