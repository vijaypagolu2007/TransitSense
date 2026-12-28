"""Independent final release local-memory and legacy read privacy regressions."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json,sqlite3,unittest

from transitsense import commutes
from transitsense.console import ConsoleService

class LegacyReadPrivacy(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        self.db=self.root/"memory.sqlite3"
    def profile(self):
        return commutes.save_commute(self.db,"fixture","bus","ORIGIN","DEST","08:00","09:00",0)
    def test_legacy_extra_column_does_not_escape_profile_or_state(self):
        expected=self.profile()
        with closing(sqlite3.connect(self.db)) as c,c:
            c.execute("ALTER TABLE commutes ADD COLUMN raw_private")
            c.execute("UPDATE commutes SET raw_private='raw provider private value'")
        before=self.db.read_bytes()
        self.assertEqual(commutes.get_commute(self.db,"fixture"),expected)
        self.assertEqual(commutes.list_commutes(self.db),[expected])
        state=ConsoleService(self.root,self.db).state()
        self.assertNotIn("raw provider private value",json.dumps(state))
        self.assertNotIn("raw_private",json.dumps(state))
        self.assertEqual(self.db.read_bytes(),before)
    def test_corrupted_prior_observation_never_exposes_raw_provider_payload(self):
        self.profile()
        stamped=1798165800
        for bad in ({"status":"route_observed","matched_buses":3,"static_route_id":"R","static_feed_version":"V","vehicle_id":"PRIVATE"},
                    {"status":"route_observed","matched_buses":3,"coordinates":[17.4,78.5]},
                    {"status":"route_observed","matched_buses":True},
                    {"status":"route_observed","matched_buses":3,"static_route_id":"../../private path"}):
            with closing(sqlite3.connect(self.db)) as c,c:
                c.execute("INSERT OR REPLACE INTO commute_observations VALUES (?,?,?,?)",("fixture",stamped,stamped-5,json.dumps(bad)))
            before=self.db.read_bytes()
            with self.subTest(bad=bad):
                self.assertIsNone(commutes.get_commute_observation(self.db,"fixture"))
                self.assertEqual(self.db.read_bytes(),before)
        with closing(sqlite3.connect(self.db)) as c,c:
            c.execute("UPDATE commute_observations SET summary='not-json'")
        before=self.db.read_bytes()
        self.assertIsNone(commutes.get_commute_observation(self.db,"fixture"))
        self.assertEqual(self.db.read_bytes(),before)
    def test_absent_legacy_profile_mutation_does_not_initialize_other_memory(self):
        with closing(sqlite3.connect(self.db)) as c,c:
            c.execute("CREATE TABLE unrelated (x TEXT)")
            c.execute("INSERT INTO unrelated VALUES ('keep')")
        before=self.db.read_bytes()
        self.assertFalse(commutes.forget_commute(self.db,"missing"))
        self.assertEqual(self.db.read_bytes(),before)
        commutes.record_commute_observation(self.db,"missing",{"status":"route_observed","matched_buses":2,
           "feed_timestamp":1798165795,"static_route_id":"R","static_feed_version":"V"},1798165800)
        self.assertEqual(self.db.read_bytes(),before)
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(),[("unrelated",)])
