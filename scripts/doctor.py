"""Offline local setup checks. Never writes, fetches, or reads saved commutes."""
from __future__ import annotations
import argparse,importlib.util,json,os,re,sqlite3,sys
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from transitsense import shape_geometry,walking
ROOT=Path(__file__).resolve().parents[1];SHA=re.compile(r'[0-9a-f]{64}\Z')
_READ_RECEIPTS=ContextVar("doctor_read_receipts",default=None)


class _BusyIndex(RuntimeError):
    """Immutable SQLite may miss sidecar-backed changes; do not report ready."""


def _signature(path):
    # lstat detects even zero-length or dangling sidecar files without opening
    # them. Immutable mode cannot safely infer that an observed sidecar is idle.
    path=path.expanduser().resolve()
    for suffix in ('-wal','-journal','-shm'):
        try:
            Path(str(path)+suffix).lstat()
        except FileNotFoundError:
            pass
        else:
            raise _BusyIndex('SQLite sidecar present')
    st=path.stat()
    return (path,st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)


@contextmanager
def _read(path):
    """Inspect a quiescent snapshot without creating SQLite sidecars."""
    before=_signature(path)
    try:
        with closing(sqlite3.connect(before[0].as_uri()+'?mode=ro&immutable=1',uri=True,timeout=1)) as c:
            yield c
    finally:
        try:
            after=_signature(path)
        except (OSError,ValueError,RuntimeError) as exc:
            raise _BusyIndex('Index changed or cannot be rechecked') from exc
        if after!=before:
            raise _BusyIndex('Index changed during check')
        receipts=_READ_RECEIPTS.get()
        if receipts is not None:
            receipts[path.expanduser().absolute()]=after


@contextmanager
def _readiness_scope():
    # Independent callers and threads never share read receipts. Capture only
    # paths actually inspected, not arbitrary neighboring files.
    receipts={}
    token=_READ_RECEIPTS.set(receipts)
    try:
        yield receipts
    finally:
        _READ_RECEIPTS.reset(token)


def _changed_ready(receipts, sources):
    """Bounded final recheck of successful selected reads, not a lock."""
    selected=[(key,path) for key,(path,status) in sources.items()
              if status=='ready' and path.expanduser().absolute() in receipts]
    changed=set()
    # Recheck both directions: a shape/graph check or an early final stat can
    # race with an index writer. There is no atomic multi-file snapshot claim.
    for rows in (selected,reversed(selected)):
        for key,path in rows:
            try:
                if _signature(path)!=receipts[path.expanduser().absolute()]:
                    changed.add(key)
            except (OSError,ValueError,RuntimeError):
                changed.add(key)
    return changed
def _meta(conn):return dict(conn.execute('SELECT key,value FROM metadata'))
def schedule(path,mode):
    try:
        if not path.is_file():return 'missing',{}
        with _read(path) as c:
            meta=_meta(c)
            if meta.get('mode')!=mode or not SHA.fullmatch(meta.get('sha256','')) or not meta.get('feed_version'):return 'incompatible',{}
            required={'routes':'route_id,short_name,long_name','stops':'stop_id,name,lat,lon,parent_station,location_type','trips':'trip_id,route_id,service_id,headsign,direction_id','stop_times':'trip_id,sequence,stop_id,arrival,departure,timepoint,pickup_type,drop_off_type'}
            optional={'calendar':'service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date','calendar_dates':'service_id,date,exception_type','frequencies':'trip_id,start_time,end_time,headway_secs,exact_times','transfers':'from_stop_id,to_stop_id,transfer_type,min_transfer_time'}
            for table,columns in required.items():
                if c.execute('SELECT '+columns+' FROM '+table+' LIMIT 1').fetchone() is None:return 'incompatible',{}
            for table,columns in optional.items():c.execute('SELECT '+columns+' FROM '+table+' LIMIT 1').fetchone()
        return 'ready',meta
    except _BusyIndex:return 'busy',{}
    except (OSError,ValueError,TypeError,RuntimeError,sqlite3.Error):return 'unreadable',{}
def shapes(path,mode,meta):
    if not meta:return 'schedule_not_ready'
    try:
        if not path.is_file():return 'missing'
        with _read(path) as c:
            actual=_meta(c)
            if actual.get('format')!=shape_geometry.FORMAT or actual.get('publisher_source')!=shape_geometry._SOURCES[mode] or any(actual.get(k)!=meta.get(k) for k in ('mode','source','feed_version','sha256')):return 'incompatible'
            source=actual.get('archive_source',shape_geometry._UNRECORDED_ARCHIVE)
            permitted={shape_geometry._SOURCES[mode],shape_geometry._LOCAL_ARCHIVE,shape_geometry._UNRECORDED_ARCHIVE,shape_geometry._PINNED_ARCHIVES.get((mode,meta['sha256']))}
            if source is None or source not in permitted:return 'incompatible'
            if c.execute('SELECT t.trip_id,t.shape_id,typeof(s.vertices) FROM trip_shapes t JOIN shapes s ON s.shape_id=t.shape_id LIMIT 1').fetchone() is None:return 'incompatible'
        return 'ready'
    except _BusyIndex:return 'busy'
    except (OSError,ValueError,TypeError,RuntimeError,sqlite3.Error):return 'unreadable'
def walk(path):
    try:
        if not path.is_file():return 'missing'
        with _read(path) as c:
            if not walking._valid_metadata(_meta(c)):return 'incompatible'
            if c.execute('SELECT id,lat,lon,snap FROM nodes LIMIT 1').fetchone() is None or c.execute('SELECT src,dst,length_m FROM edges LIMIT 1').fetchone() is None:return 'incompatible'
        return 'ready'
    except _BusyIndex:return 'busy'
    except (OSError,ValueError,TypeError,RuntimeError,sqlite3.Error):return 'unreadable'
def inspect(index_dir,shape_dir,walk_dir):
    index_dir,shape_dir,walk_dir=map(lambda p:Path(p).expanduser(),(index_dir,shape_dir,walk_dir))
    bp=index_dir/'bus.sqlite3';mp=index_dir/'metro.sqlite3';wp=walk_dir/'walk.sqlite3'
    bsp=shape_dir/'bus-shapes.sqlite3';msp=shape_dir/'metro-shapes.sqlite3'
    with _readiness_scope() as receipts:
        bus,bmeta=schedule(bp,'bus');metro,mmeta=schedule(mp,'metro');graph=walk(wp)
        bs=shapes(bsp,'bus',bmeta);ms=shapes(msp,'metro',mmeta)
        changed=_changed_ready(receipts,{'bus':(bp,bus),'metro':(mp,metro),'graph':(wp,graph),
                                         'bus_shapes':(bsp,bs),'metro_shapes':(msp,ms)})
    if 'bus_shapes' in changed:bs='busy'
    if 'metro_shapes' in changed:ms='busy'
    if 'bus' in changed:bus,bmeta,bs='busy',{},'schedule_not_ready'
    if 'metro' in changed:metro,mmeta,ms='busy',{},'schedule_not_ready'
    if 'graph' in changed:graph='busy'
    required=('index.html','app.js','map.js','style.css','map.css','basemap/hyderabad.geojson','vendor/maplibre-gl-csp.js')
    return {'python_311_or_newer':sys.version_info>=(3,11),'started_from_project_root':Path.cwd().resolve()==ROOT,'web_assets_present':all((ROOT/'transitsense/web'/asset).is_file() for asset in required),'bus_schedule':bus,'metro_schedule':metro,'bus_pinned_source':('bus',bmeta.get('sha256')) in shape_geometry._PINNED_ARCHIVES,'metro_pinned_source':('metro',mmeta.get('sha256')) in shape_geometry._PINNED_ARCHIVES,'bus_shapes':bs,'metro_shapes':ms,'walking_graph':graph,'optional_osmium_builder_installed':importlib.util.find_spec('osmium') is not None,'optional_gemini_env_present':bool(os.environ.get('GEMINI_API_KEY','').strip() and os.environ.get('GEMINI_MODEL','').strip()),'bus_ready':bus=='ready','bus_point_ready':bus==graph=='ready','mixed_point_ready':bus==metro==graph=='ready','point_journey_ready':bus==metro==graph=='ready','note':'Structure/provenance checks only. Close index writers and retry a busy check. Not a current transit service, online map, Gemini, accessibility or complete database-integrity check.'}
def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--index-dir',default=os.environ.get('TRANSITSENSE_INDEX_DIR','.transitsense/index'))
    p.add_argument('--shape-dir',default=os.environ.get('TRANSITSENSE_SHAPE_DIR','.transitsense/shapes'))
    p.add_argument('--walk-dir',default=os.environ.get('TRANSITSENSE_WALK_DIR','.transitsense/walk'))
    p.add_argument('--require-multimodal',action='store_true');p.add_argument('--require-bus-points',action='store_true');p.add_argument('--require-shapes',action='store_true')
    args=p.parse_args(argv);report=inspect(args.index_dir,args.shape_dir,args.walk_dir);print(json.dumps(report,indent=2))
    ready=report['python_311_or_newer'] and report['started_from_project_root'] and report['web_assets_present'] and report['bus_ready']
    if args.require_bus_points:ready=ready and report['bus_point_ready']
    if args.require_multimodal:ready=ready and report['mixed_point_ready']
    if args.require_shapes:ready=ready and report['bus_shapes']=='ready' and (not args.require_multimodal or report['metro_shapes']=='ready')
    return 0 if ready else 1
if __name__=='__main__':raise SystemExit(main())
