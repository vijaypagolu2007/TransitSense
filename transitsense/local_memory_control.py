"""Explicit local-only portability and exact legacy forget; no network or migration."""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
import unicodedata

from . import auto_commutes, commutes, point_commutes


class MemoryControlError(ValueError):
    """A safe, non-private description of a refused operation."""


_LEGACY_SQL = {
    'journeys': 'CREATE TABLE journeys(name TEXT PRIMARY KEY, route_id TEXT NOT NULL, stop_id TEXT)',
    'obs': 'CREATE TABLE obs(name TEXT PRIMARY KEY, ts INTEGER NOT NULL, summary TEXT NOT NULL)',
    'history': 'CREATE TABLE history(id INTEGER PRIMARY KEY, name TEXT NOT NULL, ts INTEGER NOT NULL, summary TEXT NOT NULL)',
}
# Column name, SQLite declared type, not-null flag, primary key ordinal.
_SCHEMAS = {
    'journeys': (('name','TEXT',0,1),('route_id','TEXT',1,0),('stop_id','TEXT',0,0)),
    'commutes': (('name','TEXT',0,1),('mode','TEXT',1,0),('origin_id','TEXT',1,0),('destination_id','TEXT',1,0),('depart_time','TEXT',0,0),('arrive_by','TEXT',0,0),('max_transfers','INTEGER',1,0)),
    'auto_commutes': (('name','TEXT',0,1),('origin_id','TEXT',1,0),('destination_id','TEXT',1,0),('depart_time','TEXT',1,0),('arrive_by','TEXT',0,0),('revision','TEXT',1,0)),
    'point_commutes': (('name','TEXT',0,1),('mode','TEXT',1,0),('origin_lat','REAL',1,0),('origin_lon','REAL',1,0),('origin_name','TEXT',0,0),('destination_lat','REAL',1,0),('destination_lon','REAL',1,0),('destination_name','TEXT',0,0),('depart_time','TEXT',0,0),('arrive_by','TEXT',0,0),('revision','TEXT',1,0),('network','TEXT',0,0),('bus_transfers','INTEGER',0,0),('access_points','TEXT',0,0)),
}
_TABLES = {'legacy':'journeys','commute':'commutes','point':'point_commutes','auto':'auto_commutes'}
_TOKEN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}')
_REV = re.compile(r'[0-9a-f]{32}')


def _fail(message):
    raise MemoryControlError(message)


def _check_local_path(value):
    """Never follow static symlinks, reparse points, UNC or dot-dot aliases."""
    raw = os.fspath(value)
    if not isinstance(raw, str) or not raw or raw.startswith(('\\\\','//')) or raw == ':memory:':
        _fail('Select an explicit local filesystem path.')
    p = Path(raw)
    if '..' in p.parts or (p.drive and not p.is_absolute()):
        _fail('Use an explicit local path without parent traversal.')
    p = p.absolute()
    # A POSIX root is safe; on Windows reject UNC/network namespace paths above.
    for part in [*reversed(p.parents), p]:
        try:
            st = part.lstat()
        except FileNotFoundError:
            if part == p:
                break
            _fail('The selected parent directory must already exist.')
        if stat.S_ISLNK(st.st_mode) or (getattr(st,'st_file_attributes',0) & 0x400):
            _fail('Links and reparse points are not supported.')
        if part != p and not stat.S_ISDIR(st.st_mode):
            _fail('The selected parent must be a directory.')
    return p


def _sig(st):
    return st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns


def _db_signature(path):
    path = _check_local_path(path)
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        _fail('Select an existing regular database with exactly one filesystem link.')
    return _sig(st)


def _quiescent(path):
    before = _db_signature(path)
    if any(os.path.lexists(str(path) + suffix) for suffix in ('-journal','-wal','-shm')):
        _fail('Close the application and resolve database sidecar files before proceeding.')
    # WAL mode may need new sidecars even on a read-only connection. Refuse
    # the WAL header rather than using immutable=1 (which can ignore commits).
    with path.open('rb') as f:
        head = f.read(100)
    if len(head) != 100 or head[:16] != b'SQLite format 3\x00' or head[18:20] != b'\x01\x01':
        _fail('A quiescent rollback-journal SQLite database is required.')
    if _db_signature(path) != before:
        _fail('The selected database changed; retry when the application is closed.')
    return before


def _exact_name(value):
    if not isinstance(value,str) or not value.strip() or len(value)>100 or any(unicodedata.category(c).startswith('C') for c in value):
        _fail('Supply an exact bounded nonempty preference name.')
    return value


def _token(value):
    if not isinstance(value,str) or not _TOKEN.fullmatch(value):
        _fail('Supply an exact nonempty route or stop ID.')
    return value


def _unique_object(pairs):
    result = {}
    for key, val in pairs:
        if key in result:
            _fail('Ambiguous saved preference metadata.')
        result[key] = val
    return result


def _sql_normalize(value):
    return re.sub(r'\s+','',value).casefold()


def _ordinary_table(conn,table):
    rows = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name COLLATE BINARY=?",(table,)).fetchall()
    if len(rows) != 1 or not isinstance(rows[0][0],str) or not re.match(r'^\s*CREATE\s+TABLE\s+',rows[0][0],re.I):
        _fail('The selected preference table is unavailable or unrecognized.')
    return rows[0][0]


def _schema(conn,table):
    _ordinary_table(conn,table)
    rows=conn.execute(f'PRAGMA table_xinfo("{table}")').fetchall()
    observed=tuple((r[1],r[2].upper(),r[3],r[5]) for r in rows)
    wanted=_SCHEMAS[table]
    if any(r[6]!=0 for r in rows) or (observed != wanted and not (table=='point_commutes' and observed==wanted[:-3])):
        _fail('The saved preference schema is not recognized; nothing was exported.')
    return tuple(r[1] for r in rows)


def _profile(conn,kind,name,revision):
    table=_TABLES[kind]
    columns=_schema(conn,table)
    # Explicit projection and binary equality; never SELECT * from a malformed
    # table or pick an arbitrary duplicate. LIMIT 2 is enough to reject ambiguity.
    projection=','.join(f'"{c}"' for c in columns)
    rows=conn.execute(f'SELECT {projection} FROM "{table}" WHERE name COLLATE BINARY=? LIMIT 2',(name,)).fetchall()
    if len(rows)!=1 or rows[0]['name']!=name:
        _fail('Exactly one matching saved preference is required.')
    row=rows[0]
    if kind=='legacy':
        return {'name':name,'route_id':_token(row['route_id']), 'stop_id':None if row['stop_id'] is None else _token(row['stop_id'])}
    if kind=='commute':
        value=commutes._profile(row)
    elif kind=='auto':
        value=auto_commutes._profile(row)
    else:
        if row['mode']!='multimodal' or point_commutes._name(name)!=name:
            _fail('The selected point preference is invalid.')
        point_commutes._local_time(row['depart_time']);point_commutes._local_time(row['arrive_by'])
        if 'access_points' in columns and row['access_points'] is not None:
            raw=row['access_points']
            if not isinstance(raw,str) or len(raw)>8192:
                _fail('Invalid point preference metadata.')
            json.loads(raw,object_pairs_hook=_unique_object)
        value=point_commutes._profile(row)
        origin=point_commutes._point(value['origin']);destination=point_commutes._point(value['destination'])
        if origin[:2]==destination[:2]:
            _fail('The selected point preference is invalid.')
    if value is None or value['name']!=name:
        _fail('The selected preference is invalid.')
    if kind in ('point','auto') and value.get('revision')!=revision:
        _fail('The saved preference revision does not match.')
    return value


def _connect(path, mode):
    conn=sqlite3.connect(path.as_uri()+'?mode='+mode,uri=True,timeout=0)
    try:
        conn.row_factory=sqlite3.Row
        conn.execute('PRAGMA trusted_schema=OFF')
        if mode=='ro':
            conn.execute('PRAGMA query_only=ON')
        return conn
    except BaseException:
        conn.close()
        raise


def _identity(path):
    st=path.lstat()
    return st.st_dev,st.st_ino


def _publish_exclusive(temp, path):
    """Publish a complete file in the same directory without replacing a rival."""
    if os.name == "nt":
        # Windows rename fails if the destination exists, even where creation
        # of hard links is denied. Never substitute replace or POSIX rename.
        os.rename(temp, path)
    else:
        os.link(temp, path, follow_symlinks=False)


def _publish_private(path,payload,source_guard):
    # The temporary file is private and fsynced before exclusive publication.
    path=_check_local_path(path)
    if os.path.lexists(path):
        _fail('The output already exists; choose a new file.')
    parent_identity=_identity(path.parent)
    fd,tempname=tempfile.mkstemp(prefix='.private-transitsense-',suffix='.tmp',dir=path.parent)
    temp=Path(tempname)
    temp_identity=_identity(temp)
    try:
        with os.fdopen(fd,'wb') as out:
            if out.write(payload)!=len(payload):
                _fail('The private export could not be completed.')
            out.flush();os.fsync(out.fileno())
        _check_local_path(path)
        if _identity(path.parent)!=parent_identity or _identity(temp)!=temp_identity:
            _fail('The selected output directory changed.')
        source_guard()
        _publish_exclusive(temp, path)
    finally:
        # Never unlink a replacement file. A hard failure leaves at most the
        # private temporary name, never a truncated requested JSON file.
        try:
            if _identity(temp)==temp_identity:temp.unlink()
        except FileNotFoundError:
            pass


def export_preference(db_path,kind,name,output_path,*,revision=None,confirm_private_export=False):
    """Export one exact selected local preference; return no private content."""
    if confirm_private_export is not True or kind not in _TABLES:
        _fail('Explicit private export confirmation and preference kind are required.')
    name=_exact_name(name)
    if kind in ('auto','point'):
        if not isinstance(revision,str) or not _REV.fullmatch(revision):
            _fail('An exact current preference revision is required.')
    elif revision is not None:
        _fail('This preference kind has no stored revision.')
    try:
        db=_check_local_path(db_path);out=_check_local_path(output_path)
        if out.suffix.lower()!='.json' or out==db or db.parent in out.parents or os.path.lexists(out):
            _fail('Choose a new JSON output outside the database directory.')
        before=_quiescent(db)
        def guard():
            if _quiescent(db)!=before:
                _fail('The selected database changed; no export was published.')
        with closing(_connect(db,'ro')) as c:
            c.execute('BEGIN')
            value=_profile(c,kind,name,revision)
            guard()
            payload=(json.dumps({'format':'transitsense-local-preference-v1','kind':kind,'preference':value},ensure_ascii=True,allow_nan=False,indent=2,sort_keys=True)+'\n').encode('ascii')
            if len(payload)>32768:
                _fail('Saved preference exceeds the supported export size.')
            # Keep the SQLite shared read transaction through publication so
            # a cooperative writer cannot commit a changed preference between
            # verification and publication. The source guard also catches
            # sidecars, replacement and external stat changes.
            _publish_private(out,payload,guard)
            c.rollback()
        return {'status':'exported','kind':kind,'private':True}
    except MemoryControlError:
        raise
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,IndexError,OverflowError):
        _fail('The explicit export was refused or could not be completed.')


def _legacy_schema(conn):
    for table,wanted in _LEGACY_SQL.items():
        if _sql_normalize(_ordinary_table(conn,table))!=_sql_normalize(wanted):
            _fail('Unrecognized legacy schema; nothing was deleted.')
    # A trigger or referencing foreign key could mutate unrelated data. The
    # versioned application schemas have no triggers and no FK to legacy tables.
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' LIMIT 1").fetchone():
        _fail('Database has triggers; nothing was deleted.')
    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        quoted=row[0].replace('"','""')
        for fk in conn.execute(f'PRAGMA foreign_key_list("{quoted}")'):
            if fk[2].casefold() in _LEGACY_SQL:
                _fail('Database has a legacy foreign-key dependency; nothing was deleted.')


def forget_legacy(db_path,name,route_id,*,stop_id=None,no_stop=False,confirm_delete=False):
    """Delete exactly one legacy route preference and same-name legacy summaries."""
    if confirm_delete is not True or type(no_stop) is not bool or (stop_id is None)!=no_stop:
        _fail('Explicit confirmation and exactly one stop scope are required.')
    name=_exact_name(name);route_id=_token(route_id)
    if stop_id is not None:stop_id=_token(stop_id)
    try:
        db=_check_local_path(db_path);before=_quiescent(db)
        with closing(_connect(db,'rw')) as c:
            c.execute('PRAGMA foreign_keys=ON');c.execute('PRAGMA secure_delete=ON')
            c.execute('BEGIN IMMEDIATE')
            with c:
                if _quiescent(db)!=before:
                    _fail('Database changed; nothing was deleted.')
                _legacy_schema(c)
                rows=c.execute('SELECT name,route_id,stop_id FROM journeys WHERE name COLLATE BINARY=? LIMIT 2',(name,)).fetchall()
                if len(rows)!=1 or tuple(rows[0])!=(name,route_id,stop_id):
                    _fail('Exact saved legacy preference did not match; nothing was deleted.')
                a=c.execute('DELETE FROM obs WHERE name COLLATE BINARY=?',(name,)).rowcount
                b=c.execute('DELETE FROM history WHERE name COLLATE BINARY=?',(name,)).rowcount
                n=c.execute('DELETE FROM journeys WHERE name COLLATE BINARY=? AND route_id COLLATE BINARY=? AND stop_id COLLATE BINARY IS ?',(name,route_id,stop_id)).rowcount
                if n!=1 or c.total_changes!=a+b+n or _db_signature(db)[:2]!=before[:2]:
                    _fail('Legacy deletion scope changed; transaction rolled back.')
        return {'status':'deleted','kind':'legacy','preferences_deleted':1}
    except MemoryControlError:
        raise
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,IndexError,OverflowError):
        _fail('The exact legacy deletion was refused or rolled back.')
