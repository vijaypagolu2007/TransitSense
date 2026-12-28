from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase,mock
import hashlib,json,sqlite3
from scripts import setup_pinned as setup,doctor
from transitsense import gtfs,shape_geometry
class SetupTests(TestCase):
    def test_local_archive_never_calls_network_and_exact_hash_enforced(self):
        with TemporaryDirectory() as folder:
            p=Path(folder)/'source.zip';p.write_bytes(b'fixture');sha=hashlib.sha256(b'fixture').hexdigest()
            with mock.patch.dict(setup.PINS,{'bus':(sha,'https://example.invalid/immutable')}):
                denied=mock.Mock(side_effect=AssertionError('network used'))
                self.assertEqual(setup.verified_archive('bus',p,opener=denied),b'fixture');denied.assert_not_called()
                p.write_bytes(b'changed')
                with self.assertRaises(setup.SetupError):setup.verified_archive('bus',p,opener=denied)
                denied.assert_not_called()
    def test_existing_target_is_preserved_before_any_archive_access(self):
        with TemporaryDirectory() as folder:
            p=Path(folder)/'existing';p.mkdir();marker=p/'sentinel';marker.write_text('existing')
            with mock.patch.object(setup,'verified_archive',side_effect=AssertionError('downloaded')):
                with self.assertRaises(setup.SetupError):setup.setup(p)
            self.assertEqual(marker.read_text(),'existing')
    def test_fresh_install_uses_same_bytes_and_retains_no_raw_archive(self):
        with TemporaryDirectory() as folder:
            p=Path(folder);bus=p/'personal-bus.zip';metro=p/'personal-metro.zip';bus.write_bytes(b'bus');metro.write_bytes(b'metro')
            pins={m:(hashlib.sha256(m.encode()).hexdigest(),'https://example.invalid/'+m) for m in ('bus','metro')};seen=[]
            def index(mode,path,archive):
                seen.append(('schedule',mode,archive.read_bytes()));path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'index');return {'sha256':pins[mode][0],'trips':1}
            def shapes(mode,index_dir,shape_dir,archive):
                seen.append(('shape',mode,archive.read_bytes()));self.assertTrue((index_dir/(mode+'.sqlite3')).exists());shape_dir.mkdir(parents=True,exist_ok=True);(shape_dir/(mode+'-shapes.sqlite3')).write_bytes(b'shape');return {'static_sha256':pins[mode][0],'shapes':1,'shape_trips':1}
            with mock.patch.dict(setup.PINS,pins,clear=True),mock.patch.object(gtfs,'build_index',side_effect=index),mock.patch.object(shape_geometry,'build_shape_index',side_effect=shapes):
                out=setup.setup(p/'new',bus,metro)
            self.assertEqual(seen,[('schedule','bus',b'bus'),('shape','bus',b'bus'),('schedule','metro',b'metro'),('shape','metro',b'metro')])
            self.assertEqual(out,json.loads((p/'new'/'sources.json').read_text()))
            self.assertEqual(list((p/'new').rglob('*.zip')),[]);self.assertNotIn('personal-',json.dumps(out))
class DoctorTests(TestCase):
    def test_missing_read_only_no_secrets_printed(self):
        with TemporaryDirectory() as folder,mock.patch.dict('os.environ',{'GEMINI_API_KEY':'PRIVATE-KEY-SENTINEL','GEMINI_MODEL':'PRIVATE-MODEL-SENTINEL'}):
            p=Path(folder);out=doctor.inspect(p/'missing-index',p/'missing-shapes',p/'missing-walk');data=json.dumps(out)
            self.assertEqual(out['bus_schedule'],'missing');self.assertFalse(out['bus_ready']);self.assertTrue(out['optional_gemini_env_present']);self.assertNotIn('PRIVATE-',data);self.assertEqual(list(p.iterdir()),[])
    def test_valid_index_and_mismatched_shape_metadata(self):
        with TemporaryDirectory() as folder:
            p=Path(folder);idx=p/'index';shp=p/'shapes';idx.mkdir();shp.mkdir();path=idx/'bus.sqlite3'
            c=sqlite3.connect(path)
            try:
                c.executescript(gtfs.SCHEMA);c.executemany('INSERT INTO metadata VALUES (?,?)',[('mode','bus'),('sha256','a'*64),('feed_version','fixture'),('source','local:bus.zip')]);c.execute("INSERT INTO routes VALUES ('r','R','Route')");c.execute("INSERT INTO stops VALUES ('s','Stop',17.4,78.4,'',0)");c.execute("INSERT INTO trips VALUES ('t','r','svc','End',0)");c.execute("INSERT INTO stop_times VALUES ('t',1,'s',1,1,1,0,0)");c.commit()
            finally:c.close()
            before=path.read_bytes()
            c=sqlite3.connect(shp/'bus-shapes.sqlite3')
            try:c.execute('CREATE TABLE metadata(key TEXT,value TEXT)');c.executemany('INSERT INTO metadata VALUES (?,?)',[('mode','metro'),('sha256','b'*64)]);c.commit()
            finally:c.close()
            out=doctor.inspect(idx,shp,p/'walk');self.assertTrue(out['bus_ready']);self.assertEqual(out['bus_shapes'],'incompatible');self.assertFalse(out['point_journey_ready']);self.assertEqual(path.read_bytes(),before);self.assertFalse((p/'walk').exists())
