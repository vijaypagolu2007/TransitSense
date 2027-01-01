"""Fixed offline fault controls, scored separately from journey and timing samples.

Run from the source root under test. All databases come from the fictional
fixtures in that root, never from user settings or benchmark data.
"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch


def evaluate():
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd()/"tests")]
    import test_v11_walk_multimodal as model
    from test_v70_point_api import fixture, request
    from transitsense import multimodal, walking

    if not __debug__:
        raise ValueError("Run with assertions enabled")
    rows = []
    with fixture() as (svc, calls), fixture() as (other, unused):
        root = svc.index_dir.parent
        absent = root / "absent"
        damaged = root / "damaged"
        damaged.mkdir()
        for name in ("bus.sqlite3", "walk.sqlite3", "bus-shapes.sqlite3"):
            (damaged / name).write_bytes(b"Fictional invalid database")
        with closing(sqlite3.connect(other.index_dir/"metro.sqlite3")) as db, db:
            db.execute("CREATE TABLE metadata(key TEXT,value TEXT)")
            db.execute("INSERT INTO metadata VALUES('mode','metro')")
        (other.shape_dir/"bus-shapes.sqlite3-journal").write_bytes(b"Fictional open journal")
        islands = root / "islands"
        model.create_walk_graph(islands, [model.node(i, x, y) for i, (x,y) in enumerate(
            [(0,0), (0,1), (1,0), (1,1), (41,0), (42,0)])],
            [model.way([0,1]), model.way([2,3]), model.way([4,5])])

        def search(**params):
            return svc.dispatch("recommend", request(**{"allow_transfer":False, **params}))

        def nearby(point):
            return svc.dispatch("nearby", dict(point, mode="bus", include_walk=True))

        def supported(result, geometry="gtfs_shape"):
            if result.get("status") != "ok" or result.get("recommended_index") != 0:
                return False
            trip = result["journeys"][0]
            leg, = trip["legs"]
            return (leg["trip_id"] == "T" and leg["from_stop_id"] == "B0" and leg["to_stop_id"] == "B1"
                    and leg["arrival"] == "2026-12-25T08:25:00+05:30"
                    and leg["geometry"]["type"] in ((geometry,) if geometry else ("gtfs_shape", "stop_sequence_schematic"))
                    and [w["kind"] for w in trip["walks"]] == ["access","egress"]
                    and all(len(w["path"]) == 2 for w in trip["walks"]))

        def check(name, result, status, condition=True):
            no_false_option = (status == "ok" or
                               not result.get("journeys") and result.get("recommended_index") is None)
            advice = (status in ("ok", "invalid_request", "unavailable") or
                      bool(result.get("decision", {}).get("next_step")))
            ok = bool(result.get("status") == status and condition and no_false_option and advice)
            # The fault scope must have ended. Reuse this service and planner.
            recovered = supported(search())
            rows.append({"case":name, "observed":result.get("status"), "expected":status,
                         "passed":ok, "retry_succeeded":recovered})

        for label, folder in (("missing", absent), ("corrupt", damaged)):
            with patch.object(svc, "index_dir", folder):
                r = search()
            check(label+"_bus", r, "unavailable", bool(r.get("error")))
            with patch.object(svc, "walk_dir", folder):
                r = search()
                board = nearby(model.point(0,0))
            check(label+"_walk", r, "no_route", "walking index" in r.get("reason",""))
            choices = board.get("candidates", [])
            check(label+"_walk_nearby", board, "ok",
                  bool(choices and choices[0]["stop_id"]=="B0" and all("walk" not in s for s in choices)))
            with patch.object(svc, "shape_dir", folder):
                r = search()
            check(label+"_shapes", r, "ok", supported(r, "stop_sequence_schematic"))

        with patch.object(svc, "index_dir", other.index_dir):
            r = search()
        check("incompatible_metro", r, "ok", supported(r, None))
        with patch.object(svc, "shape_dir", other.shape_dir):
            r = search()
        check("busy_shapes", r, "ok", supported(r, "stop_sequence_schematic"))
        with patch.object(svc, "walk_dir", islands):
            r = search()
        check("disconnected", r, "no_route", "directed" in r.get("reason",""))
        r = search(depart_at="2036-12-25T08:00")
        check("expired_calendar", r, "no_route", "calendar" in r.get("reason",""))
        r = search(depart_at="2026-12-25T09:00", arrive_by=None)
        check("last_trip_departed", r, "no_route", "departure" in r.get("reason",""))
        r = search(arrive_by="08:03")
        check("deadline", r, "ok", bool(r.get("journeys")) and r.get("recommended_index") is None)
        r = search(origin=dict(model.point(1,0), stop_id="stale"))
        check("stale_platform", r, "invalid_request", "stop" in r.get("error",""))
        r = nearby(model.point(100,100))
        check("empty_nearby", r, "ok", r.get("walking_status")=="no_stops" and r.get("candidates")==[])
        with patch.object(walking, "MAX_VISITED", 1):
            r = search()
        check("graph_limit", r, "partial_no_option", r.get("coverage",{}).get("search_truncated"))
        with patch.object(multimodal, "SEARCH_BUDGET_SECONDS", 0):
            r = search(allow_transfer=True)
        check("expired_budget", r, "partial_no_option",
              "search_time_budget" in r.get("coverage",{}).get("truncation_reasons",[]))
        assert not calls and not unused and not svc.memory_db.exists()
    return {"scope":"Fictional faults and independent clean retries", "cases":rows,
            "metrics":{"controlled_cases":len(rows), "mismatches":sum(not r["passed"] for r in rows),
                       "successful_retries":sum(r["retry_succeeded"] for r in rows),
                       "model_calls":0, "external_provider_requests":0, "memory_writes":0}}


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2, sort_keys=True))
