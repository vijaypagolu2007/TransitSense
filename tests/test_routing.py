"""Independent, tiny GTFS fixture tests for scheduled itinerary validity."""
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from transitsense.routing import plan_journeys

IST = timezone(timedelta(hours=5, minutes=30))


def when(hour=8, minute=0, day=25):
    return datetime(2026, 12, day, hour, minute, tzinfo=IST)


def sec(hour, minute=0):
    return hour * 3600 + minute * 60


SCHEMA = '''
CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE stops(stop_id TEXT PRIMARY KEY,name TEXT,lat REAL,lon REAL,parent_station TEXT,location_type INTEGER);
CREATE TABLE routes(route_id TEXT PRIMARY KEY,short_name TEXT,long_name TEXT);
CREATE TABLE trips(trip_id TEXT PRIMARY KEY,route_id TEXT,service_id TEXT,headsign TEXT,direction_id INTEGER);
CREATE TABLE stop_times(trip_id TEXT,sequence INTEGER,stop_id TEXT,arrival INTEGER,departure INTEGER,timepoint INTEGER,pickup_type INTEGER,drop_off_type INTEGER,PRIMARY KEY(trip_id,sequence));
CREATE TABLE calendar(service_id TEXT PRIMARY KEY,monday INTEGER,tuesday INTEGER,wednesday INTEGER,thursday INTEGER,friday INTEGER,saturday INTEGER,sunday INTEGER,start_date TEXT,end_date TEXT);
CREATE TABLE calendar_dates(service_id TEXT,date TEXT,exception_type INTEGER,PRIMARY KEY(service_id,date));
CREATE TABLE frequencies(trip_id TEXT,start_time INTEGER,end_time INTEGER,headway_secs INTEGER,exact_times INTEGER);
CREATE TABLE transfers(from_stop_id TEXT,to_stop_id TEXT,transfer_type INTEGER,min_transfer_time INTEGER);
CREATE INDEX st_stop ON stop_times(stop_id,trip_id,sequence);
'''


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.executemany('INSERT INTO metadata VALUES (?,?)', [
            ('mode','bus'),('feed_version','fixture-v1'),('sha256','fixture-sha256'),
            ('source_sha256','fixture-sha256'),('feed_start_date','20261225'),
            ('feed_end_date','20261231'),('source','synthetic fixture'),
        ])
        for i, stop in enumerate(('A','B','C','D','X','Y','P','Q')):
            self.conn.execute('INSERT INTO stops VALUES (?,?,?,?,?,?)',
                (stop, 'Same name' if stop in ('X','Y') else stop,
                 17.4 + i/1000, 78.5, None, 0))
        self.service('S')

    def tearDown(self):
        self.conn.close()

    def service(self, service_id, start='20261225', end='20261225', days=(1,1,1,1,1,1,1)):
        self.conn.execute('INSERT INTO calendar VALUES (?,?,?,?,?,?,?,?,?,?)',
                          (service_id,*days,start,end))

    def trip(self, trip_id, stop_times, route_id=None, service_id='S', direction=0):
        route_id = route_id or trip_id
        self.conn.execute('INSERT OR IGNORE INTO routes VALUES (?,?,?)', (route_id,route_id,route_id))
        self.conn.execute('INSERT INTO trips VALUES (?,?,?,?,?)', (trip_id,route_id,service_id,'Destination',direction))
        for n, point in enumerate(stop_times, 1):
            stop_id, t = point[:2]
            # Extended point: (stop_id, arrival, departure, timepoint, pickup, dropoff)
            a,d,tp,pick,drop = (t,t,1,0,0) if len(point)==2 else point[1:]
            self.conn.execute('INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)',
                (trip_id,n,stop_id,a,d,tp,pick,drop))

    def plan(self, origin='A', destination='C', at=None, transfers=1, limit=5):
        return plan_journeys(self.conn, origin, destination, at or when(), max_transfers=transfers,limit=limit)

    def assert_no_route(self, result):
        self.assertEqual(result['status'],'no_route',result)
        self.assertEqual(result['journeys'],[])

    def first(self, result):
        self.assertEqual(result['status'],'ok',result)
        self.assertTrue(result['journeys'])
        return result['journeys'][0]

    def assert_leg(self, leg, trip, origin, dest, depart_at, arrive_at, from_seq=1,to_seq=2):
        self.assertEqual((leg['trip_id'],leg['from_stop_id'],leg['to_stop_id']), (trip,origin,dest))
        self.assertEqual((leg['from_sequence'],leg['to_sequence']), (from_seq,to_seq))
        self.assertEqual(datetime.fromisoformat(leg['departure']),depart_at)
        self.assertEqual(datetime.fromisoformat(leg['arrival']),arrive_at)

    def test_direct_schedule_and_evidence(self):
        self.trip('T',[('A',sec(8,5)),('B',sec(8,10)),('C',sec(8,25))])
        r=self.plan(); j=self.first(r)
        self.assertEqual(j['transfers'],0)
        self.assertEqual(len(j['legs']),1)
        self.assert_leg(j['legs'][0],'T','A','C',when(8,5),when(8,25),1,3)
        self.assertEqual(j['legs'][0]['timing_basis'],'schedule')
        self.assertIsInstance(r['evidence'],dict)
        self.assertIsInstance(j['evidence'],dict)

    def test_reverse_direction_is_not_a_route(self):
        self.trip('T',[('C',sec(8,5)),('B',sec(8,10)),('A',sec(8,25))])
        self.assert_no_route(self.plan(transfers=0))

    def test_separate_direction_trips_not_spliced(self):
        self.trip('Outbound',[('A',sec(8,5)),('B',sec(8,10))],route_id='R')
        self.trip('Inbound',[('C',sec(8,20)),('B',sec(8,30))],route_id='R',direction=1)
        self.assert_no_route(self.plan())

    def test_loop_uses_correct_later_occurrence(self):
        self.trip('Loop',[('A',sec(8)),('B',sec(8,10)),('A',sec(8,20)),('C',sec(8,30))])
        j=self.first(self.plan(at=when(8,15)))
        self.assert_leg(j['legs'][0],'Loop','A','C',when(8,20),when(8,30),3,4)

    def test_departure_before_requested_time_not_selected(self):
        self.trip('Earlier',[('A',sec(7,59)),('C',sec(8,20))])
        self.assert_no_route(self.plan())

    def test_departure_equal_requested_time_allowed(self):
        self.trip('T',[('A',sec(8)),('C',sec(8,20))])
        self.assert_leg(self.first(self.plan())['legs'][0],'T','A','C',when(),when(8,20))

    def test_unknown_stop_invalid(self):
        self.assertEqual(self.plan(origin='INVALID')['status'],'invalid_request')

    def test_naive_datetime_invalid(self):
        r=plan_journeys(self.conn,'A','C',when().replace(tzinfo=None))
        self.assertEqual(r['status'],'invalid_request')

    def test_invalid_transfer_bound(self):
        self.assertEqual(self.plan(transfers=2)['status'],'invalid_request')

    def test_calendar_inactive_weekday(self):
        self.service('INACTIVE',days=(1,1,1,1,0,1,1))
        self.trip('T',[('A',sec(8,5)),('C',sec(8,20))],service_id='INACTIVE')
        self.assert_no_route(self.plan())  # 25 Dec 2026 is Friday

    def test_calendar_outside_date(self):
        self.service('OTHER',start='20261224',end='20261224')
        self.trip('T',[('A',sec(8,5)),('C',sec(8,20))],service_id='OTHER')
        self.assert_no_route(self.plan())

    def test_calendar_exception_removes_service(self):
        self.trip('T',[('A',sec(8,5)),('C',sec(8,20))])
        self.conn.execute("INSERT INTO calendar_dates VALUES ('S','20261225',2)")
        self.assert_no_route(self.plan())

    def test_calendar_exception_adds_service(self):
        self.trip('T',[('A',sec(8,5)),('C',sec(8,20))],service_id='SPECIAL')
        self.conn.execute("INSERT INTO calendar_dates VALUES ('SPECIAL','20261225',1)")
        self.first(self.plan())

    def test_previous_service_day_overnight(self):
        self.trip('Night',[('A',sec(24,20)),('C',sec(25,5))])
        self.assert_leg(self.first(self.plan(at=when(0,15,26)))['legs'][0],
                        'Night','A','C',when(0,20,26),when(1,5,26))

    def test_pickup_forbidden(self):
        self.trip('T',[('A',sec(8,5),sec(8,5),1,1,0),('C',sec(8,20))])
        self.assert_no_route(self.plan())

    def test_dropoff_forbidden(self):
        self.trip('T',[('A',sec(8,5)),('C',sec(8,20),sec(8,20),1,0,1)])
        self.assert_no_route(self.plan())

    def test_missing_origin_departure_not_fabricated(self):
        self.trip('T',[('A',None,None,0,0,0),('C',sec(8,20))])
        self.assert_no_route(self.plan())

    def test_missing_destination_arrival_not_fabricated(self):
        self.trip('T',[('A',sec(8,5)),('C',None,None,0,0,0)])
        self.assert_no_route(self.plan())

    def test_interpolated_timepoint_not_exact(self):
        self.trip('T',[('A',sec(8,5),sec(8,5),0,0,0),('C',sec(8,20))])
        j=self.first(self.plan())
        self.assertEqual(j['legs'][0]['timing_basis'],'schedule_approximate')

    def test_negative_duration_not_routable(self):
        self.trip('T',[('A',sec(8,20)),('C',sec(8,5))])
        self.assert_no_route(self.plan())

    def test_transfer_blocks_when_disallowed_by_query(self):
        self.trip('First',[('A',sec(8,5)),('B',sec(8,15))])
        self.trip('Second',[('B',sec(8,30)),('C',sec(8,40))])
        self.assert_no_route(self.plan(transfers=0))

    def test_transfer_exact_shared_stop(self):
        self.trip('First',[('A',sec(8,5)),('B',sec(8,15))])
        self.trip('Second',[('B',sec(8,30)),('C',sec(8,40))])
        j=self.first(self.plan())
        self.assertEqual(j['transfers'],1)
        self.assertEqual(len(j['legs']),2)
        self.assert_leg(j['legs'][0],'First','A','B',when(8,5),when(8,15))
        self.assert_leg(j['legs'][1],'Second','B','C',when(8,30),when(8,40))

    def test_explicit_transfer_minimum_overrides_default(self):
        self.trip('First',[('A',sec(8,5)),('B',sec(8,15))])
        self.trip('Miss',[('B',sec(8,23)),('C',sec(8,30))])
        self.trip('Allowed',[('B',sec(8,25)),('C',sec(8,40))])
        self.conn.execute("INSERT INTO transfers VALUES ('B','B',2,600)")
        results=self.plan()['journeys']
        self.assertTrue(results)
        self.assertTrue(all(j['legs'][1]['trip_id']=='Allowed' for j in results))

    def test_forbidden_transfer(self):
        self.trip('First',[('A',sec(8,5)),('B',sec(8,15))])
        self.trip('Second',[('B',sec(8,45)),('C',sec(8,55))])
        self.conn.execute("INSERT INTO transfers VALUES ('B','B',3,NULL)")
        self.assert_no_route(self.plan())

    def test_same_name_stops_not_automatically_connected(self):
        self.trip('First',[('A',sec(8,5)),('X',sec(8,15))])
        self.trip('Second',[('Y',sec(8,45)),('C',sec(8,55))])
        self.assert_no_route(self.plan())

    def test_explicit_cross_stop_transfer(self):
        self.trip('First',[('A',sec(8,5)),('P',sec(8,15))])
        self.trip('Second',[('Q',sec(8,35)),('C',sec(8,50))])
        self.conn.execute("INSERT INTO transfers VALUES ('P','Q',2,900)")
        j=self.first(self.plan())
        self.assertEqual(j['transfers'],1)
        self.assertEqual((j['legs'][0]['to_stop_id'],j['legs'][1]['from_stop_id']),('P','Q'))

    def test_frequency_exact(self):
        self.trip('F',[('A',sec(8)),('C',sec(8,20))])
        self.conn.execute("INSERT INTO frequencies VALUES ('F',28800,32400,600,1)")
        j=self.first(self.plan(at=when(8,13),transfers=0))
        self.assert_leg(j['legs'][0],'F','A','C',when(8,20),when(8,40))
        self.assertEqual(j['legs'][0]['timing_basis'],'frequency_exact')

    def test_frequency_end_exclusive(self):
        self.trip('F',[('A',sec(8)),('C',sec(8,20))])
        self.conn.execute("INSERT INTO frequencies VALUES ('F',28800,32400,600,1)")
        self.assert_no_route(self.plan(at=when(9),transfers=0))

    def test_frequency_estimated_has_no_exact_eta(self):
        self.trip('F',[('A',sec(8)),('C',sec(8,20))])
        self.conn.execute("INSERT INTO frequencies VALUES ('F',28800,32400,600,0)")
        leg=self.first(self.plan(at=when(8,13),transfers=0))['legs'][0]
        self.assertEqual(leg['timing_basis'],'frequency_estimated')
        self.assertIsNone(leg['departure']); self.assertIsNone(leg['arrival'])
        self.assertEqual(len(leg['departure_window']),2)
        self.assertEqual(len(leg['arrival_window']),2)
        for lo,hi in (leg['departure_window'],leg['arrival_window']):
            self.assertLessEqual(datetime.fromisoformat(lo),datetime.fromisoformat(hi))

    def test_station_expands_only_explicit_platforms(self):
        self.conn.execute("UPDATE stops SET location_type=1 WHERE stop_id='P'")
        self.conn.execute("UPDATE stops SET parent_station='P' WHERE stop_id='A'")
        self.trip('T',[('A',sec(8,5)),('C',sec(8,20))])
        j=self.first(self.plan(origin='P'))
        self.assertEqual(j['legs'][0]['from_stop_id'],'A')
        self.assert_no_route(self.plan(origin='Q'))

    def test_timezone_conversion_preserves_requested_instant(self):
        self.trip('T',[('A',sec(8,5)),('C',sec(8,20))])
        j=self.first(self.plan(at=when().astimezone(timezone.utc)))
        self.assert_leg(j['legs'][0],'T','A','C',when(8,5),when(8,20))

    def test_backward_intermediate_time_rejects_entire_trip(self):
        self.trip('T',[('A',sec(8,5)),('B',sec(8,20)),
                       ('D',sec(8,10)),('C',sec(8,25))])
        self.assert_no_route(self.plan())

    def test_frequency_window_must_allow_full_headway(self):
        self.trip('F',[('A',sec(8)),('C',sec(8,20))])
        self.conn.execute("INSERT INTO frequencies VALUES ('F',28800,32400,600,0)")
        self.assert_no_route(self.plan(at=when(8,55),transfers=0))

    def test_two_transfers_not_invented(self):
        self.trip('First',[('A',sec(8,5)),('B',sec(8,15))])
        self.trip('Second',[('B',sec(8,25)),('D',sec(8,35))])
        self.trip('Third',[('D',sec(8,45)),('C',sec(8,55))])
        self.assert_no_route(self.plan())

    def test_limit_and_deterministic_order(self):
        self.trip('Later',[('A',sec(8,10)),('C',sec(8,30))])
        self.trip('Early',[('A',sec(8,5)),('C',sec(8,25))])
        first=self.plan(limit=1,transfers=0)
        self.assertEqual(len(first['journeys']),1)
        self.assertEqual(first['journeys'][0]['legs'][0]['trip_id'],'Early')
        self.assertEqual(first['journeys'],self.plan(limit=1,transfers=0)['journeys'])


if __name__=='__main__':
    unittest.main()
