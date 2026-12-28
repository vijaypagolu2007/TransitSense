"""Topology and conservative foot-access fixture tests; all local."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import closing
from transitsense.walking import WalkingGraph,_build_graph_from_records,way_policy,node_passable,_base_metadata
from scripts.build_walk_index import NoRedirect, verify_source

A=(17.4000,78.5000);B=(17.4010,78.5000);C=(17.4010,78.5010)
D=(17.4000,78.5010)
def point(p):return {"lat":p[0],"lon":p[1]}
def node(n,p,t=None):return n,*p,t or {}
FOOT={"highway":"footway"}

class WalkingTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.root=Path(t.name);self.target=self.root/"walk.sqlite3"
    def build(self,nodes,ways):
        _build_graph_from_records(nodes,ways,self.target)
        return WalkingGraph(self.root)

    def test_corner_path_is_actual_nodes_not_straight_line(self):
        g=self.build([node(1,A),node(2,B),node(3,C)],
                     [([1,2],FOOT),([2,3],FOOT)])
        self.assertTrue(g.available)
        r=g.route(point(A),point(C))
        self.assertEqual(r["path"],[point(A),point(B),point(C)])
        self.assertGreater(r["distance_m"],200)
        self.assertEqual(r["origin_snap_m"],0)
        self.assertEqual(r["destination_snap_m"],0)
        self.assertIn("not verified",r["note"])

    def test_geometric_crossing_distinct_ids_never_connects(self):
        x=(17.4005,78.5005)
        g=self.build([node(1,A),node(2,x),node(3,C),node(4,B),node(5,x),node(6,D)],
                     [([1,2,3],FOOT),([4,5,6],{**FOOT,"bridge":"yes","layer":"1"})])
        self.assertIsNone(g.route(point(A),point(B)))

    def test_gate_blocks_shared_node_when_unverified(self):
        g=self.build([node(1,A),node(2,B,{"barrier":"gate"}),node(3,C),node(4,D)],
                     [([1,2,3],FOOT),([3,4],FOOT)])
        self.assertIsNone(g.route(point(A),point(C)))

    def test_foot_permission_and_direction(self):
        g=self.build([node(1,A),node(2,B),node(3,C)],
                     [([1,2],{**FOOT,"oneway:foot":"yes"}),([2,3],FOOT)])
        self.assertIsNotNone(g.route(point(A),point(C)))
        self.assertIsNone(g.route(point(C),point(A)))

    def test_private_and_motorway_are_not_shortcuts(self):
        g=self.build([node(1,A),node(2,B),node(3,C),node(4,D)],
                     [([1,2,3],FOOT),([1,4],{**FOOT,"access":"private"}),([4,3],{"highway":"motorway","foot":"yes"})])
        r=g.route(point(A),point(C))
        self.assertEqual(r["path"],[point(A),point(B),point(C)])
        self.assertIsNone(g.route(point(A),point(D)))

    def test_snap_bounds_and_unverified_offset(self):
        g=self.build([node(1,A),node(2,B),node(3,C)], [([1,2,3],FOOT)])
        self.assertIsNone(g.route(point((17.3990,78.5000)),point(C)))
        origin=(17.3997,78.5000)
        r=g.route(point(origin),point(C))
        self.assertEqual(r["path"][0],point(A))
        self.assertGreater(r["origin_snap_m"],20)
        self.assertEqual(r["snap_confidence"],"unverified_gap")
        self.assertGreater(r["estimated_seconds"]*1.2,r["distance_m"])
        self.assertIsNone(g.route(point(origin),point(C),max_distance_m=100))

    def test_ground_snap_not_bridge_interior(self):
        g=self.build([node(1,A),node(2,B),node(3,C),node(4,D)],
                     [([1,2],FOOT),([2,3,4],{**FOOT,"bridge":"yes","layer":"1"})])
        self.assertIsNone(g.route(point(A),point(C)))

    def test_missing_corrupt_mismatched_db_fails(self):
        self.assertFalse(WalkingGraph(self.root).available)
        self.build([node(1,A),node(2,B)], [([1,2],FOOT)])
        with closing(sqlite3.connect(self.target)) as c,c:
            c.execute("UPDATE metadata SET value='bad' WHERE key='sha256'")
        self.assertFalse(WalkingGraph(self.root).available)

    def test_access_rules(self):
        for tags in ({"highway":"motorway","foot":"yes"},{"highway":"trunk"},{"highway":"primary"},
                     {**FOOT,"foot":"no"},{**FOOT,"access":"private"},{**FOOT,"foot:conditional":"no @ (sunset-sunrise)"},
                     {**FOOT,"area":"yes"},{"highway":"cycleway"}):
            self.assertIsNone(way_policy(tags),tags)
        self.assertIsNotNone(way_policy({"highway":"primary","sidewalk":"both"}))
        self.assertIsNotNone(way_policy({**FOOT,"access":"private","foot":"yes"}))
        self.assertFalse(node_passable({"barrier":"gate","access":"private"}))
        self.assertTrue(node_passable({"barrier":"bollard"}))

    def test_refresh_provenance_is_explicit_and_returned(self):
        meta=_base_metadata()
        meta.update(sha256="a"*64,snapshot="2026-12-26T00:00:00Z",snapshot_basis="server_last_modified",
                    retrieved_at="2026-12-26T00:30:00Z")
        _build_graph_from_records([node(1,A),node(2,B)],[([1,2],FOOT)],self.target,meta)
        g=WalkingGraph(self.root)
        self.assertTrue(g.available)
        evidence=g.route(point(A),point(B))["evidence"]
        self.assertEqual(evidence["sha256"],"a"*64)
        self.assertEqual(evidence["snapshot"],meta["snapshot"])
        with closing(sqlite3.connect(self.target)) as c,c:
            c.execute("UPDATE metadata SET value='fictional' WHERE key='snapshot_basis'")
        self.assertFalse(WalkingGraph(self.root).available)
        self.assertIsNone(g.route(point(A),point(B)))

    def test_canonical_source_refresh_guards(self):
        with self.assertRaisesRegex(ValueError,"redirect"):
            NoRedirect().redirect_request()
        pbf=self.root/"fixture.pbf";pbf.write_bytes(b"not pinned")
        with self.assertRaisesRegex(ValueError,"hash"):
            verify_source(pbf)

if __name__=="__main__":unittest.main()
