"""Explicitly build fresh pinned local schedule + shape indexes; never overwrite."""
from __future__ import annotations
import argparse,hashlib,json,os,sqlite3,sys,tempfile
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request,HTTPRedirectHandler,build_opener
from zipfile import BadZipFile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from transitsense import USER_AGENT
from transitsense import gtfs,shape_geometry
PINS={mode:(digest,url) for (mode,digest),url in shape_geometry._PINNED_ARCHIVES.items()}
DEFAULT_OUTPUT=Path('.transitsense/pinned-v14')
class SetupError(ValueError):pass
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise SetupError('Pinned source redirected unexpectedly; use an exact verified local ZIP.')
def verified_archive(mode,local=None,*,opener=None):
    if mode not in PINS:raise SetupError('Unsupported schedule mode.')
    digest,url=PINS[mode]
    try:
        if local is not None:
            local=Path(local).expanduser()
            if not local.is_file() or local.stat().st_size>gtfs.MAX_ZIP:raise SetupError('Supplied '+mode+' ZIP is missing or exceeds the archive size limit.')
            with local.open('rb') as f:raw=f.read(gtfs.MAX_ZIP+1)
        else:
            open_url=opener or build_opener(NoRedirect()).open
            with open_url(Request(url,headers={'User-Agent':USER_AGENT + ' (local pinned setup)'}),timeout=60) as response:
                if response.geturl()!=url:raise SetupError('Pinned source redirected unexpectedly.')
                raw=response.read(gtfs.MAX_ZIP+1)
    except SetupError:raise
    except (OSError,URLError):raise SetupError('Unable to read '+mode+' archive; supply the exact local ZIP or retry the pinned download.') from None
    if not isinstance(raw,bytes) or not raw or len(raw)>gtfs.MAX_ZIP or hashlib.sha256(raw).hexdigest()!=digest:
        raise SetupError(mode+' archive does not match the exact published SHA-256; no index was installed.')
    return raw
def setup(output=DEFAULT_OUTPUT,bus_zip=None,metro_zip=None):
    target=Path(output).expanduser().absolute()
    if target.exists() or target.is_symlink():raise SetupError('Setup output already exists; keep it and choose a new --output folder.')
    target.parent.mkdir(parents=True,exist_ok=True)
    manifest={'setup':'pinned-v14','sources':{},'local_only':True}
    with tempfile.TemporaryDirectory(prefix='.transitsense-build-',dir=target.parent) as work:
        stage=Path(work)/'install';idx=stage/'index';shp=stage/'shapes'
        for mode,local in [('bus',bus_zip),('metro',metro_zip)]:
            raw=verified_archive(mode,local)
            archive=Path(work)/(mode+'.zip');archive.write_bytes(raw);del raw
            report=gtfs.build_index(mode,idx/(mode+'.sqlite3'),archive)
            shapes=shape_geometry.build_shape_index(mode,idx,shp,archive)
            digest,url=PINS[mode]
            if report.get('sha256')!=digest or shapes.get('static_sha256')!=digest:raise SetupError('Internal source check failed; nothing was installed.')
            manifest['sources'][mode]={'sha256':digest,'pinned_url':url,'archive_origin':'verified local ZIP' if local is not None else 'verified pinned download','trips':report.get('trips'),'shapes':shapes.get('shapes'),'shape_trips':shapes.get('shape_trips')}
        (stage/'sources.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
        target.mkdir(exist_ok=False)
        for name in ('index','shapes','sources.json'):os.rename(stage/name,target/name)
    return manifest
def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=DEFAULT_OUTPUT,help='New output folder (must not exist)')
    parser.add_argument('--bus-zip',type=Path,help='Exact matching bus ZIP instead of network')
    parser.add_argument('--metro-zip',type=Path,help='Exact matching metro ZIP instead of network')
    args=parser.parse_args(argv)
    try:result=setup(args.output,args.bus_zip,args.metro_zip)
    except SetupError as exc:parser.exit(1,'Setup failed: '+str(exc)+'\n')
    except (ValueError,OSError,BadZipFile,sqlite3.Error):parser.exit(1,'Setup failed while building local indexes. No existing destination was overwritten; choose a new output folder if needed.\n')
    print(json.dumps(result,indent=2));return 0
if __name__=='__main__':raise SystemExit(main())
