"""Loopback checks for fixed-deadline, read-only automatic departure advice."""
import json
import re
import socket
import unittest
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from scripts.evaluate_auto_decision import fixture, FIX_IDS, BASE
from scripts.ui_fixture import server_context
from transitsense import auto_commutes
from transitsense.console import ConsoleService


class AutoAdvisorApiTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.root = Path(tmp) / 'fixture'
        fixture(self.root)
        self.now = BASE - timedelta(minutes=5)
        self.external = []
        def deny(*args, **kwargs):
            self.external.append('provider_or_model')
            raise AssertionError('No provider/model calls allowed')
        connect = socket.socket.connect
        def loopback(sock, addr):
            if not isinstance(addr, tuple) or addr[0] != '127.0.0.1':
                self.external.append('external_socket')
                raise AssertionError('External socket forbidden')
            return connect(sock, addr)
        self.enterContext(patch('socket.socket.connect', loopback))
        self.enterContext(patch('transitsense.console.get_json', side_effect=deny))
        self.svc = ConsoleService(self.root,self.root/'memory.sqlite3',
                                  walk_dir=self.root/'walk',clock=lambda:self.now,
                                  model_factory=deny,live_factory=deny)
        self.origin = self.enterContext(server_context(self.svc))
        with urlopen(self.origin+'/',timeout=5) as rsp:
            self.token = re.search(r'<meta\s+name="transitsense-token"\s+content="([^"]+)"',rsp.read().decode()).group(1)
        self.name='PRIVATE-fixture-profile'
        self.form={'name':self.name,'origin_id':FIX_IDS[0],'destination_id':FIX_IDS[-1],
                   'depart_time':'14:00','arrive_by':'18:00'}
        self.profile=self.ok('save-auto-commute',self.form)['profile']
        self.key={'name':self.name,'revision':self.profile['revision']}
        self.addCleanup(lambda:self.assertEqual(self.external,[]))

    def call(self,action,payload,*,token=True):
        headers={'Content-Type':'application/json','Origin':self.origin}
        if token:headers['X-TransitSense-Token']=self.token
        req=Request(self.origin+'/api/'+action,data=json.dumps(payload).encode(),headers=headers)
        try:
            with urlopen(req,timeout=35) as r:return r.status,json.load(r)
        except HTTPError as err:
            with err:return err.code,json.load(err)

    def ok(self,action,payload):
        status,data=self.call(action,payload)
        self.assertEqual(status,200,data)
        return data

    def compare(self,**extra):
        return self.ok('auto-departure-advisor',self.key|extra)

    def digest(self):
        return sha256(self.svc.memory_db.read_bytes()).hexdigest()

    def edit(self, **form):
        self.profile=self.ok('save-auto-commute',self.form|form|{'expected_revision':self.key['revision']})['profile']
        self.key={'name':self.name,'revision':self.profile['revision']}

    def test_actual_local_planner_exact_deadline_no_writes(self):
        before=self.digest()
        with patch.object(self.svc,'_auto_decision_check',wraps=self.svc._auto_decision_check) as planner:
            result=self.compare()
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual(result['revision'],self.key['revision'])
        self.assertEqual(result['depart_at'],BASE.isoformat())
        self.assertEqual(result['arrive_by'],(BASE+timedelta(hours=4)).isoformat())
        self.assertEqual([r['offset_minutes'] for r in result['slots']],[0,15,30])
        self.assertEqual(result['slots'][0]['status'],'fits_schedule',result)
        self.assertEqual(result['slots'][0]['transfers'],1)
        self.assertTrue(result['slots'][0]['can_apply_departure'])
        self.assertFalse(result['live_requested'])
        self.assertEqual(planner.call_count,3)
        for call in planner.call_args_list:
            req,live=call.args
            self.assertIs(live,False)
            self.assertEqual(req['arrive_by'],result['arrive_by'])
            self.assertTrue(call.kwargs['scope_guard']())
        self.assertEqual(self.digest(),before)
        self.assertEqual(self.ok('auto-commute-history',self.key)['history'],[])
        for raw in (self.name,'PRIVATE-','trip_id','route_id','origin_id','destination_id',self.token):
            self.assertNotIn(raw,json.dumps(result))

    def test_explicit_deadline_normalized_and_validated(self):
        for value in ('18:00','2026-12-25T12:30:00Z'):
            result=self.compare(depart_at=BASE.isoformat(),arrive_by=value)
            self.assertEqual(result['status'],'ok')
            self.assertEqual(result['arrive_by'],(BASE+timedelta(hours=4)).isoformat())
        bad=('17:59','2026-12-25T18:00:01+05:30','2026-12-26T18:00:00+05:30','2026-12-24T18:00:00+05:30',None,'')
        with patch.object(self.svc,'_auto_decision_check') as planner:
            for value in bad:
                with self.subTest(value=value):
                    status,result=self.call('auto-departure-advisor',self.key|{'arrive_by':value})
                    self.assertEqual(result['status'],'invalid_request',result)
            self.assertFalse(planner.called)

    def test_strict_fields_and_token(self):
        before=self.digest()
        with patch.object(self.svc,'_auto_decision_check') as planner:
            for extra in ({'live':False},{'remember':False},{'use_model':False},
                          {'revision':'0'*32},{'name':' '+self.name},
                          {'depart_at':'2026-12-25T14:00+05:99'},{'depart_at':False}):
                with self.subTest(extra=extra):
                    _,result=self.call('auto-departure-advisor',self.key|extra)
                    self.assertEqual(result['status'],'invalid_request',result)
            self.assertFalse(planner.called)
        code,_=self.call('auto-departure-advisor',self.key,token=False)
        self.assertEqual(code,403)
        self.assertEqual(self.digest(),before)

    def test_overnight_absolute_deadline_does_not_move_and_display_only_row(self):
        self.edit(depart_time='23:50',arrive_by='01:00')
        # Check cross-midnight relative deadline reconstruction separately;
        # source fixture has no overnight scheduled trips, so no fitting row.
        base=BASE.replace(hour=23,minute=50)
        fixed=base.replace(hour=1,minute=0)+timedelta(days=1)
        with patch.object(self.svc,'_auto_decision_check',wraps=self.svc._auto_decision_check) as planner:
            real=self.compare(depart_at=base.isoformat())
        self.assertEqual(real['status'],'ok',real)
        self.assertEqual(real['arrive_by'],fixed.isoformat())
        self.assertEqual(planner.call_count,3)
        self.assertTrue(all(c.args[0]['arrive_by']==fixed.isoformat() for c in planner.call_args_list))
        # Projection gate independent of route availability: simulate a valid
        # compare output from the trusted advisor with a fitting midnight row.
        sample=(base+timedelta(minutes=15)).isoformat()
        mock_result={'status':'ok','slots':[{'status':'fits_schedule','depart_at':sample}]}
        with patch('transitsense.auto_departure_advisor.compare',return_value=mock_result):
            projected=self.compare(depart_at=base.isoformat())
        self.assertFalse(projected['slots'][0]['can_apply_departure'])
        self.assertIn('different arrival date',projected['slots'][0]['apply_reason'])

    def test_scope_changes_drop_completed_rows_and_prevent_more_calls(self):
        real=self.svc._auto_decision_check
        def changed(*args,**kwargs):
            result=real(*args,**kwargs)
            auto_commutes.save(self.svc.memory_db,self.name,FIX_IDS[0],FIX_IDS[-1],
                               '14:01','18:00',expected_revision=self.key['revision'])
            return result
        with patch.object(self.svc,'_auto_decision_check',side_effect=changed) as planner:
            result=self.compare()
        self.assertEqual(result['status'],'scope_changed',result)
        self.assertEqual(result['slots'],[])
        self.assertIsNone(result['latest_sampled_fit_index'])
        self.assertEqual(planner.call_count,1)

    def test_source_replacement_and_active_journal_fail_closed(self):
        path=self.root/'bus.sqlite3'
        wal=path.with_name(path.name+'-wal')
        wal.touch()
        with patch.object(self.svc,'_auto_decision_check') as planner:
            _,error=self.call('auto-departure-advisor',self.key)
            self.assertEqual(error['status'],'unavailable')
            self.assertFalse(planner.called)
        wal.unlink()
        real=self.svc._auto_decision_check
        def changed(*args,**kwargs):
            result=real(*args,**kwargs)
            path.touch()
            return result
        with patch.object(self.svc,'_auto_decision_check',side_effect=changed) as planner:
            result=self.compare()
        self.assertEqual(result['status'],'scope_changed',result)
        self.assertEqual(result['slots'],[])
        self.assertEqual(planner.call_count,1)

    def test_missing_saved_deadline_rejects_without_planning(self):
        self.edit(arrive_by=None)
        with patch.object(self.svc,'_auto_decision_check') as planner:
            _,result=self.call('auto-departure-advisor',self.key)
            self.assertEqual(result['status'],'invalid_request')
            self.assertFalse(planner.called)

if __name__=='__main__':unittest.main()
