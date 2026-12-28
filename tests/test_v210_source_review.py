from copy import deepcopy
from io import StringIO
from contextlib import redirect_stdout
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from scripts import observe_source_health as sampler
from scripts import review_source_observation as cli
from transitsense import source_observation_review as policy, source_observability, evidence, map_snapshot
from test_v110_source_sampler import Clock,setup,envelopes,NOW

class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.conn=sqlite3.connect(':memory:')
        self.addCleanup(self.conn.close)
        setup(self.conn)
        self.clock=Clock()
        self.calls=[]

    def observation(self,n=1,mutation=None):
        data={}
        def fetch(url):
            self.calls.append(url)
            if url==map_snapshot.BUS_STATUS:
                data.update(envelopes(self.clock.epoch-2))
                if mutation:mutation(data,len(self.calls)//3+1,self.clock.epoch)
            return deepcopy(data[url])
        return sampler.observe(self.conn,n,fetcher=fetch,clock=self.clock.wall,
                               monotonic=self.clock.monotonic,sleeper=self.clock.sleep)

    def test_actual_sampler_denominators_and_privacy(self):
        result=policy.review(self.observation(3))
        self.assertEqual(result['status'],'passed')
        self.assertEqual(len(self.calls),9)
        self.assertEqual(result['generation_counts']['positions']['forward'],3)
        self.assertEqual(result['generation_counts']['trip_updates']['forward'],3)
        row=result['sample_diagnostics'][0]
        self.assertEqual(row['position_row_freshness'],{'numerator':4,'denominator':5,'percent':80.0})
        self.assertEqual(row['trip_update_row_freshness'],{'numerator':1,'denominator':1,'percent':100.0})
        self.assertEqual(row['hyderabad_index_association'],{'numerator':2,'denominator':3,'percent':66.67})
        self.assertFalse(result['monotonic_request_interval_independently_verified'])
        self.assertNotIn('PRIVATE',json.dumps(result))
        self.assertNotIn('17.41234567',json.dumps(result))

    def test_zero_vs_unknown_and_unavailable(self):
        def mutate(data,i,now):
            data[evidence.POSITIONS]['entity']=[]
            data[evidence.UPDATES]=None
        result=policy.review(self.observation(mutation=mutate))
        row=result['sample_diagnostics'][0]
        self.assertEqual(row['position_row_freshness'],{'numerator':0,'denominator':0,'percent':None})
        self.assertEqual(row['hyderabad_index_association'],{'numerator':0,'denominator':0,'percent':None})
        self.assertIsNone(row['trip_update_row_freshness'])
        self.assertEqual(result['attempt_outcomes']['trip_updates']['unavailable'],1)

    def test_independent_updates_generation_and_repeat(self):
        def mutate(data,i,now):
            # At 46s interval, a fresh update behind position would cross
            # status skew. Keep both timestamps near a shared status stamp.
            d=NOW+36 if i==3 else NOW+17
            if i==1:
                d=NOW+17
            # first 17 and second 17 (repeat), third 36 is too stale/skew
            data[evidence.UPDATES]['header']['timestamp']=d
            if i==1:
                data[map_snapshot.BUS_STATUS]['feed_time']=NOW+1
            elif i==2:
                data[map_snapshot.BUS_STATUS]['feed_time']=NOW+40
            else:
                data[map_snapshot.BUS_STATUS]['feed_time']=NOW+90
        result=policy.review(self.observation(3,mutation=mutate))
        self.assertEqual(result['generation_counts']['positions']['forward'],3)
        self.assertEqual(result['generation_counts']['trip_updates'],
                         {'forward':1,'repeated':1,'nonmonotonic':0,'not_accepted':1})

    def test_rollback_never_becomes_new_update_highwater(self):
        def mutate(data,i,now):
            stamp=NOW+21-i
            data[map_snapshot.BUS_STATUS]['feed_time']=stamp
            data[evidence.UPDATES]['header']['timestamp']=stamp
            if i==1:
                data[evidence.POSITIONS]['header']['timestamp']=stamp
        result=policy.review(self.observation(3,mutation=mutate))
        self.assertEqual(result['generation_counts']['trip_updates'],
                         {'forward':1,'repeated':0,'nonmonotonic':2,'not_accepted':0})
        self.assertEqual(result['generation_counts']['positions']['forward'],2)

    def test_version_mismatch_is_unknown_not_zero(self):
        def mutate(data,i,now):
            data[map_snapshot.BUS_STATUS]['static_feed_version']='PRIVATE-incompatible'
            for endpoint in (evidence.POSITIONS,evidence.UPDATES):
                data[endpoint]['header']['feedVersion']='PRIVATE-incompatible'
        row=policy.review(self.observation(mutation=mutate))['sample_diagnostics'][0]
        self.assertIsNone(row['hyderabad_index_association'])
        self.assertIsNone(row['position_row_freshness'])
        self.assertIsNone(row['trip_update_row_freshness'])

    def test_tampered_envelope_and_derived_series_rejected(self):
        original=self.observation()
        for mut,code in (
            (lambda r:r.__setitem__('samples_completed',True),'sample_budget_mismatch'),
            (lambda r:r.__setitem__('source_attempts',4),'sample_budget_mismatch'),
            (lambda r:r['request_outcomes'][0].__setitem__('positions','unavailable'),'attempt_diagnostic_mismatch'),
            (lambda r:r['request_outcomes'][0].__setitem__('SECRET','PRIVATE'),'invalid_attempt_outcomes'),
            (lambda r:r['observability']['summary'].__setitem__('extra','PRIVATE'),'derived_series_mismatch'),
            (lambda r:r['observability'].__setitem__('samples',True),'derived_series_mismatch'),
        ):
            data=deepcopy(original);mut(data)
            with self.subTest(code=code),self.assertRaisesRegex(policy.ReviewError,code):policy.review(data)

    def test_selection_and_index_scope_rejected_even_with_consistent_series(self):
        data=self.observation()
        records=deepcopy(data['observability']['records'])
        records[0]['hyderabad']['matched_route_observations']=1
        records[0]['hyderabad']['other_indexed_route_observations']-=1
        data['observability']=source_observability.summarize(records)
        with self.assertRaisesRegex(policy.ReviewError,'selected_route_scope_mismatch'):policy.review(data)
        records[0]['hyderabad']['matched_route_observations']=0
        records[0]['hyderabad']['other_indexed_route_observations']+=1
        records[0]['index_version_sha256']='a'*64
        data['observability']=source_observability.summarize(records)
        with self.assertRaisesRegex(policy.ReviewError,'local_index_scope_mismatch'):policy.review(data)

    def test_cli_duplicate_keys_safe_error(self):
        with TemporaryDirectory() as d:
            p=Path(d)/'PRIVATE-report.json'
            p.write_text('{"PRIVATE":1,"PRIVATE":2}',encoding='utf-8')
            with redirect_stdout(StringIO()) as out:rc=cli.main(['--report',str(p)])
            self.assertEqual(rc,1)
            self.assertEqual(json.loads(out.getvalue()),{'status':'failed','failure':'duplicate_json_key'})

if __name__=='__main__':unittest.main()
