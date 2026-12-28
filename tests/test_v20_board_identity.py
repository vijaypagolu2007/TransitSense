"""Private stop-board identity must align with unchanged public rows."""
import json
import unittest
import test_stop_board as fixture
from test_routing import when, sec
from transitsense.stop_board import departures, departures_with_candidates


class BoardIdentityTests(unittest.TestCase):
    service = fixture.StopBoardTests.service
    trip = fixture.StopBoardTests.trip
    setUp = fixture.StopBoardTests.setUp

    def board(self, at=None, **kwargs):
        at = at or when()
        legacy = departures(self.conn, 'A', at, **kwargs)
        result, rows = departures_with_candidates(self.conn, 'A', at, **kwargs)
        self.assertEqual(json.dumps(result), json.dumps(legacy))
        self.assertEqual(len(rows), len(result.get('departures', [])))
        self.assertNotIn('trip_id', json.dumps(result))
        self.assertNotIn('private-route-id', json.dumps(result))
        return result, rows

    def test_repeated_exact_stop_and_timing(self):
        self.trip('private-loop', [('A',sec(8)),('B',sec(8,5)),('A',sec(8,10),sec(8,10),0,0,0),('C',sec(8,40))])
        result,rows=self.board()
        self.assertEqual([r['from_sequence'] for r in rows],[1,3]);self.assertEqual([r['to_sequence'] for r in rows],[4,4])
        self.assertEqual([r['departure'] for r in rows],[r['departure'] for r in result['departures']])
        self.assertEqual([r['timing_basis'] for r in rows],['schedule','schedule_approximate'])
        self.assertTrue(all(r['route_id']=='private-route-id' and r['trip_id']=='private-loop' and r['service_date']=='2026-12-25' and r['direction_id']==0 and r['from_stop_id']=='A' and r['to_stop_id']=='C' and r['arrival']==when(8,40).isoformat() for r in rows))
        self.assertNotIn('private-loop',json.dumps(result))

    def test_overnight_uses_original_service_date(self):
        self.trip('overnight',[('A',sec(24,15)),('C',sec(25))])
        _,rows=self.board(when(0,0,26))
        self.assertEqual(rows[0]['departure'],when(0,15,26).isoformat())
        self.assertEqual(rows[0]['arrival'],when(1,0,26).isoformat())
        self.assertEqual(rows[0]['service_date'],'2026-12-25')

    def test_all_frequencies_excluded_including_approximate_exact(self):
        self.trip('freq-exact',[('B',sec(7,50)),('A',sec(8)),('C',sec(8,30))])
        self.conn.execute('INSERT INTO frequencies VALUES(?,?,?,?,?)',('freq-exact',sec(7,50),sec(8,20),600,1))
        self.trip('freq-estimated',[('B',sec(7,50)),('A',sec(8)),('C',sec(8,30))])
        self.conn.execute('INSERT INTO frequencies VALUES(?,?,?,?,?)',('freq-estimated',sec(7,50),sec(8,20),600,0))
        self.trip('freq-approx',[('B',sec(7,50)),('A',sec(8),sec(8),0,0,0),('C',sec(8,30))])
        self.conn.execute('INSERT INTO frequencies VALUES(?,?,?,?,?)',('freq-approx',sec(7,50),sec(8,20),600,1))
        self.trip('ordinary',[('A',sec(8,15)),('C',sec(9))])
        result,rows=self.board(when(8,1))
        self.assertGreater(len(rows),3)
        actual=[row for row in rows if row is not None]
        self.assertEqual([row['trip_id'] for row in actual],['ordinary'])
        self.assertIn('schedule_approximate',[r['timing_basis'] for r in result['departures']])

    def test_bounded_alignment_and_non_ok(self):
        result,rows=self.board();self.assertEqual(result['status'],'no_departures');self.assertEqual(rows,[])
        result,rows=departures_with_candidates(self.conn,'unknown',when());self.assertEqual(result['status'],'invalid_request');self.assertEqual(rows,[])
        for i in reversed(range(5)):
            self.trip('trip-'+str(i),[('A',sec(8,i)),('C',sec(9))])
        result,rows=self.board(limit=2)
        self.assertTrue(result['limited']);self.assertEqual([row['trip_id'] for row in rows],['trip-0','trip-1'])

if __name__=='__main__':unittest.main()
