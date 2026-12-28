"""Real evidence adapter with in-memory schedule; no disk/provider/model writes."""
import copy
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from transitsense import auto_commutes,console,evidence,walking,walk_to_stops
import test_v30_auto_policy as fixture


class FetchGuardTests(unittest.TestCase):
    trip=fixture.AutomaticTransferPolicyTests.trip

    def setUp(self):
        fixture.AutomaticTransferPolicyTests.setUp(self)
        self.now=fixture.AT
        self.version='fixture-v30'
        self.calls=[]
        self.changed=False
        self.profile={'name':'fixture','revision':'old-revision','origin_id':'O','destination_id':'D',
                      'depart_time':'14:00','arrive_by':'16:00'}
        self.svc=console.ConsoleService(Path('fixture-index'),Path('fixture-absent-memory.sqlite3'),
                                       walk_dir=Path('fixture-walk'),shape_dir=Path('fixture-shapes'),
                                       clock=lambda:self.now)
        self.enterContext(patch.object(self.svc,'_index',return_value=self.conn))
        self.enterContext(patch.object(walking,'WalkingGraph',return_value=self.graph))
        self.enterContext(patch.object(walk_to_stops,'verify_directed_path',return_value=True))
        self.enterContext(patch.object(console,'_add_names'))
        old_stat=Path.stat
        def stat(path,*args,**kwargs):
            if path==self.svc.index_dir/'bus.sqlite3':
                return SimpleNamespace(st_dev=1,st_ino=2,st_size=3,st_mtime_ns=5 if self.changed else 4,st_ctime_ns=6)
            return old_stat(path,*args,**kwargs)
        self.enterContext(patch.object(Path,'stat',stat))

    def payload(self):
        return {'origin_id':'O','destination_id':'D','depart_at':fixture.AT.isoformat(),
                'arrive_by':(fixture.AT+timedelta(hours=2)).isoformat()}

    def feed(self,url):
        self.calls.append(url)
        return {'header':{'timestamp':int(self.now.timestamp()),'feedVersion':self.version,'incrementality':'FULL_DATASET'},'entity':[]}

    def test_source_changed_in_first_fetch_blocks_second(self):
        def mutate(url):
            value=self.feed(url);self.changed=True;return value
        with patch.object(console,'get_json',side_effect=mutate):
            with self.assertRaises(console.Unavailable):
                self.svc._auto_decision_check(self.payload(),True)
        self.assertEqual(self.calls,[evidence.POSITIONS])

    def test_saved_revision_changed_in_first_fetch_blocks_second_and_remember(self):
        current=[self.profile]
        def mutate(url):
            value=self.feed(url);current[0]={**self.profile,'revision':'new-revision'};return value
        with patch.object(auto_commutes,'get',side_effect=lambda *a:copy.deepcopy(current[0])), \
                patch.object(auto_commutes,'record') as record,patch.object(console,'get_json',side_effect=mutate):
            with self.assertRaises(console.BadRequest):
                self.svc._check_auto_commute({'name':'fixture','revision':'old-revision','live':True,'remember':True})
            record.assert_not_called()
        self.assertEqual(self.calls,[evidence.POSITIONS])

    def test_live_window_ends_inside_first_fetch_blocks_second(self):
        def mutate(url):
            value=self.feed(url);self.now=fixture.AT+timedelta(seconds=61);return value
        with patch.object(console,'get_json',side_effect=mutate):
            with self.assertRaises(console.BadRequest):
                self.svc._auto_decision_check(self.payload(),True)
        self.assertEqual(self.calls,[evidence.POSITIONS])

    def test_unchanged_current_scope_uses_both_fixed_sources(self):
        with patch.object(console,'get_json',side_effect=self.feed):
            out=self.svc._auto_decision_check(self.payload(),True)
        self.assertEqual(out['status'],'ok')
        self.assertIsNotNone(out['decision']['recommended_index'])
        self.assertEqual(self.calls,[evidence.POSITIONS,evidence.UPDATES])

    def test_malformed_utc_offsets_reject_before_provider(self):
        malformed=('2026-12-25T14:00+05:99','2026-12-25T14:00+05:30:90',
                   '2026-12-25T14:00+24:00','2026-12-25T14:00+0530')
        with patch.object(console,'get_json',side_effect=self.feed) as fetch:
            for bad in malformed:
                for key in ('depart_at','arrive_by'):
                    with self.subTest(bad=bad,key=key):
                        with self.assertRaises(console.BadRequest):
                            self.svc._auto_decision_check({**self.payload(),key:bad},True)
                        with self.assertRaises(console.BadRequest):
                            self.svc._auto_bus_walk_transfer({**self.payload(),key:bad})
                with patch.object(auto_commutes,'get',return_value=self.profile):
                    with self.assertRaises(console.BadRequest):
                        self.svc._check_auto_commute({'name':'fixture','revision':'old-revision','live':True,'remember':True,'depart_at':bad})
            fetch.assert_not_called()
        self.assertEqual(console._auto_instant('2026-12-25T14:00'),fixture.AT)
        self.assertEqual(console._auto_instant('2026-12-25T08:30Z'),fixture.AT)
        self.assertEqual(console._auto_instant('2026-12-25T14:00:00+05:30'),fixture.AT)


if __name__=='__main__':unittest.main()
