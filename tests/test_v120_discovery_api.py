"""Explicit spelling recovery through the existing authenticated local API."""
from contextlib import closing
from contextlib import contextmanager
from pathlib import Path
import json
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from transitsense import places, gtfs
from transitsense.console import ConsoleService
from scripts.ui_fixture import server_context

@contextmanager
def discovery_fixture():
    with tempfile.TemporaryDirectory(prefix="spelling-fixture-") as work:
        folder=Path(work)
        index=folder/"indexes"
        index.mkdir()
        with closing(sqlite3.connect(index/"bus.sqlite3")) as conn, conn:
            conn.executescript(gtfs.SCHEMA)
            conn.executemany("INSERT INTO metadata VALUES (?,?)",[("mode","bus"),("feed_version","fixture-v120")])
            conn.execute("INSERT INTO stops VALUES (?,?,?,?,?,?)",("Stop-Valid","Meadow Station",17.46,78.46,"private",0))
            conn.execute("INSERT INTO routes VALUES (?,?,?)",("R","R","R"))
            conn.execute("INSERT INTO trips VALUES (?,?,?,?,?)",("t","R","s","",0))
            conn.execute("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",("t",1,"Stop-Valid",100,110,1,0,0))
        path=folder/"public.json"
        path.write_text(json.dumps({"type":"FeatureCollection","features":[
            {"type":"Feature","properties":{"kind":"place","class":"attraction","name":"Harbour Garden"},
             "geometry":{"type":"Point","coordinates":[78.44,17.44]}}]}),encoding="utf-8")
        calls=[]
        def denied(*a,**kw):
            calls.append(True)
            raise AssertionError("External model/provider not permitted")
        svc=ConsoleService(index,folder/"memory.sqlite3",walk_dir=folder/"absent",shape_dir=folder/"absent",
                           model_factory=denied,live_factory=denied)
        with patch.object(places,"DATA_PATH",path),patch("transitsense.console.get_json",side_effect=denied):
            yield svc,calls
        places._read_catalog.cache_clear()
        assert not calls
        assert not svc.memory_db.exists()


class DiscoveryAPI(unittest.TestCase):
    def test_literal_contract_and_explicit_suggestions(self):
        with discovery_fixture() as (svc,_):
            q={"query":"Harbour Gardne"}
            ordinary=svc.dispatch("point-catalog",q)
            self.assertNotIn("suggestions",ordinary)
            self.assertEqual(ordinary["candidates"],[])
            self.assertEqual(ordinary,svc.dispatch("point-catalog",{**q,"suggestions":False}))
            chosen=svc.dispatch("point-catalog",{**q,"suggestions":True})
            self.assertEqual({k:chosen[k] for k in ordinary},ordinary)
            row=chosen["suggestions"][0]
            self.assertEqual((row["name"],row["lat"],row["lon"]),("Harbour Garden",17.44,78.44))
            self.assertTrue(row["requires_explicit_selection"])
            self.assertEqual(row["match_basis"],"possible_spelling")
            exact=svc.dispatch("point-catalog",{"query":"Harbour Garden","suggestions":True})
            self.assertTrue(exact["candidates"])
            self.assertFalse(exact["suggestions"])

    def test_strict_scope_negative_and_optional_source(self):
        with discovery_fixture() as (svc,_):
            for value in (1,0,None,"true",[],{}):
                self.assertEqual(svc.dispatch("point-catalog",{"query":"Harbour Gardne","suggestions":value})["status"],"invalid_request")
            for key in ("address","home","save","url","live","model"):
                self.assertEqual(svc.dispatch("point-catalog",{"query":"Harbour Gardne","suggestions":True,key:"x"})["status"],"invalid_request")
            for query in ("4-12 Harbour Gardne","zzzzzzzz","Harb","a@bcde"):
                self.assertFalse(svc.dispatch("point-catalog",{"query":query,"suggestions":True})["suggestions"])
            svc.index_dir.joinpath("bus.sqlite3").unlink()
            r=svc.dispatch("point-catalog",{"query":"Harbour Gardne","suggestions":True})
            self.assertEqual(r["availability"],{"gazetteer":True,"bus_stops":False})
            self.assertEqual(len(r["suggestions"]),1)

    def test_http_auth_and_exact_static_stop(self):
        with discovery_fixture() as (svc,_),server_context(svc) as server:
            with urlopen(server+"/",timeout=5) as r:
                token=re.search(r'<meta\s+name="transitsense-token"\s+content="([^"]+)"',r.read().decode()).group(1)
            payload={"query":"Meadwo Station","suggestions":True}
            def send(with_token):
                hdr={"Content-Type":"application/json","Origin":server}
                if with_token:hdr["X-TransitSense-Token"]=token
                return urlopen(Request(server+"/api/point-catalog",data=json.dumps(payload).encode(),headers=hdr),timeout=5)
            with self.assertRaises(HTTPError) as caught:send(False)
            with caught.exception as refused:
                self.assertEqual(refused.code, 403)
            with send(True) as r:body=json.load(r)
            row=body["suggestions"][0]
            self.assertEqual(row["stop_id"],"Stop-Valid")
            self.assertEqual((row["lat"],row["lon"]),(17.46,78.46))
            self.assertNotIn("private",json.dumps(body))
            self.assertTrue(row["requires_explicit_selection"])

if __name__=="__main__":
    unittest.main()
