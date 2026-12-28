"""Exact dated legs and conservative mapped transfer timing."""
import copy,math,sqlite3,unittest
from datetime import datetime,timedelta
from transitsense import gtfs,walking,routing
from transitsense.bus_walk_transfer_policy import get_stop,validate_leg,transfer_rule,required_transfer_seconds,transfer_timing
from transitsense.walk_to_stops_policy import validate_path
from test_v22_walk_policy import fixture

def at(h,m=0):return datetime(2026,12,25,h,m,tzinfo=routing.IST)

class TransferPolicyTests(unittest.TestCase):
    def setUp(self):
        self.c=sqlite3.connect(':memory:');self.addCleanup(self.c.close);self.c.executescript(gtfs.SCHEMA)
        self.c.execute("INSERT INTO metadata VALUES('mode','bus')")
        self.c.executemany('INSERT INTO stops VALUES (?,?,?,?,?,?)', [('A','A',17.4,78.5,'P',0),('B','B',17.4,78.5012,'Q',0),('P','Parent P',17.4,78.5,None,1),('Q','Parent Q',17.4,78.5012,None,1),('X','Mid',17.4,78.5005,None,0)])
        self.c.execute("INSERT INTO routes VALUES ('R','280','Route')");self.c.execute("INSERT INTO trips VALUES ('T','R','S','Toward B',0)")
        self.c.execute("INSERT INTO calendar VALUES('S',1,1,1,1,1,1,1,'20261201','20261231')")
        self.c.executemany('INSERT INTO stop_times VALUES(?,?,?,?,?,?,?,?)',[('T',1,'A',50400,50400,1,0,0),('T',2,'X',51000,51000,1,0,0),('T',3,'B',52200,52200,1,0,0)])
        self.leg={'mode':'bus','trip_id':'T','route_id':'R','direction_id':0,'service_date':'2026-12-25','from_stop_id':'A','to_stop_id':'B','from_sequence':1,'to_sequence':3,'departure':at(14).isoformat(),'arrival':at(14,30).isoformat(),'timing_basis':'schedule'}
        self.a=get_stop(self.c,'A');self.b=get_stop(self.c,'B')
        raw,p,s=fixture();self.walk=validate_path(raw,p,s,walking.SOURCE_SHA256);self.assertIsNotNone(self.walk)
    def test_exact_dated_leg(self):
        self.assertIsNone(get_stop(self.c,'P'));self.assertIsNone(get_stop(self.c,'missing'))
        self.assertEqual(validate_leg(self.c,self.leg,'A','B',at(13,55)),(at(14),at(14,30)))
        self.assertIsNone(validate_leg(self.c,self.leg,'A','B',at(14,1)))
        for key,val in [('direction_id',1),('service_date','2026-12-26'),('route_id','wrong'),('from_sequence',2),('arrival',at(14,29).isoformat()),('departure_window',[at(14).isoformat()]*2),('timing_basis','frequency_exact')]:
            l=copy.deepcopy(self.leg);l[key]=val;self.assertIsNone(validate_leg(self.c,l,'A','B',at(13)))
    def test_exact_calendar_pickup_dropoff_frequency(self):
        self.c.execute("INSERT INTO calendar_dates VALUES('S','20261225',2)");self.assertIsNone(validate_leg(self.c,self.leg,'A','B',at(13)));self.c.execute('DELETE FROM calendar_dates')
        self.c.execute("UPDATE stop_times SET pickup_type=2 WHERE sequence=1");self.assertIsNone(validate_leg(self.c,self.leg,'A','B',at(13)));self.c.execute("UPDATE stop_times SET pickup_type=0 WHERE sequence=1")
        self.c.execute("UPDATE stop_times SET drop_off_type=3 WHERE sequence=3");self.assertIsNone(validate_leg(self.c,self.leg,'A','B',at(13)));self.c.execute("UPDATE stop_times SET drop_off_type=0 WHERE sequence=3")
        self.c.execute("INSERT INTO frequencies VALUES('T',50400,54000,600,1)");self.assertIsNone(validate_leg(self.c,self.leg,'A','B',at(13)))
    def test_previous_service_day_offset_and_bad_intermediate(self):
        self.c.execute('UPDATE stop_times SET arrival=arrival+86400,departure=departure+86400')
        l=copy.deepcopy(self.leg);l.update(departure=(at(14)+timedelta(days=1)).isoformat(),arrival=(at(14,30)+timedelta(days=1)).isoformat())
        self.assertEqual(validate_leg(self.c,l,'A','B',at(13)+timedelta(days=1)),(at(14)+timedelta(days=1),at(14,30)+timedelta(days=1)))
        self.c.execute('UPDATE stop_times SET arrival=1,departure=1 WHERE sequence=2')
        self.assertIsNone(validate_leg(self.c,l,'A','B',at(13)+timedelta(days=1)))
    def test_parent_and_exact_deny_dominates(self):
        rule=transfer_rule(self.c,self.a,self.b);self.assertEqual(rule,{'explicit_min_seconds':0,'basis':'walk_assumed_buffer'})
        self.c.executemany('INSERT INTO transfers VALUES(?,?,?,?)',[('P','Q',2,900),('A','B',0,100)])
        self.assertEqual(transfer_rule(self.c,self.a,self.b)['explicit_min_seconds'],900)
        self.c.execute("INSERT INTO transfers VALUES('P','B',3,NULL)");self.assertIsNone(transfer_rule(self.c,self.a,self.b));self.c.execute("DELETE FROM transfers WHERE transfer_type=3")
        self.c.execute("INSERT INTO transfers VALUES('A','Q',2,NULL)");self.assertIsNone(transfer_rule(self.c,self.a,self.b));self.assertIsNone(transfer_rule(self.c,self.a,self.a))
    def test_transfer_conservative_timing(self):
        rule=transfer_rule(self.c,self.a,self.b);required=required_transfer_seconds(self.walk,rule)
        self.assertIsInstance(required,int);gap=self.walk['origin_snap_m']+self.walk['destination_snap_m']
        self.assertEqual(required,self.walk['mapped_walk_seconds']+math.ceil((gap+1)/1.2)+300)
        self.assertIsNone(transfer_timing(self.walk,rule,at(14),at(14)+timedelta(seconds=required-1)))
        out=transfer_timing(self.walk,rule,at(14),at(14)+timedelta(seconds=required))
        self.assertEqual(out['actual_wait_seconds'],300);self.assertEqual(out['actual_connection_seconds'],required)
        self.c.execute("INSERT INTO transfers VALUES('A','B',2,900)");rule=transfer_rule(self.c,self.a,self.b);self.assertEqual(required_transfer_seconds(self.walk,rule),900)
        invalid=copy.deepcopy(self.walk);invalid['mapped_distance_m']=601;self.assertIsNone(required_transfer_seconds(invalid,rule));invalid=copy.deepcopy(self.walk);invalid['origin_snap_m']=31;self.assertIsNone(required_transfer_seconds(invalid,rule))

if __name__=='__main__':unittest.main()
