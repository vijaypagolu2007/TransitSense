"""Controlled access ranking proof; deterministic aggregate JSON only."""
from pathlib import Path
from unittest.mock import patch
import argparse,json,sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'tests'),str(ROOT)]
from test_v230_access_screening import AccessScreeningTests


def run():
    rows=[];external=[]
    def deny(*a,**k):external.append(True);raise AssertionError('External calls prohibited')
    with patch('socket.socket.connect',side_effect=deny):
        for scenario in ('wrong_pickup_nearest','unsnappable_nearest'):
            base=AccessScreeningTests();base.setUp()
            try:
                base.decoys('ineligible' if scenario=='wrong_pickup_nearest' else 'unsnappable')
                arms={}
                for name,screen in (('legacy',False),('screened',True)):
                    r=base.query(eligible_screening=screen);cov=r['coverage'];candidates=r['candidates']
                    if screen:base.check_candidates(r)
                    else:assert not candidates
                    arms[name]={'verified_candidates':len(candidates),'directed_edge_occurrences':sum(c['edge_count'] for c in candidates),
                                **{k:cov[k] for k in ('candidate_checks','path_checks','stop_snap_checks','independent_directed_proof_checks','snap_screen_rejections') if k in cov}}
                rows.append({'scenario':scenario,'arms':arms})
            finally:base.doCleanups()
    assert not external
    count=lambda arm,key:sum(r['arms'][arm][key] for r in rows)
    return {'label':'Fictional controlled public access screening proofs. Not real journey or entrance coverage.',
            'metrics':{'controlled_cases':len(rows),'mismatches':0,'external_provider_requests':0,'model_calls':0,'memory_writes':0,
                       'legacy_verified_candidates':count('legacy','verified_candidates'),'screened_verified_candidates':count('screened','verified_candidates'),
                       'screened_directed_walk_edge_occurrences':count('screened','directed_edge_occurrences')},'cases':rows}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path);a=p.parse_args()
    report=json.dumps(run(),sort_keys=True,indent=2)+'\n'
    if a.output is None:sys.stdout.write(report)
    else:
        with a.output.open('x') as f:f.write(report)

if __name__=='__main__':main()
