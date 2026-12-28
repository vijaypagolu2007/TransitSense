"""Offline checks for aggregate-only identity audit (no provider requests)."""
import unittest
from scripts.audit_live_identity import classify,canonical,source_gate
from transitsense.map_snapshot import _point_observations

class IdentityAuditTests(unittest.TestCase):
    def test_exact_and_missing_descriptors(self):
        routes={'r1','r2'};trips={'t1':'r1'}
        def test(route,trip,expected,associated=None,rel=None):
            self.assertEqual(classify((route,trip,None,None,None,rel),routes,trips),(expected,associated))
        test(None,None,'missing_both')
        test('r1','t1','exact_route_with_exact_trip','r1')
        test('r1',None,'exact_route_only','r1')
        test('r1','other','exact_route_trip_outside_index','r1')
        test(None,'t1','exact_trip_to_route_missing_route','r1')
        test('r2','t1','descriptor_conflict')
        test('outside','outside','outside_local_index')
        test('','t1','malformed_descriptor')
        test(None,'t1','invalid_relationship',rel='CANCELED')

    def test_dedup_exact_duplicate_and_conflict(self):
        def row(entity,trip):
            return {'id':entity,'vehicle':{'position':{'latitude':17.3,'longitude':78.4},'timestamp':1000,'vehicle':{'id':'same'},'trip':{'tripId':trip,'routeId':'r1'}}}
        same=[row('e1','t1'),row('e2','t1')]
        counts,descs=canonical(same,1000)
        self.assertEqual(counts['qualifying'],1)
        self.assertEqual(len(_point_observations(same,1000)),1)
        conflict=[row('e1','t1'),row('e2','t2')]
        counts,descs=canonical(conflict,1000)
        self.assertEqual(counts['qualifying'],0)
        self.assertEqual(counts['conflicting_identity_keys'],1)
        self.assertEqual(len(_point_observations(conflict,1000)),1)

    def test_source_gates(self):
        good={'header':{'timestamp':1000,'feedVersion':'v1'},'entity':[]}
        self.assertEqual(source_gate(good,1000,'v1',1000)[0],'accepted')
        self.assertEqual(source_gate(good,1000,'v2',1000)[0],'version_missing_or_mismatch')
        self.assertEqual(source_gate(good,1000,'v1',950)[0],'stale_or_out_of_sync')
        self.assertEqual(source_gate(good,1100,'v1',1000)[0],'stale_or_out_of_sync')
        self.assertEqual(source_gate(None,1000,'v1',1000)[0],'unavailable')

if __name__=='__main__':unittest.main()
