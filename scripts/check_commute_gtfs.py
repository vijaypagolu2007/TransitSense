"""Supplement the frozen comparison with a direct read of the original bus GTFS.

No extraction, network, requests or index creation. Only aggregate counts are
printed. An archive is optional for the comparison, mandatory for this check.
"""
from collections import defaultdict
from contextlib import closing
import csv
from datetime import date, datetime, timedelta
from io import TextIOWrapper
import json
import os
from pathlib import Path
import sqlite3
import sys
from zipfile import ZipFile

if __package__:
    from . import validate_commutes as validation
    from .routing_reference import digest, require, sources
else:
    import validate_commutes as validation
    from routing_reference import digest, require, sources


def rows(archive, name):
    with archive.open(name) as stream, TextIOWrapper(stream, encoding="utf-8-sig", newline="") as text:
        yield from csv.DictReader(text)


def select(archive, table, key, wanted):
    records = {}
    for row in rows(archive, table):
        ident = row[key]
        if ident in wanted:
            require(ident not in records, "Duplicate selected source record")
            records[ident] = row
    require(records.keys() == wanted, "Missing selected source record")
    return records


def event(day, value):
    hour, minute, second = map(int, value.split(":"))
    require(hour >= 0 and 0 <= minute < 60 and 0 <= second < 60, "Invalid service clock")
    zero = datetime.fromisoformat(day + "T00:00:00+05:30")
    return zero + timedelta(hours=hour, minutes=minute, seconds=second)


def active(day, service, calendar, exceptions):
    current = date.fromisoformat(day)
    key = current.strftime("%Y%m%d")
    if (service, key) in exceptions:
        return exceptions[service, key] == "1"
    row = calendar.get(service)
    field = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")[current.weekday()]
    return bool(row and row["start_date"] <= key <= row["end_date"] and row[field] == "1")


def check_leg(leg, trip, sequence, calendar, exceptions):
    day = leg["service_date"]
    require(trip["route_id"] == leg["route_id"] and active(day, trip["service_id"], calendar, exceptions),
            "Route or service mismatch in source GTFS")
    if "direction_id" in leg:
        direction = int(trip["direction_id"]) if trip.get("direction_id") else None
        require(direction == leg["direction_id"], "Direction mismatch in source GTFS")
    start, end = leg["from_sequence"], leg["to_sequence"]
    a, b = sequence[start], sequence[end]
    require(start < end and (a["stop_id"], b["stop_id"]) == (leg["from_stop_id"], leg["to_stop_id"])
            and not int(a.get("pickup_type") or 0) and not int(b.get("drop_off_type") or 0),
            "Stop occurrence or permission mismatch in source GTFS")
    depart, arrive = event(day, a["departure_time"]), event(day, b["arrival_time"])
    require(datetime.fromisoformat(leg["departure"]) == depart <= arrive == datetime.fromisoformat(leg["arrival"]),
            "Time mismatch in source GTFS")
    approximate = any(row.get("timepoint") == "0" for row in (a, b))
    if "timing_basis" in leg:
        require(leg["timing_basis"] == ("schedule_approximate" if approximate else "schedule"),
                "Timing precision mismatch in source GTFS")
    return approximate


def requests(manifest, cases):
    groups = {"reference": []}
    for case in cases:
        for leg in case["expected"]["legs"]:
            groups["reference"].append(dict(
                service_date=case["service_day"], route_id=leg["route"], trip_id=leg["trip"],
                from_sequence=leg["sequences"][0], to_sequence=leg["sequences"][1],
                from_stop_id=leg["board"]["stop_id"], to_stop_id=leg["alight"]["stop_id"],
                departure=leg["depart"], arrival=leg["arrive"]))
    for label in validation.VERSIONS:
        replies = validation.load_rows(label, manifest, cases)
        groups[label] = [leg for row in replies for j in row["result"].get("journeys", []) for leg in j["legs"]]
    return groups


def verify(archive, groups, db):
    names = archive.namelist()
    require(len(set(names)) == len(names) and not {"frequencies.txt", "transfers.txt"}.intersection(names),
            "Use the matching fixed schedule without explicit transfers")
    wanted = {leg["trip_id"] for group in groups.values() for leg in group}
    require(bool(wanted), "No reference service")
    trips = select(archive, "trips.txt", "trip_id", wanted)
    routes = select(archive, "routes.txt", "route_id", {trip["route_id"] for trip in trips.values()})
    require(all(row.get("route_type") == "3" for row in routes.values()), "Expected a bus feed")
    calendar, exceptions = {}, {}
    if "calendar.txt" in names:
        for row in rows(archive, "calendar.txt"):
            require(row["service_id"] not in calendar, "Duplicate calendar")
            calendar[row["service_id"]] = row
    if "calendar_dates.txt" in names:
        for row in rows(archive, "calendar_dates.txt"):
            key = row["service_id"], row["date"]
            require(key not in exceptions, "Conflicting service exception")
            exceptions[key] = row["exception_type"]
    occurrences = defaultdict(dict)
    for row in rows(archive, "stop_times.txt"):
        if row["trip_id"] in wanted:
            sequence, number = occurrences[row["trip_id"]], int(row["stop_sequence"])
            require(number not in sequence, "Duplicate stop sequence")
            sequence[number] = row
    points = {leg[side] for group in groups.values() for leg in group for side in ("from_stop_id", "to_stop_id")}
    stops = select(archive, "stops.txt", "stop_id", points)
    for sid, stop in stops.items():
        xy = db.execute("SELECT lat,lon FROM stops WHERE stop_id=?", (sid,)).fetchone()
        require(xy == (float(stop["stop_lat"]), float(stop["stop_lon"]))
                and int(stop.get("location_type") or 0) == 0, "Source stop coordinate or type mismatch")
    output = {"distinct_trips": len(wanted), "distinct_platforms": len(points)}
    for label, group in groups.items():
        approximate = sum(check_leg(leg, trips[leg["trip_id"]], occurrences[leg["trip_id"]],
                                    calendar, exceptions) for leg in group)
        output[label] = dict(legs=len(group), approximate=approximate)
    return output


def main():
    sys.addaudithook(validation.check.block_network)
    manifest, sample = validation.locked()
    groups = requests(manifest, sample["cases"])
    archive = Path(os.environ["TRANSITSENSE_VALIDATION_GTFS"])
    bus = sources()[0]
    with closing(sqlite3.connect(bus.as_uri()+"?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        expected = db.execute("SELECT value FROM metadata WHERE key='sha256'").fetchone()[0]
        require(digest(archive) == expected, "Archive does not match the indexed GTFS")
        with ZipFile(archive) as z:
            result = verify(z, groups, db)
    require(digest(archive) == expected and validation.fingerprints() == sample["inputs"],
            "Source changed during check")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
