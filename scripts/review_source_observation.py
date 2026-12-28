"""Read-only aggregate consistency review of an existing fixed-source sampler report.

python -B -m scripts.review_source_observation --report existing-report.json
This never reruns the live sampler or has access to a source/model credential.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import stat
from transitsense.source_observation_review import ReviewError,review

MAX_BYTES=1024*1024

def _unique(pairs):
    out={}
    for k,v in pairs:
        if k in out:raise ReviewError('duplicate_json_key')
        out[k]=v
    return out

def _constant(_):raise ReviewError('invalid_json_number')

def load(path):
    path=Path(path)
    st=path.lstat()
    if (not stat.S_ISREG(st.st_mode) or getattr(st,'st_file_attributes',0)&0x400
            or st.st_size>MAX_BYTES):
        raise ReviewError('unsafe_or_oversized_report')
    with path.open('rb') as f:raw=f.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES:raise ReviewError('unsafe_or_oversized_report')
    return json.loads(raw.decode('utf-8'),object_pairs_hook=_unique,parse_constant=_constant)

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--report',required=True,type=Path)
    a=p.parse_args(argv)
    try:result=review(load(a.report))
    except ReviewError as exc:result={'status':'failed','failure':str(exc)}
    except (OSError,ValueError,TypeError,RecursionError):result={'status':'failed','failure':'unreadable_or_invalid_report'}
    print(json.dumps(result,sort_keys=True,indent=2,ensure_ascii=True,allow_nan=False))
    return 0 if result['status']=='passed' else 1

if __name__=='__main__':raise SystemExit(main())
