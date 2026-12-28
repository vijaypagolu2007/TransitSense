"""End-to-end map planner HTTP workflows against isolated synthetic indexes."""
from pathlib import Path
import json
import re
import sys
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ui_fixture import fixture_service, server_context, NOW
from transitsense.commutes import get_commute, get_commute_observation


class MapHTTPWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.service, self.fixture = self.enterContext(fixture_service())
        self.origin = self.enterContext(server_context(self.service))
        with urlopen(self.origin + "/", timeout=5) as response:
            page = response.read().decode("utf-8")
        token_match = re.search(r'<meta\s+name="transitsense-token"\s+content="([^"]+)"', page)
        self.assertIsNotNone(token_match)
        self.token = token_match.group(1)
        self.assertNotEqual(self.token, "__TRANSITSENSE_TOKEN__")

    def call(self, endpoint, payload=None, token=True):
        headers = {"Content-Type": "application/json", "Origin": self.origin}
        if token:
            headers["X-TransitSense-Token"] = self.token
        req = Request(self.origin + "/api/" + endpoint,
                      data=json.dumps(payload).encode("utf-8") if payload is not None else None,
                      headers=headers)
        try:
            with urlopen(req, timeout=10) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            with error:
                return error.code, json.load(error)

    def ok(self, endpoint, payload=None):
        code, body = self.call(endpoint, payload)
        self.assertEqual(code, 200, body)
        return body

    def plan(self, **extra):
        return {"mode": "bus", "origin_id": "beta", "destination_id": "gamma",
                "depart_at": NOW.isoformat(), "arrive_by": "08:25",
                "max_transfers": 0, "live": False} | extra

    def test_first_run_and_ad_hoc_exact_route_plan(self):
        state = self.ok("state")
        self.assertEqual(state["commutes"], [])
        self.assertTrue(state["indexes"]["bus"]["available"])
        self.assertFalse(self.service.memory_db.exists())
        origins = self.ok("search", {"mode": "bus", "query": "Beta"})["candidates"]
        destinations = self.ok("search", {"mode": "bus", "query": "Gamma"})["candidates"]
        self.assertIn("beta", {s["stop_id"] for s in origins})
        self.assertIn("gamma", {s["stop_id"] for s in destinations})
        response = self.ok("plan", self.plan())
        self.assertEqual(response["status"], "ok")
        self.assertFalse(response["saved_profile"])
        self.assertIsNone(response["previous_observation"])
        self.assertEqual(response["live_evidence"]["status"], "not_evaluated")
        leg = response["journeys"][0]["legs"][0]
        self.assertEqual(leg["geometry"]["type"], "stop_sequence_schematic")
        self.assertEqual([(p["stop_id"], p["lat"], p["lon"]) for p in leg["geometry"]["points"]],
                         [("beta", 17.42, 78.52), ("gamma", 17.43, 78.53)])
        self.assertFalse(self.fixture["live_calls"])
        self.assertFalse(self.fixture["model_calls"])
        self.assertFalse(self.fixture["source_calls"])
        self.assertFalse(self.service.memory_db.exists())

    def test_nearby_pin_and_bus_vs_metro_compare_no_walk_claim(self):
        for mode in ["bus", "metro"]:
            nearby = self.ok("nearby", {"mode": mode, "lat": 17.4201,
                                         "lon": 78.5201, "limit": 3})
            self.assertEqual(nearby["status"], "ok")
            self.assertEqual(nearby["candidates"][0]["stop_id"], "beta")
            distances = [c["distance_m"] for c in nearby["candidates"]]
            self.assertEqual(distances, sorted(distances))
            self.assertIn("straight", nearby["note"].lower())
            response = self.ok("plan", self.plan(mode=mode))
            self.assertEqual(response["status"], "ok")
            self.assertEqual(response["commute"]["mode"], mode)
        self.assertFalse(self.service.memory_db.exists())
        self.assertFalse(self.fixture["source_calls"])
        self.assertFalse(self.fixture["model_calls"])

    def test_live_snapshot_opt_in_route_scope_and_privacy(self):
        code, body = self.call("map-snapshot", {"mode": "bus", "live": False})
        self.assertTrue(code >= 400 or body.get("status") == "invalid_request", body)
        self.assertFalse(self.fixture["source_calls"])
        live = self.ok("map-snapshot", {"mode": "bus", "live": True, "route_ids": ["R"]})
        self.assertEqual(live["status"], "fresh_observations")
        self.assertEqual(live["observed_count"], 3)
        self.assertEqual(live["matched_route_count"], 1)
        self.assertEqual(live["unknown_route_count"], 1)
        self.assertEqual(live["displayed_count"],1)
        self.assertEqual({p["association"] for p in live["observations"]},{"selected_route"})
        self.assertEqual(set(live["route_catalog"]),{"R"})
        self.assertNotIn("PRIVATE-", json.dumps(live))
        self.assertFalse(self.service.memory_db.exists())
        before = list(self.fixture["source_calls"])
        code,empty=self.call("map-snapshot",{"mode":"bus","live":True,"route_ids":[]})
        self.assertTrue(code>=400 or empty.get("status")=="invalid_request",empty)
        code,bad=self.call("map-snapshot",{"mode":"bus","live":True,"route_ids":["NOT-INDEXED"]})
        self.assertTrue(code>=400 or bad.get("status")=="invalid_request",bad)
        again = self.ok("map-snapshot", {"mode": "bus", "live": True, "route_ids": ["R"]})
        self.assertEqual(again["displayed_count"], 1)
        self.assertEqual(before, self.fixture["source_calls"], "Shared cache must prevent re-query")
        metro = self.ok("map-snapshot", {"mode": "metro", "live": True})
        self.assertEqual(metro["status"], "not_supported")
        self.assertEqual(metro["observations"], [])
        self.assertEqual(before, self.fixture["source_calls"])

    def test_explicit_save_check_memory_and_delete(self):
        # A transient plan with live evidence may check a fixture but never persist.
        response = self.ok("plan", self.plan(live=True))
        self.assertEqual(response["status"], "ok")
        self.assertIsNone(response["observation_change"])
        self.assertFalse(self.service.memory_db.exists())
        profile = {"name": "morning", "mode": "bus", "origin_id": "beta",
                   "destination_id": "gamma", "depart_time": "08:00",
                   "arrive_by": "08:25", "max_transfers": 0}
        self.assertEqual(self.ok("save", profile)["status"], "ok")
        self.assertEqual(get_commute(self.service.memory_db, "morning")["name"], "morning")
        result = self.ok("check", {"name": "morning", "depart_at": NOW.isoformat(),
                                   "live": True, "remember": True})
        self.assertTrue(result["saved_profile"])
        self.assertEqual(result["journeys"][0]["legs"][0]["geometry"]["type"],
                         "stop_sequence_schematic")
        self.assertEqual(get_commute_observation(self.service.memory_db, "morning")["summary"]["matched_buses"], 2)
        self.assertEqual(self.ok("forget", {"name": "morning"})["status"], "ok")
        self.assertIsNone(get_commute(self.service.memory_db, "morning"))
        self.assertIsNone(get_commute_observation(self.service.memory_db, "morning"))

    def test_new_endpoints_require_token_and_reject_bad_scope(self):
        payloads = {"plan": self.plan(),
                    "nearby": {"mode": "bus", "lat": 17.4, "lon": 78.5},
                    "map-snapshot": {"mode": "bus", "live": True}}
        for endpoint, payload in payloads.items():
            code, _ = self.call(endpoint, payload, token=False)
            self.assertGreaterEqual(code, 400)
        for endpoint, payload in [
            ("plan", self.plan(mode="mixed")),
            ("plan", self.plan(origin_id="unknown")),
            ("nearby", {"mode": "bus", "lat": 0, "lon": 0}),
            ("map-snapshot", {"mode": "bus", "live": "true"}),
        ]:
            code, body = self.call(endpoint, payload)
            self.assertTrue(code >= 400 or body.get("status") == "invalid_request", body)
        self.assertFalse(self.service.memory_db.exists())
        self.assertFalse(self.fixture["source_calls"])
        self.assertFalse(self.fixture["live_calls"])
        self.assertFalse(self.fixture["model_calls"])


if __name__ == "__main__":
    unittest.main()
