import io
import json
import unittest
import zipfile
from transitsense.live import parse_positions,bus_health,live_routes,route_report,metro_health
from transitsense.catalog import parse_catalog
from transitsense.memory import connect,save,load,record,history

T=1798180903
def pos(i="1",r="cityRoute",trip="trip1",lat=17.4,lon=78.5,ts=T):
    return {"id":i,"vehicle":{"vehicle":{"id":i},"position":{"latitude":lat,"longitude":lon},"timestamp":str(ts),"trip":{"routeId":r,"tripId":trip}}}
def feed(*es,ts=T,version="v1",inc="FULL_DATASET"):
    return {"header":{"timestamp":str(ts),"feedVersion":version,"incrementality":inc},"entity":list(es)}
def update(stop="S",trip="trip1",route="cityRoute",ts=T,arrival=T+120,relationship="SCHEDULED",stoprel="SCHEDULED"):
    return {"id":"u","tripUpdate":{"timestamp":str(ts),"trip":{"tripId":trip,"routeId":route,"scheduleRelationship":relationship},
            "stopTimeUpdate":[{"stopId":stop,"arrival":{"time":str(arrival)},"scheduleRelationship":stoprel}]}}
class PositionTests(unittest.TestCase):
    def test_bbox_filters(self):
        s=parse_positions(feed(pos(),pos("2",lat=20)),T); self.assertEqual(len(s.buses),1)
        self.assertEqual(s.statewide_entities,2)
    def test_stale_fix(self):
        s=parse_positions(feed(pos(ts=T-91)),T);self.assertEqual(s.stale_in_bbox,1);self.assertEqual(len(s.buses),0)
    def test_duplicate(self):
        self.assertEqual(len(parse_positions(feed(pos(),pos()),T).buses),1)
    def test_stale_header(self):
        self.assertEqual(bus_health(parse_positions(feed(pos(),ts=T-91),T))["status"],"unknown_stale")
    def test_differential_rejected(self):
        with self.assertRaises(ValueError):parse_positions(feed(pos(),inc="DIFFERENTIAL"),T)
    def test_missing_timestamp(self):
        with self.assertRaises(ValueError):parse_positions({"header":{}},T)
    def test_routes_require_matched_trip(self):
        s=parse_positions(feed(pos(),pos("2",trip="")),T);self.assertEqual(live_routes(s),[{"route_id":"cityRoute","fresh_matched_buses":1}])
    def test_no_raw_positions_in_health(self):
        j=json.dumps(bus_health(parse_positions(feed(pos()),T)))
        self.assertNotIn('"latitude"',j);self.assertNotIn('"vehicle_id"',j);self.assertNotIn('"trip1"',j)
    def test_bad_position(self):
        s=parse_positions(feed(pos(lat="not a number")),T);self.assertEqual(s.malformed,1)

class RouteTests(unittest.TestCase):
    def setUp(self):self.s=parse_positions(feed(pos()),T)
    def test_route_observed(self):
        self.assertEqual(route_report(self.s,{},"cityRoute",None,T)["status"],"route_observed")
    def test_no_route_unknown(self):
        self.assertEqual(route_report(self.s,{},"other",None,T)["status"],"unknown")
    def test_case_sensitive_id(self):
        self.assertEqual(route_report(self.s,{},"CITYROUTE",None,T)["status"],"unknown")
    def test_fresh_matching_estimate(self):
        r=route_report(self.s,feed(update()),"cityRoute","S",T)
        self.assertEqual(r["future_arrivals"],[T+120]);self.assertEqual(r["arrival_status"],"estimated")
    def test_wrong_stop(self):
        self.assertEqual(route_report(self.s,feed(update(stop="other")),"cityRoute","S",T)["arrival_status"],"unknown")
    def test_wrong_version(self):
        self.assertEqual(route_report(self.s,feed(update(),version="v2"),"cityRoute","S",T)["arrival_status"],"unknown")
    def test_stale_trip(self):
        self.assertEqual(route_report(self.s,feed(update(ts=T-91)),"cityRoute","S",T)["arrival_status"],"unknown")
    def test_cancelled_trip(self):
        self.assertEqual(route_report(self.s,feed(update(relationship="CANCELED")),"cityRoute","S",T)["future_arrivals"],[])
    def test_skipped_stop(self):
        self.assertEqual(route_report(self.s,feed(update(stoprel="SKIPPED")),"cityRoute","S",T)["future_arrivals"],[])
    def test_past_estimate(self):
        self.assertEqual(route_report(self.s,feed(update(arrival=T-1)),"cityRoute","S",T)["future_arrivals"],[])
    def test_mismatched_trip(self):
        self.assertEqual(route_report(self.s,feed(update(trip="fake")),"cityRoute","S",T)["future_arrivals"],[])
    def test_stale_snapshot_after_fetch(self):
        self.assertEqual(route_report(self.s,feed(update()),"cityRoute","S",T+91)["status"],"unknown")
class MetroTests(unittest.TestCase):
    def test_fresh_generated_file_with_old_source(self):
        status={"network":"hyderabad","ok":True,"feed_time":T,"sources":[{"ok":True,"fetched_at":T-1000}]}
        self.assertEqual(metro_health(status,feed(),T)["status"],"unknown_upstream_freshness")
    def test_fresh_upstream(self):
        status={"network":"hyderabad","ok":True,"feed_time":T,"sources":[{"ok":True,"fetched_at":T-20}]}
        self.assertEqual(metro_health(status,feed(),T)["status"],"fresh")
class CatalogTests(unittest.TestCase):
    def test_parse(self):
        b=io.BytesIO()
        with zipfile.ZipFile(b,"w") as z:
            z.writestr("feed_info.txt","feed_version,feed_start_date,feed_end_date\nv1,20261201,20270101\n")
            z.writestr("routes.txt","route_id,route_short_name,route_long_name\nx,1,Sample\n")
            z.writestr("stops.txt","stop_id,stop_name\nS,Sample Stop\n")
        cat=parse_catalog(b.getvalue(),"synthetic")
        self.assertEqual(cat["routes"]["x"]["number"],"1")
        self.assertEqual(cat["feed_version"],"v1")
class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.c=connect(":memory:");save(self.c,"demo","cityRoute","S")
        self.r=route_report(parse_positions(feed(pos()),T),feed(update()),"cityRoute","S",T)
    def tearDown(self):self.c.close()
    def test_preferences(self):self.assertEqual(load(self.c,"demo")["route_id"],"cityRoute")
    def test_dedup(self):
        self.assertTrue(record(self.c,"demo",self.r)["changed"])
        self.assertFalse(record(self.c,"demo",self.r)["changed"])
        self.assertEqual(len(history(self.c,"demo")),1)
    def test_no_raw_or_eta_persistence(self):
        record(self.c,"demo",self.r); summary=history(self.c,"demo")[0]["summary"]
        self.assertNotIn("future_arrivals",summary);self.assertNotIn("trip_id",summary)
    def test_unknown_preserved(self):
        record(self.c,"demo",self.r)
        record(self.c,"demo",{"status":"unknown"})
        self.assertEqual(len(history(self.c,"demo")),1)
    def test_pref_change(self):
        record(self.c,"demo",self.r); save(self.c,"demo","new")
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM obs").fetchone()[0],0)
