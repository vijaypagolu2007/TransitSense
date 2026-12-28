"""Actual app JS + localhost stop board. No CSS/layout/screen-reader claim.
Browser gate is separate. Explicit fresh/stale/malformed synthetic source cases.
"""
from pathlib import Path
import sys,json
from tempfile import TemporaryDirectory
sys.path[:0]=[str(Path(__file__).resolve().parents[1]),str(Path(__file__).resolve().parents[1]/'tests')]
from verify_ui import run_node
from test_v20_board_qa import board_fixture,EPOCH
from transitsense import evidence

if __name__=='__main__':
    rows=[]
    for scenario in ('fresh','stale','malformed'):
        with board_fixture() as (svc,up,calls),TemporaryDirectory() as tmp:
            if scenario=='stale':up[evidence.UPDATES]['header']['timestamp']=EPOCH-900
            if scenario=='malformed':up[evidence.UPDATES]['header']={}
            run_node(svc,'board-'+scenario,Path(tmp))
            assert not svc.memory_db.exists();assert set(calls)=={evidence.POSITIONS,evidence.UPDATES};assert len(calls)==2
            rows.append({'case':scenario,'status':'pass','controlled_provider_calls':len(calls),'memory_created':False,'real_provider_calls':0,'model_calls':0})
    print(json.dumps(rows))
