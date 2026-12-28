"""Controlled replays of ambiguous bus feeds. No network, models or user data."""
from copy import deepcopy
from contextlib import closing
from datetime import timedelta
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import evaluate_auto_decision as replay
from test_v20_board_qa import board_fixture, STOP
from transitsense import evidence, live
from transitsense.source_health import MAX_ENTITIES
from transitsense.console import ConsoleService


class FeedDecodingTests(unittest.TestCase):
    def test_ambiguous_wire_values_rejected_before_matching(self):
        for raw in (
            b'{"header":{"timestamp":1,"timestamp":2}}',
            b'{"entity":[{"tripUpdate":{"trip":{"scheduleRelationship":0,"scheduleRelationship":3}}}]}',
            b'{"entity":[{"tripUpdate":{"timestamp":NaN}}]}',
            b'{"entity":[{"vehicle":{"position":{"latitude":Infinity}}}]}',
        ):
            with self.subTest(raw=raw), patch.object(live, "build_opener") as opener:
                opener.return_value.open.return_value.__enter__.return_value.read.return_value = raw
                with self.assertRaises(ValueError):
                    live.get_json(evidence.UPDATES)


class AutomaticDecisionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "fixture"
        replay.fixture(self.root)
        self.now = replay.BASE - timedelta(minutes=5)
        with closing(sqlite3.connect(self.root / "bus.sqlite3")) as conn:
            self.version = dict(conn.execute("SELECT key,value FROM metadata"))["feed_version"]

    def choose(self, scenario, mutate):
        svc = ConsoleService(self.root, self.root / "absent.sqlite3",
                             walk_dir=self.root / "walk", clock=lambda: self.now)
        feeds = replay.feeds(scenario, int(self.now.timestamp()), self.version)
        raw = feeds[evidence.UPDATES]
        entity = raw["entity"][0]
        mutate(raw, entity, entity["tripUpdate"])
        with patch("transitsense.console.get_json", side_effect=feeds.__getitem__) as fetch:
            response = svc.dispatch("auto-bus-decision", replay.payload(live=True))
        self.assertEqual(response["status"], "ok")
        self.assertEqual(fetch.call_count, 2)
        self.assertFalse(svc.memory_db.exists())
        decision = response["decision"]
        return decision["recommended_index"], decision["candidate_assessments"][0]["disrupted"]

    def test_malformed_disruption_does_not_redirect_the_commuter(self):
        for scenario, mutate in (
            ("first_cancel", lambda f, e, u: e.update(isDeleted="false")),
            ("first_cancel", lambda f, e, u: u.update(timestamp=float(u["timestamp"]))),
            ("first_cancel", lambda f, e, u: f["header"].update(timestamp=str(u["timestamp"])+"e0")),
            ("first_cancel", lambda f, e, u: u["trip"].update(scheduleRelationship=3.0)),
            ("first_cancel", lambda f, e, u: u["trip"].update(directionId="0e0")),
            ("first_skip", lambda f, e, u: u["stopTimeUpdate"][0].update(stopSequence=1.0)),
            ("first_skip", lambda f, e, u: u["stopTimeUpdate"][0].update(scheduleRelationship=1.0)),
        ):
            with self.subTest(scenario=scenario, line=mutate.__code__.co_firstlineno):
                self.assertEqual(self.choose(scenario, mutate), (0, False))

    def test_repeated_exact_cancellation_still_redirects(self):
        def duplicate(feed, entity, update):
            update.update(timestamp=str(update["timestamp"]))
            update["trip"].update(scheduleRelationship=3, directionId="0")
            feed["entity"].append(deepcopy(entity))
        self.assertEqual(self.choose("first_cancel", duplicate), (1, True))


class ConflictingBoardTests(unittest.TestCase):
    def test_header_alone_or_oversized_snapshot_cannot_validate_a_cancellation(self):
        for rows in (None, [None] * (MAX_ENTITIES + 1)):
            with self.subTest(missing=rows is None), board_fixture() as (svc, feeds, calls):
                positions = feeds[evidence.POSITIONS]
                if rows is None:
                    del positions["entity"]
                else:
                    positions["entity"] = rows
                board = svc.dispatch("stop-board", {"stop_id": STOP, "live": True})
                self.assertEqual(board["live_source_state"], "malformed")
                self.assertEqual(board["departures"][1]["live_evidence"]["status"], "unknown")
                self.assertCountEqual(calls, [evidence.POSITIONS, evidence.UPDATES])

    def test_one_dated_trip_both_scheduled_and_canceled_in_either_order(self):
        for reverse in (True, False):
            with self.subTest(reverse=reverse), board_fixture() as (svc, feeds, calls):
                rows = feeds[evidence.UPDATES]["entity"]
                canceled = deepcopy(rows[0])
                canceled["tripUpdate"]["trip"]["scheduleRelationship"] = "CANCELED"
                canceled["tripUpdate"]["stopTimeUpdate"] = []
                rows.append(canceled)
                if reverse:
                    rows.reverse()
                board = svc.dispatch("stop-board", {"stop_id": STOP, "live": True})
                entries = [row["live_evidence"] for row in board["departures"]]
                self.assertEqual(entries[0]["status"], "unknown")
                self.assertNotIn("departure_estimate", entries[0])
                self.assertEqual(entries[1]["status"], "provider_cancellation_reported")
                self.assertEqual(entries[2]["status"], "provider_board_stop_skipped_reported")
                self.assertCountEqual(calls, [evidence.POSITIONS, evidence.UPDATES])
