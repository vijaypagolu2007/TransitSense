import os
from pathlib import Path
from link_fixtures import directory_link
import tempfile
import unittest
from unittest.mock import patch
from scripts import launch, doctor


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name).resolve()
        self.root=self.base/'TransitSense-Hyderabad-v1.9'/'TransitSense-Hyderabad-v19'
        self.root.mkdir(parents=True)
        self.ready=self.base/'TransitSense-Hyderabad-v0.2'/'TransitSense-Hyderabad-v02'/'.transitsense/index'
        self.ready.mkdir(parents=True)
        (self.ready/'bus.sqlite3').touch()
        self.walk=self.base/'TransitSense-Hyderabad-v17'/'.transitsense/walk'
        self.walk.mkdir(parents=True)
        (self.walk/'walk.sqlite3').touch()
        self.shape=self.base/'TransitSense-Hyderabad-v14'/'.transitsense/pinned-v14/shapes'
        self.shape.mkdir(parents=True)
        (self.shape/'bus-shapes.sqlite3').touch()
        def schedule(path,mode):
            return ('ready',{'mode':mode,'sha256':'a'*64,'feed_version':'x'}) if path==self.ready/'bus.sqlite3' else ('missing',{})
        def shapes(path,mode,meta):
            return 'ready' if path==self.shape/'bus-shapes.sqlite3' and meta.get('sha256')=='a'*64 else 'missing'
        for target,fn in ((doctor.schedule,schedule),(doctor.shapes,shapes),(doctor.walk,lambda path:'ready' if path==self.walk/'walk.sqlite3' else 'missing')):
            p=patch.object(doctor,target.__name__,side_effect=fn);p.start();self.addCleanup(p.stop)

    def test_nested_sibling_and_pinned(self):
        result=launch.resolve_data(self.root,environ={})
        self.assertEqual(result['index_dir'],self.ready)
        self.assertEqual(result['shape_dir'],self.shape)
        self.assertEqual(result['walk_dir'],self.walk)
        self.assertTrue(result['bus_ready']);self.assertTrue(result['bus_point_ready'])
        self.assertFalse(result['point_journey_ready'])
        self.assertFalse((self.root/'.transitsense').exists())

    def test_explicit_invalid_index_never_falls_back(self):
        missing=self.base/'absent'
        result=launch.resolve_data(self.root,index_dir=missing,environ={'TRANSITSENSE_INDEX_DIR':str(self.ready)})
        self.assertEqual(result['index_dir'],missing)
        self.assertFalse(result['bus_ready'])

    def test_environment_and_explicit_optional(self):
        missing=self.base/'absent'
        result=launch.resolve_data(self.root,walk_dir=missing,environ={'TRANSITSENSE_INDEX_DIR':str(self.ready),'TRANSITSENSE_SHAPE_DIR':str(missing),'TRANSITSENSE_WALK_DIR':str(self.walk)})
        self.assertTrue(result['bus_ready']);self.assertFalse(result['bus_point_ready'])
        self.assertEqual(result['shape_dir'],missing);self.assertEqual(result['walk_dir'],missing)
        self.assertEqual(result['selected_source'],{'index':'environment','shapes':'environment','walk':'flag'})

    def test_unrelated_and_redirected_dirs_not_discovered(self):
        elsewhere=self.base/'other'/'data';elsewhere.mkdir(parents=True)
        unrelated=self.base/'TransitSense-Hyderabad-v18'/'unrelated'/'.transitsense/index';unrelated.mkdir(parents=True)
        alias = self.root/'.transitsense'
        remove = directory_link(self, alias, elsewhere)
        try:
            self.assertNotIn(alias/'index',[x[0] for x in launch._candidates(self.root,'index')])
        finally:
            remove()
        self.assertNotIn(unrelated,[x[0] for x in launch._candidates(self.root,'index')])

    def test_check_does_not_start_or_create_memory(self):
        for name in launch.ASSETS:
            p=self.root/'transitsense/web'/name;p.parent.mkdir(parents=True,exist_ok=True);p.touch()
        with patch.object(launch,'ROOT',self.root),patch.dict(os.environ,{},clear=True),patch.object(launch.subprocess,'run') as child:
            self.assertEqual(launch.main(['--check']),0)
            child.assert_not_called()
            self.assertFalse((self.root/'.transitsense').exists())
            child.return_value.returncode=0
            self.assertEqual(launch.main(['--port','8766']),0)
            args=child.call_args.args[0];kwargs=child.call_args.kwargs
            self.assertEqual(args[-3:],['serve','--port','8766']);self.assertEqual(args[args.index('--db')+1],str(self.root/'.transitsense/memory.sqlite3'))
            self.assertFalse(kwargs['shell']);self.assertEqual(kwargs['cwd'],self.root)
            self.assertEqual(kwargs['env']['TRANSITSENSE_SHAPE_DIR'],str(self.shape))

if __name__=='__main__':unittest.main()
