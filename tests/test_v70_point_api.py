"""Independent API/HTTP tests for the opt-in V7 schedule-only point pilot."""
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import timedelta
import csv
import io
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZipFile

import test_v11_walk_multimodal as f
from scripts.ui_fixture import server_context
from transitsense import gtfs, places, point_bus_auto
from transitsense.console import ConsoleService


@contextmanager
def fixture(*, bus=True, walking=True, shape=True):
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        index = root / "index"
        index.mkdir()
        graph = root / "walk"
        shape_dir = root / "shapes"
        if bus:
            arc = f.transit_fixture_archive(
                root, "bus", [("B0", f.point(1,0)), ("B1", f.point(41,0))],
                [("T","B1",0)], [("T","B0",1,"08:05:00"), ("T","B1",2,"08:25:00")])
            if shape:
                with ZipFile(arc) as archive:
                    files = {n: archive.read(n).decode("utf-8") for n in archive.namelist()}
                trips = list(csv.reader(io.StringIO(files["trips.txt"])))
                trips[0].append("shape_id")
                trips[1].append("T-shape")
                files["trips.txt"] = f.csv_text(trips)
                bend = [f.point(1,0), f.point(10,1), f.point(30,1), f.point(41,0)]
                files["shapes.txt"] = f.csv_text([
                    ["shape_id","shape_pt_lat","shape_pt_lon","shape_pt_sequence"]] +
                    [["T-shape", p["lat"], p["lon"], i+1] for i,p in enumerate(bend)])
                with ZipFile(arc, "w") as z:
                    for name, content in files.items():
                        z.writestr(name, content)
            gtfs.build_index("bus", index / "bus.sqlite3", arc)
            if shape:
                from transitsense.shape_geometry import build_shape_index
                build_shape_index("bus", index, shape_dir, arc)
        if walking:
            f.create_walk_graph(graph,
                                [f.node(1,0,0), f.node(2,1,0), f.node(3,41,0), f.node(4,42,0)],
                                [f.way([1,2]), f.way([3,4])])

        calls = []
        def prohibited(*args, **kwargs):
            calls.append("unexpected")
            raise AssertionError("Model/network not authorized")
        svc = ConsoleService(index, root / "memory.sqlite3", walk_dir=graph,
                             shape_dir=shape_dir, clock=lambda:f.NOW,
                             live_factory=prohibited, model_factory=prohibited)
        with patch("transitsense.console.get_json", side_effect=prohibited):
            yield svc, calls
        assert calls == []
        assert not svc.memory_db.exists()


def request(**extra):
    return {"origin": {**f.point(0,0), "name": "From map"},
            "destination": {**f.point(42,0), "name": "To map"},
            "depart_at": f.NOW.isoformat(), "arrive_by": "08:30"} | extra


class V7PointAPITests(unittest.TestCase):
    def test_http_allowlist_auth_and_actual_shape_coverage(self):
        with fixture() as (svc, _), server_context(svc) as server:
            with urlopen(server + "/", timeout=5) as response:
                token = re.search(r'<meta\s+name="transitsense-token"\s+content="([^"]+)"',
                                  response.read().decode("utf-8")).group(1)
            def call(action, payload, token_enabled=True):
                headers = {"Content-Type":"application/json", "Origin":server}
                if token_enabled:
                    headers["X-TransitSense-Token"] = token
                req = Request(server + "/api/" + action, data=json.dumps(payload).encode(), headers=headers)
                try:
                    with urlopen(req, timeout=8) as r:
                        return r.status, json.load(r)
                except HTTPError as exc:
                    with exc:
                        return exc.code, json.load(exc)

            for action, payload in (("point-catalog", {"query":"B0"}),
                                    ("auto-point-bus", request())):
                code, _ = call(action, payload, False)
                self.assertGreaterEqual(code, 400)

            code, catalog = call("point-catalog", {"query":"B0"})
            self.assertEqual(code, 200)
            self.assertEqual(catalog["status"], "ok")
            self.assertEqual(catalog["candidates"][0]["entry_type"], "indexed_bus_stop")
            self.assertEqual(catalog["candidates"][0]["stop_id"], "B0")
            code, result = call("auto-point-bus", request())
            self.assertEqual(code, 200)
            self.assertEqual(result["status"], "ok", result)
            self.assertFalse(result["allow_transfer"])
            self.assertFalse(result["live_requested"])
            self.assertFalse(result["saved_profile"])
            self.assertEqual(result["live_status"], "not_evaluated")
            self.assertEqual(result["origin"], request()["origin"])
            self.assertEqual(result["destination"], request()["destination"])
            j = result["journeys"][0]
            self.assertEqual([w["kind"] for w in j["walks"]], ["access", "egress"])
            self.assertEqual(j["scheduled_deadline_status"], "schedule_suggests_within_deadline")
            self.assertEqual(j["legs"][0]["route_number"], "bus")
            self.assertEqual(j["legs"][0]["geometry"]["type"], "gtfs_shape")
            self.assertIn(f.point(10,1), j["legs"][0]["geometry"]["path"])
            self.assertEqual(j["evidence"]["bus"]["source"], "Local GTFS index")
            self.assertNotIn(str(svc.index_dir), json.dumps(result))

    def test_missing_shapes_marker_only_geometry_no_fabricated_line(self):
        with fixture(shape=False) as (svc, _):
            r = svc.dispatch("auto-point-bus", request())
            self.assertEqual(r["status"], "ok", r)
            geometry = r["journeys"][0]["legs"][0]["geometry"]
            self.assertEqual(geometry["type"], "stop_sequence_schematic")
            self.assertEqual(len(geometry["points"]), 2)
            self.assertNotIn("path", geometry)

    def test_optional_bus_catalog_and_missing_graph(self):
        with fixture(bus=False, walking=False) as (svc, _):
            r = svc.dispatch("point-catalog", {"query":"Hussain Sagar"})
            self.assertEqual(r["status"], "ok")
            self.assertEqual(r["availability"], {"gazetteer": True, "bus_stops": False})
            self.assertEqual(r["candidates"][0]["entry_type"], "public_place")
            r = svc.dispatch("auto-point-bus", request())
            self.assertEqual(r["status"], "unavailable")
            self.assertEqual(r["journeys"], [])
        with fixture(walking=False) as (svc, _):
            r = svc.dispatch("auto-point-bus", request())
            self.assertEqual(r["status"], "unavailable")
            self.assertEqual(r["journeys"], [])

    def test_exact_input_fields_and_strict_times(self):
        with fixture() as (svc, _):
            points = [request(origin={"lat": True, "lon":78.5}),
                      request(origin={"lat":17.4,"lon":78.5,"name":"<img>"}),
                      request(origin={"lat":17.4,"lon":78.5,"stop_id":"B0"}),
                      request(destination=request()["origin"]),
                      request(origin={**request()["origin"], "address":"private"})]
            other = [request(arrive_by="07:59"), request(arrive_by="2026-12-27T12:00"),
                     request(depart_at="2026-12-25T08:00:00+05:99"),
                     request(allow_transfer=1), request(allow_transfer="true"),
                     request(live=False), request(remember=False), request(name="saved"),
                     request(network="bus_metro"), request(url="https://private.invalid")]
            for payload in points + other:
                with self.subTest(payload=payload):
                    self.assertEqual(svc.dispatch("auto-point-bus", payload)["status"], "invalid_request")
            for payload in ({"query":"<img>"},{"query":"B0","limit":True},
                            {"query":"B0","url":"https://private.invalid"},
                            {"query":"B0","limit":21},{"query":None}):
                self.assertEqual(svc.dispatch("point-catalog", payload)["status"], "invalid_request")

    def test_core_change_in_source_scope_discards_result(self):
        with fixture() as (svc, _):
            original = point_bus_auto.plan
            path = svc.index_dir / "bus.sqlite3"
            def changed(*args, **kwargs):
                out = original(*args, **kwargs)
                st = path.stat()
                os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns+1_000_000))
                return out
            with patch.object(point_bus_auto, "plan", side_effect=changed):
                r = svc.dispatch("auto-point-bus", request())
            self.assertEqual(r["status"], "unavailable")
            self.assertFalse(r.get("journeys"))

    def test_active_journals_discard_point_result_before_or_during_plan(self):
        with fixture() as (svc, _):
            for path in (svc.index_dir/"bus.sqlite3", svc.walk_dir/"walk.sqlite3",
                         svc.shape_dir/"bus-shapes.sqlite3"):
                for suffix in ("-wal", "-journal"):
                    journal = path.with_name(path.name + suffix)
                    journal.touch()
                    with patch.object(point_bus_auto, "plan") as plan:
                        r = svc.dispatch("auto-point-bus", request())
                    self.assertEqual(r["status"], "unavailable")
                    self.assertFalse(r.get("journeys"))
                    plan.assert_not_called()
                    journal.unlink()
            journal = svc.index_dir/"bus.sqlite3-wal"
            original = point_bus_auto.plan
            def changed(*args, **kwargs):
                result = original(*args, **kwargs)
                journal.touch()
                return result
            with patch.object(point_bus_auto, "plan", side_effect=changed):
                r = svc.dispatch("auto-point-bus", request())
            self.assertEqual(r["status"], "unavailable")
            self.assertFalse(r.get("journeys"))

    def test_exact_stop_zero_walk_has_no_inferred_geometry(self):
        with fixture() as (svc, _):
            r = svc.dispatch("auto-point-bus", request(
                origin={**f.point(1,0),"name":"B0"},
                destination={**f.point(41,0),"name":"B1"}))
            self.assertEqual(r["status"], "ok", r)
            for walk in r["journeys"][0]["walks"]:
                self.assertEqual(walk["type"], "exact_indexed_stop")
                self.assertEqual(walk["path"], [])
                self.assertEqual(walk["elapsed_seconds"], 0)
                self.assertEqual(walk["departure"], walk["arrival"])

    def test_core_scope_mismatch_and_bad_leg_rejected(self):
        with fixture() as (svc, _):
            original = point_bus_auto.plan
            for inject in (
                lambda result: result.update(live_requested=True),
                lambda result: result["origin"].update(name="Different point"),
                lambda result: result["journeys"][0]["legs"][0].update(route_id="WRONG"),
                lambda result: result["journeys"][0]["walks"][0]["from"].update(lat=17.5),
                lambda result: result["journeys"][0]["walks"][0].update(arrival="2026-12-25T08:00:00+05:30"),
                lambda result: result["journeys"][0]["walks"][0].update(evidence=None),
                lambda result: result["journeys"][0].update(arrival="2026-12-25T07:59:00+05:30"),
                lambda result: result["journeys"][0].update(scheduled_deadline_status="not_requested"),
                lambda result: result.update(recommended_index=None),
            ):
                def altered(*args, **kwargs):
                    result = original(*args, **kwargs)
                    inject(result)
                    return result
                with patch.object(point_bus_auto, "plan", side_effect=altered):
                    r = svc.dispatch("auto-point-bus", request())
                self.assertEqual(r["status"], "unavailable")
                self.assertFalse(r.get("journeys"))

    def test_opt_in_transfer_flag_is_strict_and_legacy_actions_unchanged(self):
        with fixture() as (svc, _):
            r = svc.dispatch("auto-point-bus", request(allow_transfer=True))
            self.assertEqual(r["status"], "ok", r)
            self.assertTrue(r["allow_transfer"])
            self.assertTrue(all(len(j["legs"]) <= 2 for j in r["journeys"]))
            old = svc.dispatch("places", {"query":"Hussain Sagar"})
            self.assertEqual(old["status"], "ok")
            self.assertNotIn("entry_type", old["candidates"][0])
            legacy = svc.dispatch("search", {"mode":"bus","query":"B0"})
            self.assertEqual(legacy["status"], "ok")
            self.assertEqual(legacy["candidates"][0]["stop_id"], "B0")


if __name__ == "__main__":
    unittest.main()
