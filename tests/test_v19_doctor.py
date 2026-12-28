from contextlib import closing
from contextlib import redirect_stdout, nullcontext
from io import StringIO
from unittest import TestCase,mock
from pathlib import Path
import sqlite3
from scripts import doctor
class ReadinessTests(TestCase):
    def report(self,bus='ready',metro='missing',graph='ready',bs='ready',ms='missing'):
        return dict(python_311_or_newer=True,started_from_project_root=True,web_assets_present=True,bus_ready=bus=='ready',bus_point_ready=bus==graph=='ready',mixed_point_ready=bus==metro==graph=='ready',point_journey_ready=bus==metro==graph=='ready',bus_shapes=bs,metro_shapes=ms)
    def cli(self,report,*args):
        with mock.patch.object(doctor,'inspect',return_value=report),redirect_stdout(StringIO()):return doctor.main(list(args))
    def test_flag_matrix(self):
        ready=self.report()
        self.assertEqual(self.cli(ready,'--require-bus-points','--require-shapes'),0)
        self.assertEqual(self.cli(ready,'--require-multimodal'),1)
        self.assertEqual(self.cli(self.report(graph='missing'),'--require-bus-points'),1)
        self.assertEqual(self.cli(self.report(graph='missing')),0)
        self.assertEqual(self.cli(self.report(bs='missing'),'--require-bus-points','--require-shapes'),1)
        mixed=self.report(metro='ready')
        self.assertEqual(self.cli(mixed,'--require-multimodal'),0)
        self.assertEqual(self.cli(mixed,'--require-multimodal','--require-shapes'),1)
        self.assertEqual(self.cli(self.report(metro='ready',ms='ready'),'--require-bus-points','--require-multimodal','--require-shapes'),0)
    def test_bus_points_readiness_independent(self):
        with mock.patch.object(doctor,'schedule',side_effect=[('ready',{}),('missing',{})]),mock.patch.object(doctor,'walk',return_value='ready'),mock.patch.object(doctor,'shapes',return_value='missing'):
            result=doctor.inspect('idx','shapes','walk')
        self.assertTrue(result['bus_point_ready']);self.assertFalse(result['mixed_point_ready']);self.assertFalse(result['point_journey_ready'])
    def test_malformed_schema_fail_closed(self):
        with closing(sqlite3.connect(':memory:')) as db, db:
            db.executescript('CREATE TABLE metadata(key TEXT,value TEXT); CREATE TABLE routes(dummy); INSERT INTO routes VALUES (1);')
            db.executemany('INSERT INTO metadata VALUES (?,?)',[('mode','bus'),('sha256','a'*64),('feed_version','fixture')])
            with mock.patch.object(Path,'is_file',return_value=True),mock.patch.object(doctor,'_read',return_value=nullcontext(db)):
                self.assertNotEqual(doctor.schedule(Path('fixture'),'bus')[0],'ready')
