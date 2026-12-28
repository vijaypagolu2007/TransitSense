"""Explicit private local export and exact legacy forget commands."""
import argparse
import json
import sys

from transitsense.local_memory_control import MemoryControlError, export_preference, forget_legacy


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',required=True,help='Existing local memory database file; close the app first.')
    sub=p.add_subparsers(dest='action',required=True)
    e=sub.add_parser('export',help='Write one private preference, excluding history, to new JSON.')
    e.add_argument('--kind',choices=['legacy','commute','point','auto'],required=True)
    e.add_argument('--name',required=True);e.add_argument('--revision')
    e.add_argument('--out',required=True);e.add_argument('--confirm-private-export',action='store_true',required=True)
    d=sub.add_parser('forget-legacy',help='Permanently forget exactly one matching legacy preference and its derived rows.')
    d.add_argument('--name',required=True);d.add_argument('--route-id',required=True)
    scope=d.add_mutually_exclusive_group(required=True)
    scope.add_argument('--stop-id');scope.add_argument('--no-stop',action='store_true')
    d.add_argument('--confirm-delete',action='store_true',required=True)
    args=p.parse_args(argv)
    try:
        if args.action=='export':
            result=export_preference(args.db,args.kind,args.name,args.out,revision=args.revision,confirm_private_export=args.confirm_private_export)
        else:
            result=forget_legacy(args.db,args.name,args.route_id,stop_id=args.stop_id,no_stop=args.no_stop,confirm_delete=args.confirm_delete)
    except MemoryControlError as exc:
        print(str(exc),file=sys.stderr);return 1
    print(json.dumps(result,sort_keys=True));return 0


if __name__=='__main__':
    raise SystemExit(main())
