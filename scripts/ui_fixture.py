"""Test-only localhost fixture for Node and optional real-browser UI QA.

All schedule names, journeys and vehicle positions are synthetic. No provider
requests or actual AI calls are permitted. The fixture owns a temporary index
and commute database; it never accesses the user's real data or credentials.
"""
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import threading
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from test_agent import FILES, ScriptedModel, action, plan, finish_found
from transitsense.console import ConsoleService
from transitsense.gtfs import build_index
from transitsense.map_snapshot import BUS_STATUS, POSITIONS
from transitsense.webserver import make_server

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 25, 8, 0, tzinfo=IST)
HOSTILE = '<img src=x onerror=alert(1)> – తెలుగు 🚇'
EPOCH = int(NOW.timestamp())


def _entity(private_id, route, lat, lon, age=5):
    return {
        "id": "PRIVATE-ENTITY-" + private_id,
        "vehicle": {
            "vehicle": {"id": "PRIVATE-BUS-" + private_id},
            "timestamp": EPOCH - age,
            "position": {"latitude": lat, "longitude": lon, "bearing": 42},
            "trip": {"routeId": route, "tripId": "PRIVATE-TRIP-" + private_id},
        },
    }


@contextmanager
def fixture_service(mode="indexed", *, shape=False, extra_marker=False):
    with tempfile.TemporaryDirectory(prefix="transitsense-ui-qa-") as name:
        temp = Path(name)
        index = temp / ("index" if mode == "indexed" else "absent-index")
        memory = temp / "memory.sqlite3"
        hashes = {}
        shape_dir = temp / "shapes"
        if mode == "indexed":
            index.mkdir()
            for kind in ("bus", "metro"):
                files = dict(FILES)
                files["feed_info.txt"] = "feed_version\nui-" + kind + "-v1\n"
                if shape and kind=="bus":
                    from test_v10_evidence import CURVED,_csv
                    import csv,io
                    triprows=list(csv.reader(io.StringIO(files["trips.txt"])))
                    triprows[0].append("shape_id")
                    for row in triprows[1:]:row.append("fixture-curve-T" if row[0]=="T" else "")
                    files["trips.txt"]=_csv(triprows)
                    files["shapes.txt"]=_csv([["shape_id","shape_pt_lat","shape_pt_lon","shape_pt_sequence"]]+[["fixture-curve-T",lat,lon,i+1] for i,(lat,lon) in enumerate(CURVED)])
                arc = temp / (kind + ".zip")
                with ZipFile(arc, "w") as archive:
                    for key, value in files.items():
                        archive.writestr(key, value)
                hashes[kind] = hashlib.sha256(arc.read_bytes()).hexdigest()
                build_index(kind, index / (kind + ".sqlite3"), arc)
                if shape and kind=="bus":
                    from transitsense.shape_geometry import build_shape_index
                    build_shape_index(kind,index,shape_dir,arc)
        live_calls = []
        model_calls = []
        source_calls = []
        control = {"stale": False, "zero": False}

        class FakeLive:
            def check(self, kind, itinerary, conn):
                live_calls.append((kind, itinerary))
                count = 0 if control["zero"] else 2
                status = "route_observed" if count else "no_matched_route_observed"
                route = itinerary["legs"][0]["route_id"]
                return {
                    "status": status, "mode": kind, "checked_at": EPOCH,
                    "sources": [], "static_feed_version": "ui-" + kind + "-v1",
                    "static_sha256": hashes[kind],
                    "source_details": {"vehicle_positions": {
                        "status": "fresh", "version_matches": True,
                        "timestamp": EPOCH - 5, "age_seconds": 5,
                    }},
                    "legs": [{"status": status, "leg_index": 0, "route_id": route,
                              "matched_buses": count}],
                }

        def live_factory():
            if mode != "indexed":
                raise AssertionError("Unexpected tool call without indexes")
            return FakeLive()

        def model_factory():
            model_calls.append(1)
            return ScriptedModel([action("get_commute", name="morning"),
                                  plan(mode="bus"), finish_found])

        def fetch(url):
            source_calls.append(url)
            stamp = EPOCH - (150 if control["stale"] else 5)
            if url == BUS_STATUS:
                return {"ok": True, "feed_time": stamp}
            if url == POSITIONS:
                return {
                    "header": {"timestamp": stamp, "feedVersion": "ui-bus-v1",
                               "incrementality": "FULL_DATASET"},
                    "entity": [] if control["zero"] else [
                        _entity("A", "R", 17.421, 78.521),
                        _entity("B", "S", 17.431, 78.531),
                        _entity("C", "unindexed", 17.441, 78.541),
                        _entity("D", "R", 17.451, 78.551, age=150),
                    ] + ([_entity("SOUTH", "R", 17.36, 78.475), _entity("SOUTH-UNKNOWN", "unindexed", 17.36, 78.49)] if extra_marker else []),
                }
            raise AssertionError("Unexpected external source request")

        service = ConsoleService(index, memory, clock=lambda: NOW,
                                 live_factory=live_factory, model_factory=model_factory,
                                 shape_dir=shape_dir, walk_dir=temp / "walk")
        env = {"GEMINI_API_KEY": "NOT_A_REAL_KEY_UI_QA" if mode == "indexed" else "",
               "GEMINI_MODEL": "local_qa_scripted_model" if mode == "indexed" else ""}
        with (patch.dict(os.environ, env),
              patch("transitsense.console.get_json", side_effect=fetch),
              patch("transitsense.multimodal.INTERCHANGE_FILE", temp / "interchanges.json")):
            yield service, {"live_calls": live_calls, "model_calls": model_calls,
                            "source_calls": source_calls, "control": control, "temp": temp}


@contextmanager
def server_context(service):
    with make_server(service.index_dir, service.memory_db, port=0, service=service) as server:
        thread = threading.Thread(target=server.serve_forever,
                                  kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield "http://127.0.0.1:" + str(server.server_port)
        finally:
            server.shutdown()
            thread.join(5)
