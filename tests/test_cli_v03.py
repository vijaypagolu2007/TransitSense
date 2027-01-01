"""Offline CLI acceptance tests using small synthetic GTFS data."""
import json
import io
from contextlib import redirect_stdout
from unittest.mock import patch
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile
from test_gtfs import BASE
from transitsense.gtfs import build_index


class CommuteCLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.index = self.root / 'indexes'
        self.index.mkdir()
        self.memory = self.root / 'memory.sqlite3'
        self.archive = self.root / 'fixture.zip'
        self.files = dict(BASE)
        self.build()

    def build(self):
        with ZipFile(self.archive, 'w') as z:
            for name, value in self.files.items():
                z.writestr(name, value)
        build_index('metro', self.index / 'metro.sqlite3', self.archive)

    def cli(self, *args, ok=True, env=None):
        p = subprocess.run([sys.executable, '-m', 'transitsense', '--db', str(self.memory),
                            '--index-dir', str(self.index), *args],
                           capture_output=True, text=True, encoding='utf-8', env=env,
                           timeout=20)
        if ok:
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)
        self.assertNotEqual(p.returncode, 0)
        return p

    def save(self, arrive_by='09:00'):
        return self.cli('save-commute', 'morning', '--mode', 'metro', '--from', 'A', '--to', 'C',
                        '--depart-time', '08:00', '--arrive-by', arrive_by, '--max-transfers', '0')

    def test_source_version_without_network_or_memory(self):
        from transitsense import USER_AGENT, __version__
        self.assertEqual(__version__, "1.0.3")
        self.assertEqual(USER_AGENT, "TransitSense-Hyderabad/" + __version__)
        result = subprocess.run([sys.executable, "-B", "-m", "transitsense",
                                 "--db", str(self.memory), "--version"],
                                capture_output=True, text=True, check=True, timeout=20)
        self.assertEqual(result.stdout.strip(), "TransitSense Hyderabad " + __version__)
        self.assertFalse(self.memory.exists())

    def test_memory_and_schedule_across_processes(self):
        self.save()
        remembered = self.cli('commutes')
        self.assertEqual(remembered[0]['name'], 'morning')
        result = self.cli('check-commute', 'morning', '--depart', '2026-12-25T08:00', '--no-live')
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['journeys'][0]['scheduled_deadline_status'], 'schedule_suggests_within_deadline')
        self.assertEqual(result['journeys'][0]['live_evidence']['status'], 'not_evaluated')
        self.assertTrue(self.cli('forget-commute', 'morning')['forgotten'])
        self.assertEqual(self.cli('commutes'), [])
        self.cli('check-commute', 'morning', '--no-live', ok=False)

    def test_invalid_stop_rejected_without_memory_write(self):
        self.cli('save-commute', 'wrong', '--mode', 'metro', '--from', 'INVENTED', '--to', 'C', ok=False)
        self.assertEqual(self.cli('commutes'), [])

    def test_frequency_window_uses_latest_bound(self):
        self.files['frequencies.txt'] = 'trip_id,start_time,end_time,headway_secs,exact_times\nT,08:00:00,09:00:00,600,0\n'
        self.build()
        self.save()
        result = self.cli('check-commute', 'morning', '--depart', '2026-12-25T08:00', '--no-live')
        j = result['journeys'][0]
        self.assertIsNone(j['legs'][-1]['arrival'])
        self.assertEqual(len(j['legs'][-1]['arrival_window']),2)
        self.assertEqual(j['scheduled_deadline_status'], 'schedule_suggests_within_deadline')

    def test_daytime_deadline_not_silently_rolled_to_tomorrow(self):
        self.save()
        result = self.cli('check-commute', 'morning', '--depart', '2026-12-25T13:00', '--no-live')
        self.assertEqual(result['arrive_by'], '2026-12-25T09:00:00+05:30')
        for journey in result['journeys']:
            self.assertNotEqual(journey['scheduled_deadline_status'], 'schedule_suggests_within_deadline')

    def test_old_saved_route_commands_still_work(self):
        self.cli('save', 'legacy', '--route', 'R')
        self.save()
        self.assertEqual(self.cli('list')[0]['name'], 'legacy')
        self.cli('forget-commute', 'morning')
        self.assertEqual(self.cli('list')[0]['name'], 'legacy')

    def test_explicit_observation_opt_in_persists_only_derived_summary(self):
        from transitsense.__main__ import main
        from transitsense.commutes import get_commute_observation
        build_index('bus', self.index / 'bus.sqlite3', self.archive)
        self.cli('save-commute','bus','--mode','bus','--from','A','--to','C','--depart-time','08:00','--max-transfers','0')
        class FakeLive:
            def check(self, mode, itinerary, conn):
                return {'status':'route_observed','checked_at':1798180000,
                        'static_feed_version':'fixture-v1','legs':[{'status':'route_observed','matched_buses':2,
                        'board_prediction':1798180050,'alight_prediction':1798180100}],
                        'source_details':{'vehicle_positions':{'status':'fresh','version_matches':True,'timestamp':1798179990}}}
        args=['--db',str(self.memory),'--index-dir',str(self.index),'check-commute','bus','--depart','2026-12-25T08:00']
        with patch('transitsense.evidence.LiveEvidence', FakeLive):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(args),0)
            self.assertIsNone(get_commute_observation(self.memory,'bus'))
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(args+['--remember-observation']),0)
            self.assertTrue(json.loads(output.getvalue())['observation_change']['changed'])
        obs=get_commute_observation(self.memory,'bus')
        self.assertEqual(obs['summary'],{'status':'route_observed','matched_buses':2,'static_route_id':'R','static_feed_version':'fixture-v1'})
        self.assertNotIn('prediction',json.dumps(obs))

    def test_json_round_trips_unicode_with_cp1252_child_stdout(self):
        # Windows pipes may use CP1252 while the caller expects UTF-8.
        # Do not force UTF-8 in the child or use lossy error replacement.
        name = "Central – తెలుగు 🚇"
        self.files['stops.txt'] = self.files['stops.txt'].replace('A,Central,', f'A,{name},')
        self.build()
        env = {**os.environ, 'PYTHONIOENCODING': 'cp1252:strict', 'PYTHONUTF8': '0'}
        p = subprocess.run([sys.executable, '-m', 'transitsense', '--db', str(self.memory),
                            '--index-dir', str(self.index), 'stops', 'metro', 'A', '--limit', '1'],
                           capture_output=True, env=env, timeout=20)
        self.assertEqual(p.returncode, 0, p.stderr.decode('ascii', errors='backslashreplace'))
        result = json.loads(p.stdout.decode('ascii'))
        self.assertEqual(result['candidates'][0]['name'], name)
        # Ensure the prior en-dash route-plan output also goes through the
        # same hostile child encoding and strict UTF-8 parent decoder.
        self.save()
        result = self.cli('check-commute', 'morning', '--depart', '2026-12-25T08:00', '--no-live', env=env)
        self.assertEqual(result['journeys'][0]['legs'][0]['from_stop_name'], name)

    def test_ask_requires_key_in_controlled_failure(self):
        env = os.environ.copy()
        env.pop('GEMINI_API_KEY', None)
        env.pop('GEMINI_MODEL', None)
        result = self.cli('ask', 'Check morning', ok=False, env=env)
        self.assertIn('GEMINI_API_KEY', result.stderr)
        self.assertNotIn('Traceback', result.stderr)


if __name__ == '__main__':
    unittest.main()
