"""Spelling suggestions never replace exact point selection or source proof."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from transitsense import places, point_catalog, point_discovery as discovery
from transitsense.gtfs import SCHEMA

class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        t = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(t)/"points.json"
        self.enterContext(patch.object(places,"DATA_PATH",self.path))
        self.addCleanup(places._read_catalog.cache_clear)
        self.path.write_text(json.dumps({"type":"FeatureCollection","features":[
            {"type":"Feature","properties":{"name":name,"kind":"place","class":"suburb"},
             "geometry":{"type":"Point","coordinates":[78.44+i*.001,17.44]}}
            for i,name in enumerate(["Central Garden","Ameerpet","Café Garden","హైదరాబాద్","Attraction <unsafe>"])]}))
        self.conn=sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.executescript(SCHEMA)
        self.conn.executemany("INSERT INTO metadata VALUES (?,?)",[("mode","bus"),("feed_version","test-v1")])

    def stop(self,sid,name,valid=True):
        self.conn.execute("INSERT INTO stops VALUES (?,?,?,?,?,?)",(sid,name,17.44,78.44,"private",0))
        self.conn.execute("INSERT OR IGNORE INTO routes VALUES (?,?,?)",("R","R","R"))
        if valid:
            self.conn.execute("INSERT INTO trips VALUES (?,?,?,?,?)",("trip-"+sid,"R","schedule","",0))
        self.conn.execute("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",("trip-"+sid,1,sid,100,110,1,0,0))

    def search(self,q,limit=10):
        return discovery.search(q,limit,bus_conn=self.conn)

    def test_literal_results_unchanged_and_no_suggestions(self):
        self.stop("abC123","Ameerpet")
        for q in ["Ameerpet","ＡＭＥＥＲＰＥＴ","abC123","Cafe\u0301 Garden","హైదరాబాద్","Amee"]:
            result=self.search(q)
            base=point_catalog.search(q,bus_conn=self.conn)
            self.assertTrue(base["candidates"])
            self.assertEqual({k:result[k] for k in base},base)
            self.assertEqual(result["suggestions"],[])

    def test_typo_transposition_and_exact_anchor(self):
        result=self.search("Central Gardne")
        self.assertFalse(result["candidates"])
        self.assertEqual(len(result["suggestions"]),1)
        row=result["suggestions"][0]
        original={"entry_type":"public_place",**places.search_places("Central Garden")[0]}
        self.assertEqual({k:row[k] for k in original},original)
        self.assertEqual(row["edit_distance"],1)
        self.assertTrue(row["requires_explicit_selection"])
        self.assertEqual(row["match_basis"],"possible_spelling")

    def test_bus_candidate_preserves_id_coordinates_and_filters_orphans(self):
        self.stop("correct","Rathifile")
        self.stop("orphan","Rathifile",False)
        r=self.search("Rathifle")
        self.assertEqual([p["stop_id"] for p in r["suggestions"]],["correct"])
        self.assertEqual(r["suggestions"][0]["lat"],17.44)
        self.assertNotIn("private",json.dumps(r))
        self.assertNotIn("trip-correct",json.dumps(r))

    def test_unavailable_optional_source(self):
        result=discovery.search("Amerpet")
        self.assertEqual(result["availability"],{"gazetteer":True,"bus_stops":False})
        self.assertEqual(result["suggestions"][0]["name"],"Ameerpet")
        self.path.unlink()
        self.assertEqual(discovery.search("Amerpet")["suggestions"],[])

    def test_short_high_noise_numeric_and_malformed_query(self):
        for q in ["Amr","12345","12-3 Ameerpt","@Ameerpt","Ameerpt!","zzzzzzzzzz"]:
            self.assertEqual(self.search(q)["suggestions"],[],q)
        for q in ["<xyz>","Ameerpt\x00","Ameerpt\u202e","x"*121]:
            with self.assertRaises(ValueError):self.search(q)
        for limit in [True,0,21]:
            with self.assertRaises(ValueError):self.search("Ameerpt",limit)

    def test_unicode_no_transliteration_or_accent_stripping(self):
        row=self.search("Café Gardne")["suggestions"][0]
        self.assertEqual(row["name"],"Café Garden")
        self.assertEqual(self.search("Hyderabad")["suggestions"],[])
        # Source name's accent is not discarded; replacing it counts as edit.
        self.assertEqual(discovery._distance("cafe","café",1),1)

    def test_limit_and_deterministic_order(self):
        self.stop("z","Ameerpet")
        self.stop("a","Ameerpet")
        r=self.search("Amerepet",2)
        self.assertEqual(len(r["suggestions"]),2)
        self.assertEqual(r["suggestions"][0]["entry_type"],"public_place")
        self.assertEqual(r["suggestions"][1]["stop_id"],"a")
        self.assertEqual(r,self.search("Amerepet",2))

    def test_distance_cap(self):
        for a,b,cap,want in [("abcde","abced",1,1),("abcdef","abxxef",1,None),
                           ("abcdef","abxxef",2,2),("abdef","abcdef",1,1),
                           ("abcde","xyabcde",1,None),("","",1,0)]:
            self.assertEqual(discovery._distance(a,b,cap),want)
if __name__=="__main__":
    unittest.main()
