"""Reject final named-profile projection races on the V27 stress-only path."""
from unittest.mock import patch
import unittest
import test_v80_agent_api as fixtures
from transitsense import auto_commutes


class FinalStressScopeTests(unittest.TestCase):
    call=fixtures.CommuteAgentApiTests.call
    ok=fixtures.CommuteAgentApiTests.ok
    digest=fixtures.CommuteAgentApiTests.digest

    def setUp(self):
        fixtures.CommuteAgentApiTests.setUp(self)
        self.before=self.digest()

    def rejected(self, code, result):
        self.assertTrue(code>=400 or result.get("status")=="unavailable",result)
        for private in ("schedule_stress","journeys","profile","decision"):
            self.assertNotIn(private,result)
        self.assertEqual(self.provider_calls,[])
        self.assertEqual(self.model_factories,0)
        self.assertEqual(self.digest(),self.before)

    def test_wal_appears_after_final_named_profile_projection(self):
        actual=self.svc._named_auto
        journal=self.root/"bus.sqlite3-wal"
        def changed(profile):
            result=actual(profile)
            journal.touch()
            return result
        try:
            with patch.object(self.svc,"_named_auto",side_effect=changed):
                code,result=self.call("check-auto-commute",self.key|{"stress":True})
            self.rejected(code,result)
        finally:
            journal.unlink(missing_ok=True)

    def test_saved_preference_changed_with_same_revision_during_projection(self):
        actual=self.svc._named_auto
        old_get=auto_commutes.get
        modified=[False]
        def changed(profile):
            result=actual(profile)
            modified[0]=True
            return result
        def get(db,name):
            row=old_get(db,name)
            if row is not None and modified[0]:
                return {**row,"arrive_by":"16:45"}
            return row
        with patch.object(self.svc,"_named_auto",side_effect=changed),patch.object(auto_commutes,"get",side_effect=get):
            code,result=self.call("check-auto-commute",self.key|{"stress":True})
        self.rejected(code,result)


if __name__=="__main__": unittest.main()
