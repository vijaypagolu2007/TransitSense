"""Independent launcher path/privacy/readiness checks with local synthetic files."""
from contextlib import closing, redirect_stdout, redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
from link_fixtures import directory_link, hardlink
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import launch
from transitsense.gtfs import SCHEMA
from transitsense import shape_geometry, walking

def schedule(path,mode):
    path.parent.mkdir(parents=True,exist_ok=True)
    digest="a"*64 if mode=="bus" else "b"*64
    source=shape_geometry._SOURCES[mode]
    with closing(sqlite3.connect(path)) as cx,cx:
        cx.executescript(SCHEMA)
        cx.executemany("INSERT INTO metadata VALUES (?,?)",[
            ("mode",mode),("feed_version","fixture"),("source",source),("sha256",digest)])
        cx.execute("INSERT INTO routes VALUES ('R','1','Fixture')")
        cx.executemany("INSERT INTO stops VALUES (?,?,?,?,?,?)",[
            ("S","Fixture Stop",17.4,78.5,None,0),("T","Fixture End",17.401,78.5,None,0)])
        cx.execute("INSERT INTO trips VALUES ('T','R','S','Fixture End',0)")
        cx.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",[
            ("T",1,"S",29400,29400,1,0,0),("T",2,"T",30000,30000,1,0,0)])
        cx.execute("INSERT INTO calendar VALUES ('S',1,1,1,1,1,1,1,'20261225','20261225')")
    return path
def shapes(path,mode):
    path.parent.mkdir(parents=True,exist_ok=True)
    digest="a"*64 if mode=="bus" else "b"*64
    source=shape_geometry._SOURCES[mode]
    with closing(sqlite3.connect(path)) as cx,cx:
        cx.executescript("CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);"
                       "CREATE TABLE trip_shapes(trip_id TEXT,shape_id TEXT);CREATE TABLE shapes(shape_id TEXT,vertices BLOB);")
        cx.executemany("INSERT INTO metadata VALUES (?,?)",[
            ("mode",mode),("feed_version","fixture"),("source",source),("sha256",digest),
            ("format",shape_geometry.FORMAT),("publisher_source",source),("archive_source",shape_geometry._LOCAL_ARCHIVE)])
        cx.execute("INSERT INTO trip_shapes VALUES ('T','S')")
        cx.execute("INSERT INTO shapes VALUES ('S',?)",(b"fixture-geometry-bytes",))
    return path
def graph(path):
    path.parent.mkdir(parents=True,exist_ok=True)
    walking._build_graph_from_records([(1,17.4,78.5,{}),(2,17.401,78.5,{})],
                                      [([1,2],{"highway":"footway"})],path)
    return path
def data(root,metro=False,with_shapes=False,with_walk=True):
    root.mkdir(parents=True,exist_ok=True)
    schedule(root/"index"/"bus.sqlite3","bus")
    if metro:schedule(root/"index"/"metro.sqlite3","metro")
    if with_shapes:
        shapes(root/"shapes"/"bus-shapes.sqlite3","bus")
        if metro:shapes(root/"shapes"/"metro-shapes.sqlite3","metro")
    if with_walk:graph(root/"walk"/"walk.sqlite3")
    return root

class LauncherSecurityTests(unittest.TestCase):
    def file_alias(self, link, target):
        """Exercise actual symlinks, or NTFS hardlinks without symlink privilege."""
        try:
            link.symlink_to(target)
        except OSError as exc:
            if os.name != "nt" or exc.winerror != 1314:
                raise
            # The independent sibling still needs a single-linked database.
            # Link a byte-for-byte copy outside the discovery tree.
            copy = self.base / ("alias-target-" + link.name)
            shutil.copyfile(target, copy)
            hardlink(self, link, copy)
            self.assertEqual(link.lstat().st_nlink, 2)

    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup);self.base=Path(tmp.name)
        self.root=self.base/"TransitSense-Hyderabad-v19";self.root.mkdir()
        for asset in launch.ASSETS:
            target=self.root/"transitsense"/"web"/asset
            target.parent.mkdir(parents=True,exist_ok=True);target.write_text("fixture")
        self.old=data(self.base/"TransitSense-Hyderabad-v0.2"/"TransitSense-Hyderabad-v02"/".transitsense",
                      metro=True,with_shapes=True)
        # The surrounding machine may have old private files. Test fixtures
        # contain sentinels only: launcher must not open any of these.
        (self.old/".env").write_text("PRIVATE_FIXTURE_ONLY")
        (self.old/"memory.sqlite3").write_text("fixture old private sentinel")
        (self.old/"session.log").write_text("private fixture log")
        self.enterContext(patch.object(launch,"ROOT",self.root))
        self.remote=self.enterContext(patch("transitsense.live.get_json",side_effect=AssertionError("No live request")))
        self.net=self.enterContext(patch("urllib.request.urlopen",side_effect=AssertionError("No network request")))
        self.spawn=self.enterContext(patch.object(launch.subprocess,"run"))
        self.spawn.return_value.returncode=0
        self.enterContext(patch.dict(os.environ,{},clear=True))
    def paths_before(self):
        return {str(p.relative_to(self.base)):(p.is_dir(),p.stat().st_size,p.stat().st_mtime_ns)
                for p in self.base.rglob("*") if not p.is_symlink()}
    def resolve(self,**extra):
        return launch.resolve_data(self.root,environ={},**extra)
    def cli(self,*args):
        out=StringIO();err=StringIO()
        with redirect_stdout(out),redirect_stderr(err):
            try:code=launch.main(list(args))
            except SystemExit as exc:code=exc.code
        return code,out.getvalue(),err.getvalue()
    def assert_offline(self):
        self.remote.assert_not_called();self.net.assert_not_called()
    def test_sibling_exact_layout_readonly_without_memory_or_recursive_scan(self):
        # A deep unrelated tree contains a seemingly compatible index: it
        # must not be discovered by recursive scans or arbitrary path search.
        data(self.base/"PersonalFixture"/"deep"/"TransitSense-Hyderabad-v99"/".transitsense")
        before=self.paths_before()
        allowed={self.old/"index"/"bus.sqlite3",self.old/"index"/"metro.sqlite3",
                 self.old/"shapes"/"bus-shapes.sqlite3",self.old/"shapes"/"metro-shapes.sqlite3",
                 self.old/"walk"/"walk.sqlite3"}
        real_connect=sqlite3.connect;opened=[]
        def connect(database,*args,**kwargs):
            uri=database
            self.assertIsInstance(uri,str)
            self.assertTrue(uri.startswith("file:") and "mode=ro" in uri and "immutable=1" in uri,uri)
            self.assertTrue(any(uri.startswith(p.resolve().as_uri()+"?") for p in allowed),uri)
            opened.append(uri);return real_connect(uri,*args,**kwargs)
        def forbidden(*_a,**_kw):raise AssertionError("Arbitrary filesystem scan/read forbidden")
        real_glob=Path.glob
        def approved_glob(path,pattern):
            self.assertEqual(pattern,"TransitSense-Hyderabad-v*")
            self.assertIn(path,{self.root.parent,self.root.parent.parent})
            return real_glob(path,pattern)
        with patch.object(Path,"rglob",forbidden),patch.object(Path,"glob",approved_glob),patch.object(Path,"read_text",forbidden),patch.object(Path,"read_bytes",forbidden),patch("sqlite3.connect",side_effect=connect):
            result=self.resolve()
        self.assertTrue(opened)
        self.assertEqual(Path(result["index_dir"]),self.old/"index")
        self.assertEqual(Path(result["shape_dir"]),self.old/"shapes")
        self.assertEqual(Path(result["walk_dir"]),self.old/"walk")
        self.assertTrue(result["bus_point_ready"])
        self.assertTrue(result["point_journey_ready"])
        self.assertEqual(result["selected_source"],{"index":"sibling","shapes":"sibling","walk":"sibling"})
        self.assertFalse((self.root/".transitsense").exists())
        self.assertEqual(self.paths_before(),before)
        self.assert_offline();self.spawn.assert_not_called()

    def test_explicit_missing_flag_or_env_never_silently_falls_back(self):
        absent=self.base/"absent-fixture"
        for flag,source,status in (("index_dir","index","bus_schedule"),("shape_dir","shapes","bus_shapes"),("walk_dir","walk","walking_graph")):
            # A valid sibling exists; explicit invalid override is never replaced.
            with self.subTest(flag=flag):
                try:result=self.resolve(**{flag:absent})
                except ValueError:continue
                self.assertEqual(Path(result[flag]),absent)
                self.assertEqual(result["selected_source"][source],"flag")
                self.assertNotEqual(result[status],"ready")
        for var,flag,source,status in (("TRANSITSENSE_INDEX_DIR","index_dir","index","bus_schedule"),("TRANSITSENSE_SHAPE_DIR","shape_dir","shapes","bus_shapes"),("TRANSITSENSE_WALK_DIR","walk_dir","walk","walking_graph")):
            with self.subTest(var=var):
                try:result=launch.resolve_data(self.root,environ={var:str(absent)})
                except ValueError:continue
                self.assertEqual(Path(result[flag]),absent)
                self.assertEqual(result["selected_source"][source],"environment")
                self.assertNotEqual(result[status],"ready")
        code,_,_=self.cli("--index-dir",str(absent));self.assertNotEqual(code,0)
        # Optional explicit bad paths legitimately degrade to stop-only mode,
        # but the check must report them and not silently load sibling data.
        code,out,_=self.cli("--check","--shape-dir",str(absent),"--walk-dir",str(absent))
        self.assertEqual(code,0)
        self.assertIn("Optional bus shapes unavailable",out)
        self.assertIn("Optional walking data unavailable",out)
        self.assertIn(str(absent),out)
        self.assert_offline();self.spawn.assert_not_called()

    def test_local_auto_symlink_paths_and_files_are_not_followed(self):
        local=self.root/".transitsense"
        remove_alias = directory_link(self, local, self.old)
        try:
            self.assertEqual(local.resolve(), self.old.resolve())
            result=self.resolve()
            self.assertEqual(result["selected_source"]["index"],"sibling")
            self.assertEqual(Path(result["index_dir"]),self.old/"index")
        finally:
            remove_alias()
        local.mkdir()
        localidx=local/"index";localidx.mkdir()
        self.file_alias(localidx/"bus.sqlite3",self.old/"index"/"bus.sqlite3")
        self.file_alias(localidx/"metro.sqlite3",self.old/"index"/"metro.sqlite3")
        result=self.resolve()
        self.assertEqual(result["selected_source"]["index"],"sibling")
        self.assertEqual(Path(result["index_dir"]),self.old/"index")
        self.assert_offline();self.spawn.assert_not_called()

    def test_hardlinked_auto_indexes_are_excluded_before_sqlite_open(self):
        local=data(self.root/".transitsense", with_shapes=True)
        for kind,filename in (("index","bus.sqlite3"),("shapes","bus-shapes.sqlite3"),("walk","walk.sqlite3")):
            hardlink(self, self.base/filename, local/kind/filename)
        with patch("sqlite3.connect",wraps=sqlite3.connect) as connect:
            result=self.resolve()
        self.assertTrue(connect.called)
        for call in connect.call_args_list:
            self.assertTrue(call.args[0].startswith(self.old.resolve().as_uri()+"/"),call.args[0])
        self.assertEqual(result["selected_source"],{"index":"sibling","shapes":"sibling","walk":"sibling"})
        self.assertTrue(result["bus_point_ready"])
        self.assert_offline();self.spawn.assert_not_called()

    def test_explicit_precedence_and_check_mode_never_launches_or_creates_memory(self):
        chosen=data(self.base/"Explicit Fixture & ampersand",metro=False,with_shapes=True)
        other=data(self.base/"env-override",metro=True,with_shapes=True)
        result=launch.resolve_data(self.root,index_dir=chosen/"index",
                                   environ={"TRANSITSENSE_INDEX_DIR":str(other/"index")})
        self.assertEqual(Path(result["index_dir"]),chosen/"index")
        self.assertEqual(result["selected_source"]["index"],"flag")
        before=self.paths_before()
        code,_,_=self.cli("--check","--index-dir",str(chosen/"index"),"--shape-dir",str(chosen/"shapes"),"--walk-dir",str(chosen/"walk"))
        self.assertEqual(code,0)
        self.assertEqual(self.paths_before(),before)
        self.assertFalse((self.root/".transitsense").exists())
        self.assert_offline();self.spawn.assert_not_called()

    def test_launch_uses_current_interpreter_literal_args_local_memory_no_shell(self):
        chosen=data(self.base/"Explicit Fixture & ampersand",metro=True,with_shapes=True)
        code,_,_=self.cli("--index-dir",str(chosen/"index"),"--shape-dir",str(chosen/"shapes"),
                         "--walk-dir",str(chosen/"walk"),"--port","8769")
        self.assertEqual(code,0)
        self.spawn.assert_called_once()
        command=self.spawn.call_args.args[0];kw=self.spawn.call_args.kwargs
        self.assertEqual(command,[sys.executable,"-m","transitsense","--index-dir",str(chosen/"index"),
                                  "--db",str(self.root/".transitsense"/"memory.sqlite3"),"serve","--port","8769"])
        self.assertIs(kw["shell"],False)
        self.assertEqual(Path(kw["cwd"]),self.root)
        self.assertEqual(kw["env"]["TRANSITSENSE_SHAPE_DIR"],str(chosen/"shapes"))
        self.assertEqual(kw["env"]["TRANSITSENSE_WALK_DIR"],str(chosen/"walk"))
        self.assertNotIn(str(self.old/"memory.sqlite3"),command)
        self.assertFalse((self.root/".transitsense"/"memory.sqlite3").exists())
        self.assert_offline()

    def test_bad_port_no_launch_or_network_and_no_memory_alias(self):
        for port in ("0","65536","abc","1 & echo bad"):
            code,_,_=self.cli("--port",port)
            self.assertNotEqual(code,0)
        self.spawn.assert_not_called()
        local=self.root/".transitsense";local.mkdir()
        self.file_alias(local/"memory.sqlite3",self.old/"memory.sqlite3")
        code,_,_=self.cli()
        self.assertNotEqual(code,0)
        self.spawn.assert_not_called();self.assert_offline()


    def test_memory_hardlinks_directories_and_redirected_sidecars_fail_closed(self):
        local=self.root/".transitsense";local.mkdir()
        mem=local/"memory.sqlite3"
        original=(self.old/"memory.sqlite3").read_bytes()
        # A directory cannot be treated as a database; even --check rejects it.
        mem.mkdir()
        code,_,_=self.cli("--check");self.assertNotEqual(code,0)
        mem.rmdir()
        hardlink(self, mem, self.old/"memory.sqlite3")
        code,_,_=self.cli();self.assertNotEqual(code,0);mem.unlink()
        for suffix in ("-journal","-wal","-shm"):
            side=Path(str(mem)+suffix)
            self.file_alias(side,self.old/"memory.sqlite3")
            code,_,_=self.cli("--check");self.assertNotEqual(code,0);side.unlink()
        self.assertEqual((self.old/"memory.sqlite3").read_bytes(),original)
        self.assertFalse(mem.exists());self.spawn.assert_not_called();self.assert_offline()
