"""Deterministic fictional public-name discovery evaluation, no live query."""
from __future__ import annotations
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from contextlib import closing
import json
import sqlite3
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from transitsense import places, point_catalog, point_discovery, gtfs


def run():
    calls=[]
    def deny(*a,**kw):
        calls.append(True)
        raise AssertionError("No external call")
    names={"Harbour Garden":(17.44,78.44),"Café Museum":(17.45,78.45)}
    features=[{"type":"Feature","properties":{"kind":"place","class":"attraction","name":name},
               "geometry":{"type":"Point","coordinates":[lon,lat]}}
              for name,(lat,lon) in names.items()]
    scenarios=[
        ("literal_preserved","Harbour Garden",None,None),
        ("adjacent_transposition","Harbour Gadr en","Harbour Garden","public_place"),
        ("diacritic","Café Muesum","Café Museum","public_place"),
        ("static_stop_with_orphan_duplicate","Meadwo Station","Meadow Station","indexed_bus_stop"),
        ("exact_id_preserved","Stop-Valid",None,None),
        ("phone_or_address_like","1234 Meadow Staton",None,None),
        ("high_noise","zzzzzzzzzzzzzz",None,None),
        ("short_typo","Habr",None,None),
    ]
    records=[]
    with TemporaryDirectory() as t, closing(sqlite3.connect(":memory:")) as conn, patch("socket.socket.connect",side_effect=deny):
        path=Path(t)/"public.json"
        path.write_text(json.dumps({"type":"FeatureCollection","features":features}),encoding="utf-8")
        conn.executescript(gtfs.SCHEMA)
        conn.executemany("INSERT INTO metadata VALUES (?,?)",[("mode","bus"),("feed_version","fixture-1")])
        conn.executemany("INSERT INTO stops VALUES (?,?,?,?,?,?)",[
            ("Stop-Valid","Meadow Station",17.46,78.46,"private",0),
            ("Stop-Orphan","Meadow Station",17.47,78.47,"private",0)])
        conn.execute("INSERT INTO routes VALUES (?,?,?)",("R","R","R"))
        conn.execute("INSERT INTO trips VALUES (?,?,?,?,?)",("valid","R","s","",0))
        conn.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",[
            ("valid",1,"Stop-Valid",100,110,1,0,0),("orphan",1,"Stop-Orphan",100,110,1,0,0)])
        with patch.object(places,"DATA_PATH",path):
            for label,query,wanted,kind in scenarios:
                base=point_catalog.search(query,bus_conn=conn)
                actual=point_discovery.search(query,bus_conn=conn)
                assert all(actual[k]==base[k] for k in base)
                rows=actual["suggestions"]
                assert len(rows)==(1 if wanted is not None else 0),(label,rows)
                for p in rows:
                    assert p["name"]==wanted and p["entry_type"]==kind
                    assert p["requires_explicit_selection"] is True and p["match_basis"]=="possible_spelling"
                    assert 1<=p["edit_distance"]<=2
                    if kind=="public_place":
                        assert (p["lat"],p["lon"])==names[p["name"]]
                    else:
                        assert p["stop_id"]=="Stop-Valid"
                        assert conn.execute("SELECT name,lat,lon FROM stops WHERE stop_id=?",(p["stop_id"],)).fetchone()==(p["name"],p["lat"],p["lon"])
                    assert "private" not in json.dumps(p)
                records.append({"scenario":label,"literal_count":len(base["candidates"]),
                                "verified_suggestions":len(rows)})
        places._read_catalog.cache_clear()
    assert not calls
    return {"label":"Controlled fictional spelling examples; not geocoding or service evidence",
            "metrics":{"controlled_cases":len(records),"verified_suggestions":sum(r["verified_suggestions"] for r in records),
                       "mismatches":0,"external_provider_requests":0,"model_calls":0,"memory_writes":0},
            "cases":records}


if __name__=="__main__":
    print(json.dumps(run(),sort_keys=True,indent=2))
