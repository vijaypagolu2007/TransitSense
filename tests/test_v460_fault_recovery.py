"""Controlled V46 regressions: quiescent doctor and local launcher recovery.

Every index is fictional and lives in an isolated temporary directory.
No real model, provider or memory operation is involved.
"""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.request import Request, build_opener, ProxyHandler

from scripts import doctor, launch
from scripts.ui_fixture import server_context
from test_v19_security import data
from test_v19_integration import clone_program, audit_environment, call, result_text
from test_v70_point_api import fixture, request

ROOT = Path(__file__).resolve().parents[1]


def fingerprint(paths):
    """Stat+bytes of known public/synthetic index files; never saved data."""
    result = {}
    for p in paths:
        if p.is_file():
            st = p.stat()
            result[p] = (st.st_size, st.st_mtime_ns, sha256(p.read_bytes()).hexdigest())
    return result


def doctor_cli(root, env, fixture_root, *flags):
    command = [sys.executable, "-B", "-m", "scripts.doctor", "--index-dir", str(fixture_root/"index"),
               "--shape-dir", str(fixture_root/"shapes"), "--walk-dir", str(fixture_root/"walk"), *flags]
    cp = subprocess.run(command, cwd=root, env=env, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, timeout=30)
    return cp.returncode, json.loads(cp.stdout.decode("cp1252", errors="strict"))


class V46FaultRecoveryTests(unittest.TestCase):
    def test_committed_wal_cannot_hide_wrong_mode(self):
        with tempfile.TemporaryDirectory() as td:
            temp=Path(td)
            root=data(temp/"data",with_shapes=True)
            path=root/"index/bus.sqlite3"
            with closing(sqlite3.connect(path)) as writer:
                self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
                writer.execute("PRAGMA wal_autocheckpoint=0")
                writer.execute("UPDATE metadata SET value='fixture-wrong-mode' WHERE key='mode'")
                writer.commit()
                with closing(sqlite3.connect(path)) as reader:
                    self.assertEqual(reader.execute("SELECT value FROM metadata WHERE key='mode'").fetchone()[0],
                                     "fixture-wrong-mode")
                allfiles=[path,Path(str(path)+"-wal"),Path(str(path)+"-shm")]
                self.assertTrue(allfiles[1].is_file())
                original=fingerprint(allfiles)
                self.assertEqual(doctor.schedule(path,"bus"),("busy",{}))
                env,sentinel=audit_environment(temp)
                code,report=doctor_cli(ROOT,env,root)
                self.assertEqual(code,1)
                self.assertEqual(report["bus_schedule"],"busy")
                self.assertFalse(report["bus_ready"])
                launched=call(ROOT,env,"--check","--index-dir",root/"index","--shape-dir",
                              root/"shapes","--walk-dir",root/"walk")
                self.assertEqual(launched.returncode,1)
                self.assertIn("Bus schedule: busy (flag)",result_text(launched))
                self.assertEqual(fingerprint(allfiles),original)
                self.assertFalse(sentinel.exists())
            # After checkpoint/close, the changed base cannot pass readiness.
            self.assertEqual(doctor.schedule(path,"bus"),("incompatible",{}))
            with closing(sqlite3.connect(path)) as writer:
                writer.execute("UPDATE metadata SET value='bus' WHERE key='mode'")
                writer.commit()
            self.assertEqual(doctor.schedule(path,"bus")[0],"ready")

    def test_active_rollback_journals_are_busy_and_close_recovers(self):
        with tempfile.TemporaryDirectory() as td:
            temp=Path(td); root=data(temp/"data",with_shapes=True)
            state,meta=doctor.schedule(root/"index/bus.sqlite3","bus")
            self.assertEqual(state,"ready")
            shape_path=root/"shapes/bus-shapes.sqlite3"; walk_path=root/"walk/walk.sqlite3"
            for path, check, flags, report_key in (
                (shape_path,lambda:doctor.shapes(shape_path,"bus",meta),("--require-shapes",),"bus_shapes"),
                (walk_path,lambda:doctor.walk(walk_path),("--require-bus-points",),"walking_graph")):
                with self.subTest(kind=report_key),closing(sqlite3.connect(path)) as writer:
                    self.assertEqual(writer.execute("PRAGMA journal_mode=DELETE").fetchone()[0],"delete")
                    writer.execute("BEGIN IMMEDIATE")
                    writer.execute("UPDATE metadata SET value='fixture-changed' WHERE key=(SELECT key FROM metadata LIMIT 1)")
                    journal=Path(str(path)+"-journal")
                    self.assertTrue(journal.is_file())
                    before=fingerprint([path,journal])
                    self.assertEqual(check(),"busy")
                    env,sentinel=audit_environment(temp)
                    code,report=doctor_cli(ROOT,env,root,*flags)
                    self.assertEqual(code,1)
                    self.assertEqual(report[report_key],"busy")
                    self.assertEqual(fingerprint([path,journal]),before)
                    self.assertFalse(sentinel.exists())
                    writer.rollback()
                self.assertFalse(journal.exists())
                self.assertEqual(check(),"ready")

    def test_sidecar_presence_even_empty_is_conservative_and_read_only(self):
        with tempfile.TemporaryDirectory() as td:
            root=data(Path(td)/"data",with_shapes=True)
            bus=root/"index/bus.sqlite3"
            shape=root/"shapes/bus-shapes.sqlite3"
            walk=root/"walk/walk.sqlite3"
            state,meta=doctor.schedule(bus,"bus"); self.assertEqual(state,"ready")
            for p,check in ((bus,lambda:doctor.schedule(bus,"bus")[0]),
                            (shape,lambda:doctor.shapes(shape,"bus",meta)),
                            (walk,lambda:doctor.walk(walk))):
                for suffix in ("-wal","-journal","-shm"):
                    with self.subTest(kind=p.name,suffix=suffix):
                        sidecar=Path(str(p)+suffix)
                        sidecar.touch()
                        before=fingerprint([p,sidecar])
                        self.assertEqual(check(),"busy")
                        self.assertEqual(fingerprint([p,sidecar]),before)
                        sidecar.unlink()
                        self.assertEqual(check(),"ready")

    def test_changed_stat_or_new_sidecar_during_inspection_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            root=data(Path(td)/"data",with_shapes=True)
            bus=root/"index/bus.sqlite3"
            original=doctor._meta
            def changed(conn):
                out=original(conn)
                stat=bus.stat()
                os.utime(bus,ns=(stat.st_atime_ns,stat.st_mtime_ns+2_000_000_000))
                return out
            with patch.object(doctor,"_meta",side_effect=changed):
                self.assertEqual(doctor.schedule(bus,"bus"),("busy",{}))
            self.assertEqual(doctor.schedule(bus,"bus")[0],"ready")
            journal=Path(str(bus)+"-journal")
            def started(conn):
                out=original(conn); journal.touch(); return out
            with patch.object(doctor,"_meta",side_effect=started):
                self.assertEqual(doctor.schedule(bus,"bus"),("busy",{}))
            self.assertTrue(journal.exists())
            journal.unlink()
            self.assertEqual(doctor.schedule(bus,"bus")[0],"ready")

    def test_whole_report_rejects_bus_changed_after_successful_read(self):
        for entry in ("doctor","launcher"):
            with self.subTest(entry=entry),tempfile.TemporaryDirectory() as td:
                temp=Path(td); root=data(temp/"data",with_shapes=True)
                path=root/"index/bus.sqlite3"
                real_schedule=doctor.schedule
                writer=None
                before=None
                def racing_schedule(p,mode):
                    nonlocal writer,before
                    result=real_schedule(p,mode)
                    if mode=="bus" and result[0]=="ready" and writer is None:
                        # A real committed update goes into WAL after the
                        # individual immutable connection has already closed.
                        writer=sqlite3.connect(path)
                        self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
                        writer.execute("PRAGMA wal_autocheckpoint=0")
                        writer.execute("UPDATE metadata SET value='fixture-wrong-mode' WHERE key='mode'")
                        writer.commit()
                        before=fingerprint([path,Path(str(path)+"-wal"),Path(str(path)+"-shm")])
                    return result
                try:
                    with patch.object(doctor,"schedule",side_effect=racing_schedule):
                        if entry=="doctor":
                            report=doctor.inspect(root/"index",root/"shapes",root/"walk")
                        else:
                            report=launch.resolve_data(temp,index_dir=root/"index",
                                                       shape_dir=root/"shapes",walk_dir=root/"walk",environ={})
                    self.assertIsNotNone(writer)
                    self.assertEqual(report["bus_schedule"],"busy")
                    self.assertEqual(report["bus_shapes"],"schedule_not_ready")
                    self.assertFalse(report["bus_ready"])
                    self.assertFalse(report["bus_point_ready"])
                    self.assertEqual(fingerprint(before),before)
                finally:
                    if writer is not None:writer.close()
                self.assertEqual(real_schedule(path,"bus"),("incompatible",{}))

    def test_whole_report_rejects_optional_source_changed_after_read(self):
        for entry in ("doctor","launcher"):
            with self.subTest(entry=entry),tempfile.TemporaryDirectory() as td:
                temp=Path(td); root=data(temp/"data",with_shapes=True)
                target=root/("walk/walk.sqlite3" if entry=="doctor" else "shapes/bus-shapes.sqlite3")
                sidecar=Path(str(target)+"-journal")
                real=doctor.shapes if entry=="doctor" else doctor.walk
                def race(*args,**kwargs):
                    result=real(*args,**kwargs)
                    sidecar.touch()
                    return result
                if entry=="doctor":
                    with patch.object(doctor,"shapes",side_effect=race):
                        report=doctor.inspect(root/"index",root/"shapes",root/"walk")
                    self.assertEqual(report["walking_graph"],"busy")
                    self.assertFalse(report["bus_point_ready"])
                else:
                    with patch.object(doctor,"walk",side_effect=race):
                        report=launch.resolve_data(temp,index_dir=root/"index",
                                                   shape_dir=root/"shapes",walk_dir=root/"walk",environ={})
                    self.assertEqual(report["bus_shapes"],"busy")
                    self.assertTrue(report["bus_point_ready"])
                self.assertTrue(report["bus_ready"])
                self.assertTrue(sidecar.exists())
                sidecar.unlink()
                report=doctor.inspect(root/"index",root/"shapes",root/"walk")
                self.assertTrue(report["bus_point_ready"])
                self.assertEqual(report["bus_shapes"],"ready")

    def test_direct_three_digit_sibling_and_legacy_name_recognized(self):
        with tempfile.TemporaryDirectory() as td:
            temp=Path(td).resolve(); base=temp/"releases"
            project=clone_program(base/"TransitSense-Hyderabad-v350")
            old=data(base/"TransitSense-Hyderabad-v260"/".transitsense",with_shapes=True)
            env,sentinel=audit_environment(temp)
            original=fingerprint(list(old.rglob("*.sqlite3")))
            cp=call(project,env,"--check")
            self.assertEqual(cp.returncode,0,result_text(cp))
            self.assertIn("Bus schedule: ready (sibling)",result_text(cp))
            self.assertIn(str(old/"index"),result_text(cp))
            self.assertFalse((project/".transitsense").exists())
            self.assertFalse(sentinel.exists())
            self.assertEqual(fingerprint(original),original)
            for name,version in (("TransitSense-Hyderabad-v02",2),("TransitSense-Hyderabad-v0.2",2),
                                 ("TransitSense-Hyderabad-v1.9",19),("TransitSense-Hyderabad-v35.0",350),
                                 ("TransitSense-Hyderabad-v999",999),("TransitSense-Hyderabad-v1234",-1),
                                 ("TransitSense-Hyderabad-v1.9-extra",-1)):
                self.assertEqual(launch._version(Path(name)),version,name)

    def test_missing_corrupt_and_restored_http_indexes(self):
        opener=build_opener(ProxyHandler({}))
        with fixture() as (svc,calls),server_context(svc) as url:
            with opener.open(url+"/",timeout=5) as r:
                token=re.search(r'<meta\s+name="transitsense-token"\s+content="([^"]+)"',
                                r.read().decode("utf-8")).group(1)
            def journey():
                req=Request(url+"/api/auto-point-bus",data=json.dumps(request()).encode(),
                            headers={"Content-Type":"application/json","Origin":url,"X-TransitSense-Token":token})
                with opener.open(req,timeout=8) as r:
                    self.assertEqual(r.status,200)
                    return json.load(r)
            def good():
                out=journey()
                self.assertEqual(out["status"],"ok",out)
                self.assertTrue(out["journeys"])
                self.assertEqual(out["journeys"][0]["legs"][0]["geometry"]["type"],"gtfs_shape")
            good()
            for p,mandatory in ((svc.index_dir/"bus.sqlite3",True),
                                (svc.shape_dir/"bus-shapes.sqlite3",False),
                                (svc.walk_dir/"walk.sqlite3",True)):
                original=p.read_bytes()
                saved=p.with_name(p.name+".fixture-save")
                for corrupt in (False,True):
                    with self.subTest(kind=p.name,corrupt=corrupt):
                        p.replace(saved)
                        try:
                            if corrupt:p.write_bytes(b"fictional corrupt index")
                            out=journey()
                            if mandatory:
                                self.assertEqual(out["status"],"unavailable",out)
                                self.assertEqual(out["journeys"],[])
                            else:
                                # Shape index is optional; a schematic is honest fallback.
                                self.assertEqual(out["status"],"ok",out)
                                self.assertEqual(out["journeys"][0]["legs"][0]["geometry"]["type"],
                                                 "stop_sequence_schematic")
                                self.assertNotIn("path",out["journeys"][0]["legs"][0]["geometry"])
                        finally:
                            if p.exists():p.unlink()
                            saved.replace(p)
                        self.assertEqual(p.read_bytes(),original)
                        good()
            self.assertEqual(calls,[])
            self.assertFalse(svc.memory_db.exists())

    def test_launcher_port_conflict_then_restart_and_actual_http(self):
        # No external network: use the independent fixture audit hook and
        # explicit loopback bind. Only the cloned application may be started.
        opener=build_opener(ProxyHandler({}))
        with tempfile.TemporaryDirectory() as td:
            temp=Path(td); project=clone_program(temp/"release"/"TransitSense-Hyderabad-v350")
            root=data(temp/"data",with_walk=False)
            env,sentinel=audit_environment(temp)
            flags=["--index-dir",str(root/"index"),"--shape-dir",str(root/"shapes"),"--walk-dir",str(root/"walk")]
            original=fingerprint(list(root.rglob("*.sqlite3")))
            with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as held:
                held.bind(("127.0.0.1",0)); held.listen()
                port=held.getsockname()[1]
                bad=call(project,env,"--port",port,*flags)
                self.assertNotEqual(bad.returncode,0)
            command=[sys.executable,"-B","-m","scripts.launch","--port",str(port),*flags]
            # Stop the real HTTP server cooperatively from the isolated test
            # environment. Never invoke a process-tree killer on the host.
            stop = temp / "stop-server"
            env["TS_TEST_STOP"] = str(stop)
            with (sentinel.parent / "sitecustomize.py").open("a", encoding="utf-8") as hook:
                hook.write("""
import socketserver, threading, time
serve = socketserver.BaseServer.serve_forever
def bounded_server(server, *args, **kwargs):
    def finish():
        deadline = time.monotonic() + 30
        while not os.path.exists(os.environ["TS_TEST_STOP"]) and time.monotonic() < deadline:
            time.sleep(.05)
        server.shutdown()
    threading.Thread(target=finish, daemon=True).start()
    return serve(server, *args, **kwargs)
socketserver.BaseServer.serve_forever = bounded_server
""")
            child=subprocess.Popen(command,cwd=project,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                url=f"http://127.0.0.1:{port}"
                html=None
                for _ in range(120):
                    if child.poll() is not None:self.fail("Launcher stopped before local server readiness")
                    try:
                        with opener.open(url+"/",timeout=.4) as r:
                            html=r.read().decode("utf-8");break
                    except OSError:
                        time.sleep(.05)
                self.assertIsNotNone(html)
                token=re.search(r'<meta\s+name="transitsense-token"\s+content="([^"]+)"',html).group(1)
                req=Request(url+"/api/point-catalog",data=b'{"query":"Fixture Stop"}',
                            headers={"Content-Type":"application/json","Origin":url,"X-TransitSense-Token":token})
                with opener.open(req,timeout=5) as r:
                    reply=json.load(r)
                self.assertEqual(reply["status"],"ok")
                self.assertTrue(reply["candidates"])
                req=Request(url+"/api/plan",data=json.dumps({
                    "mode":"bus","origin_id":"S","destination_id":"T",
                    "depart_at":"2026-12-25T08:00:00+05:30","live":False,
                }).encode(),headers={"Content-Type":"application/json","Origin":url,"X-TransitSense-Token":token})
                with opener.open(req,timeout=5) as r:
                    reply=json.load(r)
                self.assertEqual(reply["status"],"ok",reply)
                self.assertTrue(reply["journeys"])
            finally:
                stop.touch()
                self.assertEqual(child.wait(timeout=10), 0)
            self.assertEqual(fingerprint(original),original)
            self.assertFalse((project/".transitsense/memory.sqlite3").exists())
            self.assertFalse(sentinel.exists())


if __name__=="__main__":
    unittest.main()
