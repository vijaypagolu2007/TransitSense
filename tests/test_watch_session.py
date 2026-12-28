from datetime import datetime,timedelta,timezone
import unittest
from transitsense.watch_session import WatchSessions,POLL_SECONDS
PROFILE={'name':'Saved walk','revision':'revision-A'}
T0=datetime(2026,12,25,12,0,tzinfo=timezone.utc);E=int(T0.timestamp())
class WatchSessionTests(unittest.TestCase):
    def setUp(self):
        self.mono=100.0;self.manager=WatchSessions(lambda:self.mono)
    def advance(self,seconds):self.mono+=seconds
    def begin(self,mins=20,now=E):
        departure=datetime.fromtimestamp(now,timezone.utc)+timedelta(minutes=mins)
        return self.manager.start(PROFILE,departure,departure+timedelta(hours=1),now)
    def test_start_no_attempt_and_single_owner(self):
        s=self.begin();p=self.manager.public(s,E)
        self.assertEqual(p['remaining_seconds'],1200);self.assertEqual(p['next_poll_after_seconds'],0)
        self.assertEqual(p['events'],[]);self.assertIsNone(self.begin())
        self.assertIsNone(self.manager.find('forged',E));self.assertFalse(self.manager.stop('forged',E));self.assertIs(self.manager.find(s.id,E),s)
    def test_restart_does_not_bypass_attempt_cooldown(self):
        s=self.begin();self.assertTrue(self.manager.reserve(s,E));self.advance(25);self.manager.complete_attempt()
        self.assertTrue(self.manager.stop(s.id,E+25));new=self.begin(now=E+25)
        self.assertNotEqual(s.id,new.id);self.assertFalse(self.manager.stop(s.id,E+25))
        self.assertFalse(self.manager.reserve(new,E+25));self.assertEqual(self.manager.public(new,E+25)['next_poll_after_seconds'],POLL_SECONDS)
        self.advance(59);self.assertFalse(self.manager.reserve(new,E+84));self.advance(1);self.assertTrue(self.manager.reserve(new,E+85))
    def test_wall_rollback_cannot_extend_monotonic_ttl(self):
        s=self.begin(mins=1);self.assertTrue(self.manager.reserve(s,E));self.advance(60)
        self.assertIsNone(self.manager.find(s.id,E-500));self.assertFalse(self.manager.reserve(s,E-500))
    def test_wall_departure_guard(self):
        s=self.begin(mins=1);self.assertIsNone(self.manager.find(s.id,E+60))
    def test_idle_lease_and_finite_session(self):
        s=self.begin(mins=120);self.advance(150);self.assertIsNone(self.manager.find(s.id,E+150))
        s=self.begin(mins=120,now=E+150)
        for i in range(30):
            self.assertTrue(self.manager.reserve(s,E+150+i*60));self.manager.complete_attempt();self.advance(60)
        self.assertIsNone(self.manager.find(s.id,E+1950))
    def test_slow_attempt_renews_idle_not_hard_expiry(self):
        s=self.begin();self.assertTrue(self.manager.reserve(s,E));self.advance(100);self.manager.complete_attempt()
        self.advance(60);self.assertTrue(self.manager.reserve(s,E+160))
        self.assertEqual(s.expires_at,E+1200)
    def test_invalid_dates_and_deadline(self):
        for mins in (0,-1,121):
            with self.assertRaises(ValueError):self.begin(mins=mins)
        with self.assertRaises(ValueError):self.manager.start(PROFILE,T0+timedelta(minutes=5),T0,E)
    def test_revision_invalidation_and_private_timeline_copy(self):
        s=self.begin();s.state={'events':[{'kind':'baseline'}]};out=self.manager.public(s,E);out['events'][0]['kind']='tamper'
        self.assertEqual(s.state['events'][0]['kind'],'baseline')
        self.manager.invalidate(PROFILE['name'],PROFILE['revision']);self.assertIs(self.manager.active,s)
        self.manager.invalidate('other',None);self.assertIs(self.manager.active,s)
        self.manager.invalidate(PROFILE['name'],'changed');self.assertIsNone(self.manager.active)
