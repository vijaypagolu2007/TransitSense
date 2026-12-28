"""Independent launcher subprocess tests with fictional indexes and hostile paths."""
from contextlib import closing
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import hashlib,json,os,re,shutil,sqlite3,subprocess,sys,unittest

from test_v12_point_qa import create_fixture

ROOT=Path(__file__).resolve().parents[1]

def clone_program(dst):
    dst.mkdir(parents=True,exist_ok=True)
    for name in ('transitsense','scripts'):
        shutil.copytree(ROOT/name,dst/name,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    if (ROOT/'START.cmd').exists():shutil.copy2(ROOT/'START.cmd',dst/'START.cmd')
    return dst

def audit_environment(work):
    """Reject outbound network and nonloopback bind in launcher and child."""
    aud=work/'network_audit'
    aud.mkdir(exist_ok=True)
    sentinel=aud/'violations.txt'
    (aud/'sitecustomize.py').write_text('''
import sys,os
def audit(event,args):
    if event in ('socket.connect','socket.bind'):
        addr=args[1]
        if isinstance(addr,tuple) and addr and addr[0] not in ('127.0.0.1','::1','localhost'):
            with open(os.environ['TS_QA_SENTINEL'],'a',encoding='utf-8') as f:f.write(event+'\\n')
            raise RuntimeError('External network blocked by independent test')
    if event=='socket.getaddrinfo' and args[0] not in (None,'127.0.0.1','::1','localhost'):
        with open(os.environ['TS_QA_SENTINEL'],'a',encoding='utf-8') as f:f.write(event+'\\n')
        raise RuntimeError('External DNS blocked by independent test')
sys.addaudithook(audit)
''',encoding='utf-8')
    env={k:v for k,v in os.environ.items() if not k.startswith(('TRANSITSENSE_','GEMINI_','PYTHON'))}
    env.update(PYTHONPATH=str(aud),PYTHONIOENCODING='cp1252',PYTHONUTF8='0',PYTHONDONTWRITEBYTECODE='1',TS_QA_SENTINEL=str(sentinel))
    return env,sentinel

def call(root,env,*args):
    return subprocess.run([sys.executable,'-m','scripts.launch',*map(str,args)],cwd=root,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=35)

def result_text(p):return p.stdout.decode('cp1252',errors='strict')
def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()

@contextmanager
def launch_tree(*,with_bus=False,with_metro=True):
    with TemporaryDirectory(prefix='TransitSense independent launcher ') as t:
        work=Path(t);base=work/"Tester's TransitSense workspace"
        root=clone_program(base/'TransitSense-Hyderabad-v1.9'/'TransitSense-Hyderabad-v19')
        old=base/'TransitSense-Hyderabad-v0.2'/'TransitSense-Hyderabad-v02'/'.transitsense'
        side=base/'TransitSense-Hyderabad-v1.4'/'TransitSense-Hyderabad-v14'/'.transitsense'/'pinned-v14'
        env,sentinel=audit_environment(work)
        if with_bus:
            f=create_fixture()
            try:
                (old/'index').mkdir(parents=True)
                shutil.copy2(f.root/'bus.sqlite3',old/'index'/'bus.sqlite3')
                if with_metro:shutil.copy2(f.root/'metro.sqlite3',old/'index'/'metro.sqlite3')
                (side/'walk').mkdir(parents=True);shutil.copy2(f.root/'walk'/'walk.sqlite3',side/'walk'/'walk.sqlite3')
                (side/'shapes').mkdir()
                # Invalid shape evidence should degrade to stops-only, not
                # prevent a legitimate bus-only schedule launcher.
                with closing(sqlite3.connect(side/'shapes'/'bus-shapes.sqlite3')) as conn, conn:
                    conn.execute('CREATE TABLE metadata(key TEXT,value TEXT)')
                    conn.execute('INSERT INTO metadata VALUES("format","incompatible-fixture")')
            finally:f.doCleanups()
        yield work,root,old,side,env,sentinel

class LauncherIndependentIntegration(TestCase):
    def assert_no_writes(self,root,sentinel):
        self.assertFalse((root/'.transitsense').exists())
        self.assertFalse((root/'.env').exists())
        self.assertFalse(sentinel.exists(),'outbound network attempted')

    def test_cmd_wrapper_static_integrity(self):
        body=(ROOT/'START.cmd').read_bytes()
        self.assertNotIn(b'\\r\\n',body)
        self.assertGreaterEqual(body.count(b'\r\n'),10)
        text=body.decode('ascii')
        self.assertIn('pushd "%~dp0" || exit /b 1',text)
        self.assertIn('python -B -m scripts.launch %*',text)
        self.assertIn('set "result=%errorlevel%"',text)
        self.assertIn('exit /b %result%',text)
        self.assertNotIn('pip install',text.casefold())
        self.assertNotIn('curl ',text.casefold())

    def test_empty_setup_has_no_writes_and_helpful_failure(self):
        with launch_tree() as (work,root,old,side,env,sentinel):
            r=call(root,env,'--check')
            text=result_text(r).casefold()
            self.assertNotEqual(r.returncode,0,text)
            self.assertIn('bus',text)
            self.assertTrue('setup' in text or 'index' in text,text)
            self.assert_no_writes(root,sentinel)
            launch=call(root,env)
            self.assertNotEqual(launch.returncode,0,result_text(launch))
            self.assert_no_writes(root,sentinel)

    def test_nested_old_version_paths_bus_only_readiness_and_wrong_path_rejected(self):
        with launch_tree(with_bus=True,with_metro=False) as (work,root,old,side,env,sentinel):
            originals={p:digest(p) for p in old.rglob('*.sqlite3')}
            originals.update({p:digest(p) for p in side.rglob('*.sqlite3')})
            r=call(root,env,'--check')
            text=result_text(r)
            self.assertEqual(r.returncode,0,text)
            self.assertIn('bus',text.casefold())
            self.assertIn('metro',text.casefold())
            self.assertIn('walk',text.casefold())
            self.assertTrue('shape' in text.casefold(),text)
            self.assertIn('Bus point journeys: ready; mixed-mode point journeys: not ready',text)
            self.assertIn('only verified indexed stops',text)
            explicit_shapes=call(root,env,'--check','--shape-dir',side/'shapes')
            self.assertEqual(explicit_shapes.returncode,0,result_text(explicit_shapes))
            self.assertIn('Bus shapes: incompatible (flag)',result_text(explicit_shapes))
            self.assert_no_writes(root,sentinel)
            wrong=call(root,env,'--check','--index-dir',work/'nonexistent explicit index')
            self.assertNotEqual(wrong.returncode,0,result_text(wrong))
            self.assert_no_writes(root,sentinel)
            for p,sha in originals.items():self.assertEqual(digest(p),sha,p)
            env_explicit={**env,'TRANSITSENSE_INDEX_DIR':str(work/'missing env index')}
            wrong=call(root,env_explicit,'--check')
            self.assertNotEqual(wrong.returncode,0,result_text(wrong))
            self.assert_no_writes(root,sentinel)

if __name__=='__main__':unittest.main()
