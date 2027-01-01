"""Validate existing local transit data and start the private console; never download or rebuild."""
from __future__ import annotations
import argparse
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
VERSION = re.compile(r'TransitSense-Hyderabad-v(?:([0-9]{1,3})|([0-9]{1,2})\.([0-9]{1,2}))\Z')
ENV = {'index':'TRANSITSENSE_INDEX_DIR','shapes':'TRANSITSENSE_SHAPE_DIR','walk':'TRANSITSENSE_WALK_DIR'}
FILES = {'index':('bus.sqlite3','metro.sqlite3'),'shapes':('bus-shapes.sqlite3','metro-shapes.sqlite3'),'walk':('walk.sqlite3',)}
ASSETS = ('index.html','app.js','map.js','style.css','map.css','basemap/hyderabad.geojson','vendor/maplibre-gl-csp.js')


def _safe(path):
    """Auto-discovered paths cannot follow symlinks/junctions, including files."""
    try:
        return path.resolve() == path.absolute()
    except (OSError, RuntimeError, ValueError):
        return False


def _safe_database(path):
    """Discovery permits missing files but never follows another file's alias."""
    if not _safe(path):
        return False
    try:
        info = path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _version(path):
    match = VERSION.fullmatch(path.name)
    if not match:
        return -1
    direct,a,b = match.groups()
    return int(direct) if direct is not None else int(a)*10 + int(b)


def _roots(root):
    yield root
    seen = {root}
    # Only one directory level in each of two containing directories;
    # nested release name must match the enclosing version number.
    for parent in (root.parent, root.parent.parent):
        try:
            dirs = sorted((p for p in parent.glob('TransitSense-Hyderabad-v*') if _version(p)>=0), key=lambda p:(_version(p),p.name), reverse=True)[:64]
        except OSError:
            continue
        for outer in dirs:
            if not _safe(outer) or not outer.is_dir():
                continue
            version = _version(outer)
            nested = outer / f'TransitSense-Hyderabad-v{version:02d}'
            for path in (outer,nested):
                if path not in seen and _safe(path) and path.is_dir():
                    seen.add(path)
                    yield path


def _candidates(root,kind):
    for release in _roots(root):
        for base in (release/'.transitsense', release/'.transitsense/pinned-v14'):
            target = base / kind
            if _safe(target) and all(_safe_database(target/name) for name in FILES[kind]):
                yield target, 'local' if release==root else 'sibling'


def _select(root,kind,explicit,environ,check):
    value = explicit if explicit is not None else environ.get(ENV[kind])
    if value is not None:
        path = Path(value).expanduser().absolute()
        return path, 'flag' if explicit is not None else 'environment', check(path)
    first = None
    for path,source in _candidates(root,kind):
        result = check(path)
        if first is None:
            first = path,source,result
        if result[0]=='ready':
            return path,source,result
    if first is None:
        raise ValueError('No safe automatic data location; specify explicit data paths.')
    # Preserve the first safe local path and its diagnostic, never secretly substitute.
    return first


def resolve_data(project_root, *, index_dir=None, shape_dir=None, walk_dir=None, environ=None):
    from scripts import doctor
    root = Path(project_root).resolve()
    environ = os.environ if environ is None else environ
    def check_index(path):
        return doctor.schedule(path/'bus.sqlite3','bus')
    with doctor._readiness_scope() as receipts:
        index,ix_source,(bus,bmeta) = _select(root,'index',index_dir,environ,check_index)
        metro,mmeta = doctor.schedule(index/'metro.sqlite3','metro') if bus=='ready' else ('schedule_not_ready',{})
        def check_shapes(path):
            return doctor.shapes(path/'bus-shapes.sqlite3','bus',bmeta), None
        def check_walk(path):
            return doctor.walk(path/'walk.sqlite3'), None
        shape,sh_source,(bus_shapes,_) = _select(root,'shapes',shape_dir,environ,check_shapes)
        walk,w_source,(graph,_) = _select(root,'walk',walk_dir,environ,check_walk)
        metro_shapes=doctor.shapes(shape/'metro-shapes.sqlite3','metro',mmeta)
        changed=doctor._changed_ready(receipts,{
            'bus':(index/'bus.sqlite3',bus),'metro':(index/'metro.sqlite3',metro),
            'bus_shapes':(shape/'bus-shapes.sqlite3',bus_shapes),
            'metro_shapes':(shape/'metro-shapes.sqlite3',metro_shapes),
            'graph':(walk/'walk.sqlite3',graph)})
    if 'bus_shapes' in changed:bus_shapes='busy'
    if 'metro_shapes' in changed:metro_shapes='busy'
    if 'bus' in changed:bus,bmeta,bus_shapes='busy',{},'schedule_not_ready'
    if 'metro' in changed:metro,mmeta,metro_shapes='busy',{},'schedule_not_ready'
    if 'graph' in changed:graph='busy'
    return {'index_dir':index,'shape_dir':shape,'walk_dir':walk,'selected_source':{'index':ix_source,'shapes':sh_source,'walk':w_source},'bus_schedule':bus,'metro_schedule':metro,'bus_shapes':bus_shapes,'metro_shapes':metro_shapes,'walking_graph':graph,'bus_ready':bus=='ready','bus_point_ready':bus==graph=='ready','point_journey_ready':bus==metro==graph=='ready'}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check',action='store_true',help='Report local readiness without starting a server.')
    parser.add_argument('--port',type=int,default=8765)
    for name in ('index','shape','walk'):
        parser.add_argument('--'+name+'-dir',type=Path)
    args=parser.parse_args(argv)
    if not 1<=args.port<=65535:
        parser.error('port must be 1-65535')
    if sys.version_info<(3,11):
        print('Python 3.11 or newer is required. Run python --version.')
        return 1
    if not all((ROOT/'transitsense/web'/asset).is_file() for asset in ASSETS):
        print('App files missing. Extract the complete release into a new folder.')
        return 1
    try:
        report=resolve_data(ROOT,index_dir=args.index_dir,shape_dir=args.shape_dir,walk_dir=args.walk_dir)
        memory=ROOT/'.transitsense/memory.sqlite3'
        for db_path in (memory, Path(str(memory)+'-journal'), Path(str(memory)+'-wal'), Path(str(memory)+'-shm')):
            if not _safe_database(db_path):
                raise ValueError('The new release memory path is redirected or not a single regular file. Use a separate local release folder.')
    except (OSError,ValueError,RuntimeError) as exc:
        print('Setup check failed: '+str(exc))
        return 1
    for title,path,status,key in (('Bus schedule','index_dir','bus_schedule','index'),('Bus shapes','shape_dir','bus_shapes','shapes'),('Walking graph','walk_dir','walking_graph','walk')):
        print(f"{title}: {report[status]} ({report['selected_source'][key]}) - {report[path]}")
    print('Metro schedule: '+report['metro_schedule']+'; metro shapes: '+report['metro_shapes'])
    print('Bus point journeys: '+('ready' if report['bus_point_ready'] else 'not ready')+'; mixed-mode point journeys: '+('indexes ready, verified interchange still required' if report['point_journey_ready'] else 'not ready'))
    print('Local structure/provenance checks only; no live feed or model request.')
    if not report['bus_ready']:
        if report['bus_schedule']=='busy':
            print('Bus index has a SQLite sidecar or changed during inspection. Close its writer and retry --check; never delete active sidecars.')
        print('Bus schedule required. Supply --index-dir with an existing index or explicitly run python -m scripts.setup_pinned (see SETUP.md).')
        return 1
    if report['bus_shapes']!='ready':
        print('Optional bus shapes unavailable; only verified indexed stops can be shown. See SETUP.md.')
    if report['walking_graph']!='ready':
        print('Optional walking data unavailable; exact bus-stop journeys/boards still work. See SETUP.md.')
    if args.check:
        return 0
    env=os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"]="1"
    env.update({ENV['index']:str(report['index_dir']),ENV['shapes']:str(report['shape_dir']),ENV['walk']:str(report['walk_dir'])})
    url=f'http://127.0.0.1:{args.port}/'
    print('Open '+url+' after the server starts. Ctrl+C stops it.', flush=True)
    command=[sys.executable,'-m','transitsense','--index-dir',str(report['index_dir']),'--db',str(memory),'serve','--port',str(args.port)]
    try:
        return subprocess.run(command,cwd=ROOT,env=env,check=False,shell=False).returncode
    except KeyboardInterrupt:
        return 0
    except OSError:
        print('Could not start the local server. Check Python and the port, or try --port 8766.')
        return 1


if __name__=='__main__':
    raise SystemExit(main())
