"""Select fixed, private Hyderabad commute checks without loading the planner."""
from datetime import datetime, timedelta

if __package__:
    from .routing_reference import Reference, metres, midnight, pos, require
else:
    from routing_reference import Reference, metres, midnight, pos, require


SEED = 10401
DATES = ("2027-01-11", "2027-01-13", "2027-01-16", "2027-01-17")
WINDOWS = ((7, 10), (11, 14), (16, 19), (19, 22))
# Five of each day and departure band. Keep the slots fixed even if a run fails.
# Each entry selects case kind, day and window. The order is the test order.
PLAN = (
    ("short", 0, 0), ("long", 1, 1), ("dense", 2, 2), ("pin_stop", 3, 3),
    ("walk_change", 1, 0), ("same_change", 2, 1), ("stop_pin", 3, 2), ("two_pins", 0, 3),
    ("nearby", 2, 0), ("walk", 3, 1), ("deadline", 0, 2), ("fringe", 1, 3),
    ("long", 3, 0), ("two_pins", 0, 1), ("short", 1, 2), ("same_change", 2, 3),
    ("dense", 0, 0), ("outside_access", 1, 1), ("walk_change", 2, 2), ("place", 3, 3),
)


def edge_distance(p):
    """Distance to the nearest side of the geographic clip, in metres."""
    return min(metres(p, dict(p, **{axis: edge})) for axis, edges in
               (("lat", (17.2, 17.7)), ("lon", (78.2, 78.7))) for edge in edges)


class CommuteReference(Reference):
    def segment(self, kind, day, window):
        pair = super().segment(kind, day, window)
        if pair and kind == "fringe":
            if min(edge_distance(self.stops[r["stop_id"]]) for r in pair) > 1000:
                return None
        return pair

    def outside_access(self, day, window):
        # An actual mapped node near the SW edge with no bus stop in range.
        # Prove both exclusions geographically. No distance substitutes for a path.
        centre = {"lat": 17.201, "lon": 78.201}
        for _, _, point in sorted(self.nodes(centre, 2000)):
            nearest = min(metres(point, stop) for stop in self.stops.values())
            if nearest <= 1801:
                continue
            dest = min(self.stops.values(), key=lambda p: (metres(p, {"lat": 17.4, "lon": 78.48}),
                                                          p["stop_id"]))
            require(metres(point, dest) > 5001, "Direct walk not excluded")
            at = midnight(day) + timedelta(hours=window[0]+1)
            return dict(payload=dict(origin=point, destination=dest, depart_at=at.isoformat(),
                                     allow_transfer=False), witness={"nearest_stop_m": nearest}, ceiling=None)
        raise ValueError("No suitable geographic negative control")

    def sample(self):
        self.random.seed(SEED)
        self.ids = sorted(self.trips)
        self.stops = dict(sorted(self.stops.items()))
        places = self.placements()
        cases = []
        for index, (kind, day_index, band) in enumerate(PLAN, 1):
            day, window = DATES[day_index], WINDOWS[band]
            case = (self.outside_access(day, window) if kind == "outside_access" else
                    self.case(kind, day_index, places, day=day, window=window))
            case.update(id=f"C{index:02}", kind=kind, split="first" if index <= 10 else "second",
                        service_day=day, window=list(window))
            case["expected"] = self.check_witness(case)
            cases.append(case)
        require(len({(pos(c["payload"]["origin"]), pos(c["payload"]["destination"])) for c in cases})
                == len(cases) == 20, "Repeated commute or missing case")
        return dict(seed=SEED, inputs=self.fingerprints, cases=cases)

    def check_witness(self, case):
        """Re-read occurrence endpoints and independently time each directed walk."""
        query, witness, day = case["payload"], case["witness"], case["service_day"]
        start, end = query["origin"], query["destination"]
        at = datetime.fromisoformat(query["depart_at"])
        require(at.date().isoformat() == day and case["window"][0] <= at.hour < case["window"][1],
                "Departure outside its slot")
        if case["kind"] == "outside_access":
            nearest = min(metres(start, s) for s in self.stops.values())
            require(nearest == witness["nearest_stop_m"] > 1801 and metres(start, end) > 5001
                    and self.snap(start) and self.stops[end["stop_id"]] == end and case["ceiling"] is None,
                    "Unproved coverage boundary")
            return {"outcome": "no_access", "legs": [], "walks": []}

        def walk(a, b, kind, seconds):
            if not seconds:
                require(a == b and "stop_id" in a, "Unverified exact platform")
                return
            limit = {"direct": 5000, "transfer": 600, "access": 1800, "egress": 1800}[kind]
            require(self.path(a, b, limit) == seconds, "Invalid reference walk")
            walks.append(dict(kind=kind, start=a, end=b, seconds=seconds, limit_m=limit))

        legs, walks = [], []
        ready, current = at, start
        if "walk" in witness:
            walk(start, end, "direct", witness["walk"])
            ready += timedelta(seconds=witness["walk"])
        else:
            require(1 <= len(witness["legs"]) <= 1 + int(query["allow_transfer"]), "Invalid reference legs")
            for i, (trip, first, last) in enumerate(witness["legs"]):
                require(self.active(trip, day) and first < last, "Inactive or reversed reference trip")
                times = {s["sequence"]: s for s in self.times(trip)}
                a, b = times[first], times[last]
                origin, dest = self.stops[a["stop_id"]], self.stops[b["stop_id"]]
                require(a["pickup_type"] in (None, 0) and b["drop_off_type"] in (None, 0)
                        and 0 <= a["departure"] <= b["arrival"], "Invalid boarding or alighting")
                seconds = witness["change" if i else "access"]
                walk(current, origin, "transfer" if i else "access", seconds)
                departure = midnight(day) + timedelta(seconds=a["departure"])
                require(ready+timedelta(seconds=seconds + (300 if i else 0)) <= departure,
                        "Missed reference connection")
                current = dest
                ready = midnight(day) + timedelta(seconds=b["arrival"])
                legs.append(dict(board=origin, alight=dest, trip=trip, route=self.trips[trip][0],
                                 sequences=[first, last], depart=departure.isoformat(), arrive=ready.isoformat()))
            walk(current, end, "egress", witness["egress"])
            ready += timedelta(seconds=witness["egress"])
        require((ready-at).total_seconds() == case["ceiling"] and 0 < case["ceiling"] <= 86400,
                "Reference elapsed time")
        return {"outcome": "late" if query.get("arrive_by") else "feasible",
                "legs": legs, "walks": walks, "arrival": ready.isoformat()}
