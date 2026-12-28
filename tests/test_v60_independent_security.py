"""V6 independent loopback HTTP boundary verification (all synthetic data)."""
from copy import deepcopy
import json
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ui_fixture import fixture_service, server_context, EPOCH
from transitsense.map_snapshot import BUS_STATUS, POSITIONS


def marker(key, lat, route=None, trip=None, stamp=EPOCH-5):
    descriptor = {}
    if route is not None:
        descriptor["routeId"] = route
    if trip is not None:
        descriptor["tripId"] = trip
    return {"id": "PRIVATE-ENTITY-" + key,
            "vehicle": {"vehicle": {"id": "PRIVATE-VEHICLE-" + key},
                        "position": {"latitude": lat, "longitude": 78.5,
                                     "bearing": 91},
                        "timestamp": stamp, "trip": descriptor}}


class IndependentV60Boundary(unittest.TestCase):
    def setUp(self):
        self.service, self.fixture = self.enterContext(fixture_service())
        self.origin = self.enterContext(server_context(self.service))
        with urlopen(self.origin + "/", timeout=5) as r:
            page = r.read().decode()
        self.token = re.search(r'<meta\s+name="transitsense-token"\s+content="([^"]+)"', page).group(1)
        self.status = {"ok": True, "feed_time": EPOCH-3}
        self.positions = {"header": {"timestamp": EPOCH-3,
                                     "feedVersion": "ui-bus-v1",
                                     "incrementality": "FULL_DATASET"},
                          "entity": []}
        self.calls = []
        def fetch(url):
            self.calls.append(url)
            if url not in {BUS_STATUS, POSITIONS}:
                raise AssertionError("New source requests not permitted")
            return deepcopy({BUS_STATUS: self.status, POSITIONS: self.positions}[url])
        self.enterContext(patch("transitsense.console.get_json", side_effect=fetch))

    def request(self, routes=("R",), mode="bus", live=True, token=True):
        headers = {"Content-Type": "application/json", "Origin": self.origin}
        if token:
            headers["X-TransitSense-Token"] = self.token
        req = Request(self.origin + "/api/map-snapshot",
                      data=json.dumps({"mode": mode, "live": live,
                                       "route_ids": list(routes)}).encode(),
                      headers=headers)
        try:
            with urlopen(req, timeout=10) as r:
                return r.status, json.load(r)
        except HTTPError as err:
            with err:
                return err.code, json.load(err)

    def check_private(self, data):
        packed = json.dumps(data)
        for forbidden in ("PRIVATE-", "bearing", "vehicleId", "tripId"):
            self.assertNotIn(forbidden, packed)
        self.assertFalse(self.service.memory_db.exists())

    def test_trip_fallback_and_descriptor_conflict_preserve_selected_scope(self):
        # T and U belong to R; V belongs to S in the exact indexed fixtures.
        duplicate = marker("duplicate", 17.46, "R", "T")
        conflicting = deepcopy(duplicate)
        conflicting["vehicle"]["trip"]["tripId"] = "U"
        self.positions["entity"] = [
            marker("inferred", 17.41, trip="T"),
            marker("reported", 17.42, route="R"),
            marker("opposite", 17.43, route="R", trip="V"),
            marker("unindexed", 17.44, route="PRIVATE-NOT-INDEXED"),
            marker("other", 17.45, trip="V"),
            duplicate, conflicting,
            marker("stale", 17.47, trip="T", stamp=EPOCH-91),
            marker("malformed", 17.48, route="R", trip={"PRIVATE-RAW": 1}),
        ]
        # None of these unknown optional publisher payloads may escape.
        self.status.update(vehicles={"PRIVATE-STATUS": 1},
                           unknown={"raw": "PRIVATE-RAW-STATUS"})
        code, result = self.request()
        self.assertEqual(code, 200, result)
        self.assertEqual(result["status"], "fresh_observations")
        self.assertEqual({p["lat"] for p in result["observations"]}, {17.41, 17.42})
        self.assertEqual(set(result["route_catalog"]), {"R"})
        self.assertEqual(result["route_identity_counts"],
                         {"reported_route": 1, "indexed_trip_route": 2, "unknown": 3})
        self.assertEqual(result["matched_route_count"], 2)
        self.assertEqual(sum(result["route_identity_counts"].values()), result["observed_count"])
        self.check_private(result)
        self.assertEqual(self.calls, [BUS_STATUS, POSITIONS])
        # Different selected route, same cache. No old R markers in this reply.
        code, switched = self.request(("S",))
        self.assertEqual(code, 200)
        self.assertEqual({p["lat"] for p in switched["observations"]}, {17.45})
        self.assertEqual(set(switched["route_catalog"]), {"S"})
        self.assertEqual(self.calls, [BUS_STATUS, POSITIONS])
        self.check_private(switched)

    def test_invalid_optin_and_metro_never_call_new_source(self):
        for kwargs in ({"live": False}, {"live": "true"},
                       {"routes": ()}, {"routes": ("not-indexed",)},
                       {"token": False}, {"routes": ("R",) * 11}):
            code, data = self.request(**kwargs)
            self.assertTrue(code >= 400 or data.get("status") == "invalid_request", data)
        code, metro = self.request((), mode="metro")
        self.assertEqual(code, 200)
        self.assertEqual(metro["status"], "not_supported")
        self.assertEqual(self.calls, [])
        self.check_private(metro)

    def test_stale_provider_generation_cannot_show_fresh_selected_marker(self):
        self.status["generated"] = EPOCH - 91
        self.positions["entity"] = [marker("fresh", 17.4, trip="T")]
        code, result = self.request()
        self.assertEqual(code, 200)
        self.assertEqual(result["status"], "stale_or_unavailable")
        self.assertEqual(result["observations"], [])
        self.assertEqual(result["source_health"]["provider"]["state"], "stale")
        self.assertEqual(self.calls, [BUS_STATUS])
        self.check_private(result)

    def test_version_mismatch_cannot_promote_trip_only_marker(self):
        self.positions["header"]["feedVersion"] = "different-index"
        self.positions["entity"] = [marker("fresh", 17.4, trip="T")]
        code, result = self.request()
        self.assertEqual(code, 200)
        self.assertFalse(result["static_version_match"])
        self.assertEqual(result["observations"], [])
        self.assertEqual(result["matched_route_count"], 0)
        self.assertEqual(result["route_identity_counts"]["unknown"], 1)
        self.assertEqual(result["source_health"]["positions"]["state"], "version_mismatch")
        self.assertEqual(self.calls, [BUS_STATUS, POSITIONS])
        self.check_private(result)

    def test_status_version_conflicts_even_when_positions_version_matches(self):
        self.status["static_feed_version"] = "another-schedule"
        self.positions["entity"] = [marker("fresh", 17.4, trip="T")]
        code, result = self.request()
        self.assertEqual(code, 200, result)
        self.assertEqual(result["source_health"]["positions"]["state"], "version_mismatch")
        self.assertEqual(result["observations"], [])
        self.assertEqual(result["matched_route_count"], 0)
        self.assertEqual(result["route_identity_counts"]["unknown"], 1)
        self.check_private(result)

    def test_noncanonical_entity_timestamps_never_markers(self):
        self.positions["entity"] = [marker("float", 17.4, trip="T", stamp=float(EPOCH-5)),
                                    marker("scientific", 17.41, trip="T",
                                           stamp=f"{EPOCH-5}e0")]
        code, result = self.request()
        self.assertEqual(code, 200)
        self.assertEqual(result["observations"], [])
        self.assertEqual(result["source_health"]["positions"]["entity_counts"]["fresh"], 0)
        self.check_private(result)


    def test_slow_position_response_expires_snapshot_at_completion(self):
        self.positions["entity"] = [marker("fresh", 17.4, trip="T")]
        self.service.clock = lambda: EPOCH if len(self.calls) < 2 else EPOCH + 90
        code, result = self.request()
        self.assertEqual(code, 200, result)
        self.assertEqual(result["checked_at"], EPOCH + 90)
        self.assertEqual(result["status"], "stale_or_unavailable")
        self.assertEqual(result["observations"], [])
        self.assertEqual(result["source_health"]["provider"]["state"], "stale")
        self.assertEqual(self.calls, [BUS_STATUS, POSITIONS])
        self.check_private(result)

    def test_noncanonical_provider_timestamp_blocks_position_request(self):
        self.status["feed_time"] = f"{EPOCH-3}e0"
        self.positions["entity"] = [marker("fresh", 17.4, trip="T")]
        code, result = self.request()
        self.assertEqual(code, 200, result)
        self.assertEqual(result["source_health"]["provider"]["state"], "malformed")
        self.assertEqual(result["observations"], [])
        self.assertEqual(self.calls, [BUS_STATUS])
        self.check_private(result)

    def test_malformed_deleted_flags_do_not_promote_markers(self):
        self.positions["entity"] = [
            marker("string", 17.4, trip="T") | {"isDeleted": "true"},
            marker("integer", 17.41, trip="T") | {"isDeleted": 1},
            marker("null", 17.42, trip="T") | {"isDeleted": None},
            marker("deleted", 17.43, trip="T") | {"isDeleted": True},
            marker("valid", 17.44, trip="T") | {"isDeleted": False},
        ]
        code, result = self.request()
        self.assertEqual(code, 200, result)
        self.assertEqual({p["lat"] for p in result["observations"]}, {17.44})
        self.assertEqual(result["source_health"]["positions"]["entity_counts"]["invalid_or_deleted"], 4)
        self.check_private(result)


if __name__ == "__main__":
    unittest.main()
