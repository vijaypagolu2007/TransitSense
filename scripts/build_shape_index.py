"""Build one optional shape sidecar without changing the schedule index."""
import argparse
import json
import os
import sys
from pathlib import Path
from zipfile import BadZipFile
from sqlite3 import Error as SQLiteError
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from transitsense.shape_geometry import build_shape_index

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("bus","metro"))
    p.add_argument("--index-dir", default=os.environ.get("TRANSITSENSE_INDEX_DIR", ".transitsense/index"))
    p.add_argument("--shape-dir", default=os.environ.get("TRANSITSENSE_SHAPE_DIR", ".transitsense/shapes"))
    p.add_argument("--zip", dest="archive", help="Optional exact source GTFS archive, SHA-256 must match existing index")
    a=p.parse_args()
    try:
        result=build_shape_index(a.mode,a.index_dir,a.shape_dir,a.archive)
    except (ValueError,OSError,BadZipFile,SQLiteError) as exc:
        p.exit(1,"Shape index not built: "+str(exc)+"\n")
    print(json.dumps(result,indent=2))

if __name__=="__main__":
    main()
