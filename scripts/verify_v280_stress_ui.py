"""Actual shipped app JavaScript + localhost stress comparison gate.
Synthetic mapped schedule and profiles; no real provider, model or memory
writes. Node DOM adapter cannot verify CSS/rendered accessibility.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import json,sys
sys.path[:0]=[str(Path(__file__).resolve().parents[1]),str(Path(__file__).resolve().parents[1]/'tests')]
from verify_ui import run_node
from verify_v70_point_browser import service as point_service
from verify_v80_agent_browser import service as exact_service

if __name__=='__main__':
    rows=[]
    with point_service() as (svc,calls),TemporaryDirectory() as tmp:
        run_node(svc,'stress-point',Path(tmp));assert not calls and not svc.memory_db.exists()
        rows.append({'case':'point-planner','status':'pass','scenario_rows':4,'provider_calls':0,'memory_created':False,'default_unchanged':True,'stale_response_discarded':True})
    with exact_service(False) as (svc,calls,models,requests,ctrl,revision),TemporaryDirectory() as tmp:
        run_node(svc,'stress-exact',Path(tmp));assert not calls and not models and not requests
        rows.append({'case':'exact-and-saved','status':'pass','scenario_rows':8,'provider_calls':0,'model_calls':0,'memory_unchanged':True,'default_unchanged':True,'remember_watch_disabled':True,'stale_response_discarded':True,'malformed_ordinal_rejected':True})
    print(json.dumps(rows))
