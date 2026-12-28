"""Scheduled shape evidence: fixture archives, never network-dependent."""
import hashlib
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

from transitsense.gtfs import build_index, open_index
from transitsense.map_geometry import leg_geometry
from transitsense.shape_geometry import build_shape_index, load_shape_geometry, _alignment

STOPS = (("A",17.40,78.50),("B",17.41,78.51),("C",17.42,78.52))
SHAPE = ((17.40,78.50),(17.40,78.51),(17.41,78.51),(17.42,78.51),(17.42,78.52))
LEG = dict(trip_id="T",route_id="R",from_sequence=2,to_sequence=3,from_stop_id="B",to_stop_id="C")


class ShapeTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.root=Path(t.name); self.archive=self.root/"feed.zip"
        self.shape_dir=self.root/"shapes"; self.index=self.root/"metro.sqlite3"
        self.sidecar=self.shape_dir/"metro-shapes.sqlite3"

    def make(self, shape=SHAPE, include=True, sequence_duplicate=False):
        source={
            "agency.txt":"agency_name,agency_timezone\nFixture,Asia/Kolkata\n",
            "stops.txt":"stop_id,stop_name,stop_lat,stop_lon\n"+"".join(f"{sid},{sid},{lat},{lon}\n" for sid,lat,lon in STOPS),
            "routes.txt":"route_id,route_short_name,route_long_name\nR,10,Fixture\n",
            "trips.txt":"route_id,trip_id,service_id,shape_id\nR,T,S,Shape\n",
            "stop_times.txt":"trip_id,stop_sequence,stop_id,arrival_time,departure_time\n"+
                "".join(f"T,{i+1},{s[0]},08:{i*10:02}:00,08:{i*10:02}:00\n" for i,s in enumerate(STOPS)),
            "calendar.txt":"service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\nS,1,1,1,1,1,1,1,20261201,20261231\n",
            "feed_info.txt":"feed_version\nfixture-v1\n"}
        if include:
            source["shapes.txt"]="shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence\n"+"".join(
                f"Shape,{lat},{lon},{1 if sequence_duplicate else i+1}\n" for i,(lat,lon) in enumerate(shape))
            source["shapes.txt"]+="Unretained,17.4,78.5,1\nUnretained,17.5,78.6,2\n"
        with ZipFile(self.archive,"w") as z:
            for name,content in source.items():
                z.writestr(name,content)
        build_index("metro",self.index,self.archive)

    def build(self):
        return build_shape_index("metro",self.root,self.shape_dir,self.archive)

    def get(self, leg=LEG):
        with closing(open_index(self.index)) as c:
            schematic=leg_geometry(c,leg)
            return load_shape_geometry(c,leg,schematic,self.shape_dir),schematic

    def test_valid_shape_preserves_exact_stops_and_source_bends(self):
        self.make(); before=hashlib.sha256(self.index.read_bytes()).hexdigest()
        stats=self.build()
        self.assertEqual((stats["shapes"],stats["shape_trips"]),(1,1))
        self.assertEqual(hashlib.sha256(self.index.read_bytes()).hexdigest(),before)
        g,s=self.get()
        self.assertEqual(g["type"],"gtfs_shape")
        self.assertEqual(g["points"],s["points"])
        self.assertEqual(g["path"],[{"lat":a,"lon":b} for a,b in SHAPE[2:]])
        self.assertEqual(g["evidence"]["max_stop_alignment_m"],0)
        self.assertEqual(g["evidence"]["sha256"],stats["static_sha256"])
        self.assertEqual(g["evidence"]["source"],"Local GTFS index")
        self.assertTrue(g["evidence"]["publisher_source"].startswith("https://"))
        self.assertIn("not a surveyed",g["note"])

    def test_missing_sidecar_falls_back(self):
        self.make()
        self.assertIsNone(self.get()[0])

    def test_wrong_hash_never_replaces_good_sidecar(self):
        self.make();self.build()
        before=hashlib.sha256(self.sidecar.read_bytes()).hexdigest()
        with ZipFile(self.archive,"a") as z:z.writestr("extra.txt","changed")
        with self.assertRaisesRegex(ValueError,"hash"):
            self.build()
        self.assertEqual(hashlib.sha256(self.sidecar.read_bytes()).hexdigest(),before)

    def test_mismatched_metadata_and_bad_blob_fall_back(self):
        self.make();self.build()
        with closing(sqlite3.connect(self.sidecar)) as c,c:
            c.execute("UPDATE metadata SET value='bad' WHERE key='sha256'")
        self.assertIsNone(self.get()[0])
        self.build()
        with closing(sqlite3.connect(self.sidecar)) as c,c:
            c.execute("UPDATE shapes SET vertices=x'FF'")
        self.assertIsNone(self.get()[0])

    def test_wrong_identity_rejected(self):
        self.make();self.build()
        self.assertIsNone(self.get({**LEG,"route_id":"other"})[0])
        self.assertIsNone(self.get({**LEG,"from_stop_id":"A"})[0])

    def test_full_trip_matching_rejects_reverse(self):
        self.make(tuple(reversed(SHAPE)));self.build()
        self.assertIsNone(self.get()[0])

    def test_missing_middle_stop_geometry_falls_back(self):
        # Shape goes from A to C but avoids the scheduled B stop by >1km.
        self.make((SHAPE[0],(17.40,78.52),SHAPE[-1]));self.build()
        self.assertIsNone(self.get()[0])

    def test_missing_and_duplicate_shapes_not_invented(self):
        self.make(include=False)
        with self.assertRaisesRegex(ValueError,"no published"):
            self.build()
        self.make(sequence_duplicate=True)
        with self.assertRaisesRegex(ValueError,"No usable"):
            self.build()

    def test_ambiguous_loop_rejected(self):
        loop=(SHAPE[0],SHAPE[2],(17.415,78.515),(17.416,78.505),SHAPE[2],SHAPE[-1])
        self.assertIsNone(_alignment(loop,[(lat,lon) for _,lat,lon in STOPS]))


if __name__=="__main__":unittest.main()
