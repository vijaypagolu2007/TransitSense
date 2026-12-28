"""Independent GTFS ZIP fixtures: index integrity and stop resolution."""
from contextlib import closing
import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from transitsense.gtfs import build_index, open_index,search_stops


BASE = {
    'agency.txt':'agency_name,agency_timezone\nFixture,Asia/Kolkata\n',
    'stops.txt':'stop_id,stop_name,stop_lat,stop_lon,parent_station,location_type\n'
                'P,Central station,17.4,78.5,,1\n'
                'A,Central,17.4,78.5,P,0\n'
                'B,Central,17.41,78.51,P,0\n'
                'C,Destination,17.42,78.52,,0\n',
    'routes.txt':'route_id,route_short_name,route_long_name\nR,10,Fixture route\n',
    'trips.txt':'trip_id,route_id,service_id,trip_headsign,direction_id\nT,R,S,Destination,0\nU,R,S,Central,1\n',
    'stop_times.txt':'trip_id,stop_id,stop_sequence,arrival_time,departure_time,timepoint,pickup_type,drop_off_type\n'
                     'T,A,1,08:00:00,08:01:00,1,0,0\nT,C,2,08:20:00,08:20:00,1,0,0\n'
                     'U,C,1,24:20:00,24:20:00,1,0,0\nU,B,2,24:40:00,24:40:00,1,0,0\n',
    'calendar.txt':'service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n'
                   'S,1,1,1,1,1,1,1,20261225,20261231\n',
    'feed_info.txt':'feed_version\nfixture-v1\n',
}


class GTFSIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.zip=self.root/'feed.zip'
        self.db=self.root/'index.sqlite3'

    def tearDown(self):
        self.temp.cleanup()

    def write(self, files=None):
        with ZipFile(self.zip,'w') as z:
            for name,val in (BASE if files is None else files).items():
                z.writestr(name,val)
        return self.zip

    def build(self, files=None, mode='metro'):
        return build_index(mode,self.db,self.write(files))

    def test_index_provenance_and_integrity(self):
        out=self.build()
        self.assertEqual(out['feed_version'],'fixture-v1')
        self.assertEqual(out['sha256'],hashlib.sha256(self.zip.read_bytes()).hexdigest())
        self.assertEqual((out['routes'],out['stops'],out['trips'],out['stop_times']),(1,4,2,4))
        with closing(open_index(self.db)) as conn:
            self.assertEqual(conn.execute('PRAGMA quick_check').fetchone()[0],'ok')
            self.assertEqual(dict(conn.execute('SELECT key,value FROM metadata'))['sha256'],out['sha256'])
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute('DELETE FROM stops')

    def test_overnight_times_preserved(self):
        self.build()
        with closing(open_index(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT departure FROM stop_times WHERE trip_id='U' AND sequence=1").fetchone()[0],87600)

    def test_same_name_stops_kept_distinct_and_exact_id_first(self):
        self.build()
        with closing(open_index(self.db)) as conn:
            result=search_stops(conn,'  CeNTRal  ')
            self.assertEqual({r['stop_id'] for r in result[:2]},{'A','B'})
            self.assertEqual(result[0]['parent_station'],'P')
            self.assertEqual(search_stops(conn,'B')[0]['stop_id'],'B')
            self.assertEqual(search_stops(conn,'Central station')[0]['stop_id'],'P')
            self.assertEqual(search_stops(conn,'Unknown'),[])
            self.assertEqual(search_stops(conn,''),[])
            self.assertEqual(len(search_stops(conn,'Central',1)),1)

    def test_index_connections_close_before_fixture_cleanup(self):
        self.build()
        with closing(open_index(self.db)) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM stops').fetchone()[0],4)
        # sqlite3.Connection's own context manager only handles transactions;
        # explicitly closing avoids Windows locking the temporary database.
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute('SELECT 1')
        self.db.unlink()
        self.assertFalse(self.db.exists())

    def test_index_connection_closes_when_test_body_raises(self):
        self.build()
        with self.assertRaisesRegex(RuntimeError, 'fixture body failure'):
            with closing(open_index(self.db)) as conn:
                self.assertEqual(conn.execute('SELECT COUNT(*) FROM stops').fetchone()[0],4)
                raise RuntimeError('fixture body failure')
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute('SELECT 1')
        self.db.unlink()
        self.assertFalse(self.db.exists())

    def test_missing_index_never_created(self):
        with self.assertRaises(sqlite3.OperationalError):
            open_index(self.db)
        self.assertFalse(self.db.exists())

    def test_missing_required_file_rejected(self):
        files=dict(BASE); del files['trips.txt']
        with self.assertRaises(ValueError):self.build(files)
        self.assertFalse(self.db.exists())

    def test_wrong_timezone_rejected(self):
        files=dict(BASE); files['agency.txt']=files['agency.txt'].replace('Asia/Kolkata','UTC')
        with self.assertRaises(ValueError):self.build(files)

    def test_duplicate_stop_rejected(self):
        files=dict(BASE);files['stops.txt']+='A,Other,17.5,78.5,,0\n'
        with self.assertRaises(ValueError):self.build(files)

    def test_unknown_stop_reference_rejected(self):
        files=dict(BASE);files['stop_times.txt']=files['stop_times.txt'].replace('T,C,2','T,INVALID,2')
        with self.assertRaises(ValueError):self.build(files)

    def test_duplicate_sequence_rejected(self):
        files=dict(BASE);files['stop_times.txt']=files['stop_times.txt'].replace('T,C,2','T,C,1')
        with self.assertRaises(ValueError):self.build(files)

    def test_failed_refresh_preserves_previous_database(self):
        self.build()
        old=self.db.read_bytes()
        # Trigger an error late, after temporary DB creation.
        files=dict(BASE);files['stop_times.txt']=files['stop_times.txt'].replace('24:20:00','24:99:00')
        with self.assertRaises(ValueError):self.build(files)
        self.assertEqual(self.db.read_bytes(),old)
        self.assertEqual(list(self.root.glob('index.sqlite3.*.tmp')),[])

    def test_bus_excludes_entire_crossing_trip(self):
        files=dict(BASE)
        files['stops.txt']+='OUT,Outside,18.5,78.5,,0\n'
        files['trips.txt']+='Cross,R,S,Outside,0\nOnlyOutside,R,S,Outside,0\n'
        files['stop_times.txt']+='Cross,A,1,08:00:00,08:00:00,1,0,0\nCross,OUT,2,09:00:00,09:00:00,1,0,0\nOnlyOutside,OUT,1,10:00:00,10:00:00,1,0,0\n'
        out=self.build(files,'bus')
        self.assertEqual((out['trips'],out['crossing_trips'],out['outside_trips']),(2,1,1))
        with closing(open_index(self.db)) as conn:
            self.assertEqual({r[0] for r in conn.execute('SELECT trip_id FROM trips')},{'T','U'})
            self.assertNotIn('OUT',{r[0] for r in conn.execute('SELECT stop_id FROM stops')})

    def test_metro_outside_area_rejected(self):
        files=dict(BASE);files['stops.txt']+='OUT,Outside,18.5,78.5,,0\n'
        with self.assertRaises(ValueError):self.build(files)

    def test_calendar_dates_only_supported(self):
        files=dict(BASE);del files['calendar.txt']
        files['calendar_dates.txt']='service_id,date,exception_type\nS,20261225,1\n'
        out=self.build(files)
        self.assertEqual((out['calendar'],out['calendar_dates']),(0,1))

    def test_missing_non_timepoint_retained_unknown(self):
        files=dict(BASE);files['stop_times.txt']=files['stop_times.txt'].replace('T,A,1,08:00:00,08:01:00,1','T,A,1,,,0')
        out=self.build(files)
        self.assertEqual(out['missing_time_rows'],1)
        with closing(open_index(self.db)) as conn:
            self.assertIsNone(conn.execute("SELECT departure FROM stop_times WHERE trip_id='T' AND sequence=1").fetchone()[0])

    def test_invalid_frequency_interval_rejected(self):
        files=dict(BASE);files['frequencies.txt']='trip_id,start_time,end_time,headway_secs,exact_times\nT,08:00:00,09:00:00,0,0\n'
        with self.assertRaises(ValueError):self.build(files)

    def test_transfer_minimum_required(self):
        files=dict(BASE);files['transfers.txt']='from_stop_id,to_stop_id,transfer_type,min_transfer_time\nA,B,2,\n'
        with self.assertRaises(ValueError):self.build(files)


if __name__=='__main__':unittest.main()
