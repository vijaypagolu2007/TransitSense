"""Actual app JS+loopback V23 explicit access screening; no CSS/layout claim."""
from pathlib import Path
import json,sys
from tempfile import TemporaryDirectory
sys.path[:0]=[str(Path(__file__).resolve().parents[1]),str(Path(__file__).resolve().parents[1]/'tests')]
from verify_ui import run_node
from test_v15_access_qa import access_fixture
if __name__=='__main__':
    with access_fixture() as (svc,f,calls),TemporaryDirectory() as tmp:
        run_node(svc,'access-screening',Path(tmp));assert not calls and not svc.memory_db.exists()
    print(json.dumps({'status':'pass','explicit_screened_requests':2,'provider_calls':0,'memory_created':False,'no_implicit_plan':True}))
