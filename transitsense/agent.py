"""Bounded read-only agent over the deterministic TransitSense tools.

The model selects tool calls and evidence-backed journey IDs only. The answer
is rendered from local indexed facts and checked live evidence, never from
model-generated claims. Model-native message content stays internal.
"""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta, time
from pathlib import Path
import math
import re
import sqlite3
import unicodedata

from . import commutes, gtfs, routing

MODES = ("bus", "metro")
MAX_STEPS = 6
MAX_QUESTION = 4000
MAX_STRING = 300
CLARIFICATIONS = {
    "ambiguous_stop": "Please choose the exact stop ID from the candidates below.",
    "missing_stop": "Please specify the origin and destination stops.",
    "missing_commute": "Please provide the name of a saved commute or use the explicit save-commute command first.",
    "missing_time": "Please provide a departure time (including the date if not today).",
    "unsupported_request": "That request is outside the supported Hyderabad bus/metro, static routing and live-observation scope.",
    "ambiguous_mode": "Please specify bus or metro; bus-to-metro journeys are not supported.",
}


class InvalidAction(ValueError):
    """A malformed or unauthorized tool call; no external action is taken."""


def _clock_now(clock):
    value = datetime.now(routing.IST) if clock is None else clock()
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            raise ValueError("Clock must return an aware datetime")
        return value.astimezone(routing.IST)
    if type(value) in (int, float) and math.isfinite(value):
        return datetime.fromtimestamp(value, routing.IST)
    raise ValueError("Clock must return an aware datetime or Unix timestamp")


def _declarations(now):
    text = {"type": "string"}
    mode = {"type": "string", "enum": list(MODES)}
    def declaration(name, description, properties, required):
        return {"name": name, "description": description, "parametersJsonSchema": {
            "type": "object", "properties": properties, "required": required, "additionalProperties": False}}
    return [
        declaration("get_commute", "Read explicitly saved local commute preferences by name. "
                    "This does not write memory or retrieve current arrivals.",
                    {"name": text}, ["name"]),
        declaration("search_stops", "Retrieve exact static stop IDs by mode and literal user-provided name/ID (or a previously authorized saved ID). Do not expand or guess aliases. "
                    "Do not choose among ambiguous candidates; ask the user for an exact ID. "
                    "Never infer a bus-to-metro connection.",
                    {"mode": mode, "query": text}, ["mode", "query"]),
        declaration("plan_journey", "Find indexed schedule/headway journeys, not a live ETA. "
                    "Only IDs previously authorized by search_stops or get_commute may be used. "
                    f"Current India local date/time is {now.isoformat()}; interpret today/tomorrow "
                    "relative to this anchor. Use saved wall-clock preferences unless the user explicitly overrides them. "
                    "Use ISO-8601 datetime with an offset, or 'now' for a requested current departure. "
                    "Arrival deadline is optional and means schedule-based comparison only.",
                    {"mode": mode, "origin_id": text, "destination_id": text,
                     "depart_at": text, "max_transfers": {"type": "integer", "enum": [0, 1]},
                     "arrive_by": text}, ["mode", "origin_id", "destination_id", "depart_at"]),
        declaration("check_live", "Check independent fresh live observations for a returned journey ID. "
                    "A current route observation does not confirm the planned trip, ETA, or absence of disruptions.",
                    {"journey_id": text}, ["journey_id"]),
        declaration("finish", "Select previously returned journey IDs for the deterministic answer, "
                    "or request clarification without inventing claims. "
                    "Use an empty list if no route was found.",
                    {"journey_ids": {"type": "array", "items": text},
                     "clarification": {"type": "string", "enum": list(CLARIFICATIONS)}},
                    ["journey_ids"]),
    ]


def _normalize(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _token_mentioned(token, question):
    # Exact case-sensitive IDs; avoid matches within a different identifier.
    return bool(re.search(r"(?<![A-Za-z0-9_.:/-])" + re.escape(token) +
                          r"(?![A-Za-z0-9_.:/-])", question))


def _phrase_mentioned(phrase, text):
    return bool(re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text))


def _mode_intent(question):
    text = _normalize(question)
    modes = set(re.findall(
        r"^(?:please\s+)?(?:(?:plan|find|show|get)\s+(?:me\s+)?(?:a\s+|the\s+)?)?(?:direct\s+)?(bus|metro)\b"
        r"|\b(?:by|take|ride|using|on|plan|which|what)\s+(?:the\s+|a\s+)?(bus|metro)\b",
        text))
    return {item for pair in modes for item in pair if item}


def _stop_spans(question):
    # Stop role extraction only for an explicit route phrase. An unparsed
    # free-form request remains a displayed interpretation, not a guarantee.
    prefix = r"(?:\bfrom\s+|^\s*(?:plan\s+)?(?:bus|metro)\s+)"
    marker = r"(?=\s+(?:at|depart(?:ing|ure)?|leave|arrive|today|tomorrow|now|by|with|without|direct|no\s+transfers?)\b|[?!]|$)"
    matched = re.search(prefix + r"(.+?)\s+to\s+(.+?)" + marker, question, re.I)
    if not matched:
        return None
    return tuple(_normalize(part.strip(" .,?!")) for part in matched.groups())


def _clock_request(text, anchor, *, deadline=False, base_date=None):
    # Handle explicit ISO timestamp/24-hour clock/AM-PM phrases. No invented
    # date resolution for uncommon human time expressions.
    if deadline:
        match = re.search(r"\b(?:arrive(?:\s+by)?|arrival(?:\s+by)?|deadline|by(?=\s+\d))\s+(.+)$", text, re.I)
        if not match:
            return None
        text = match.group(1)
    else:
        text = re.split(r"\b(?:arrive\s+by|arrival\s+by|deadline)\b", text, maxsplit=1, flags=re.I)[0]
    iso = re.search(r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})", text, re.I)
    if iso:
        return _parse_instant(iso.group(), anchor)
    if not deadline:
        match = re.search(r"\b(?:at|depart(?:ure)?(?:\s+at)?|leave(?:\s+at)?)\s+"
                          r"([0-9]{1,2})(?::([0-9]{2}))?\s*(am|pm)?\b", text, re.I)
    else:
        match = re.search(r"^\s*(?:at\s+)?([0-9]{1,2})(?::([0-9]{2}))?\s*(am|pm)?\b", text, re.I)
    if not match:
        return None
    h, m, suffix = int(match[1]), int(match[2] or 0), match[3]
    if suffix:
        if not 1 <= h <= 12:
            raise InvalidAction("Invalid explicit user time")
        h = h % 12 + (12 if suffix.casefold() == "pm" else 0)
    elif match[2] is None:
        # "at 7" has no clear morning/evening or 24-hour clock meaning.
        return "ambiguous"
    if not 0 <= h <= 23 or not 0 <= m <= 59:
        raise InvalidAction("Invalid explicit user time")
    date = base_date or anchor.date()
    explicit_date = re.search(r"\b\d{4}-\d{2}-\d{2}\b", text)
    if explicit_date:
        date = datetime.fromisoformat(explicit_date.group()).date()
    elif re.search(r"\btomorrow\b", text, re.I):
        date = anchor.date() + timedelta(days=1)
    elif re.search(r"\btoday\b", text, re.I):
        date = anchor.date()
    return datetime.combine(date, time(h, m), routing.IST)


def _bounded_text(value, limit=MAX_STRING):
    return (isinstance(value, str) and 0 < len(value) <= limit and value.strip() and
            not any(unicodedata.category(c).startswith("C") for c in value))


def _validate(name, args):
    fields = {
        "get_commute": ({"name"}, set()),
        "search_stops": ({"mode", "query"}, set()),
        "plan_journey": ({"mode", "origin_id", "destination_id", "depart_at"},
                         {"max_transfers", "arrive_by"}),
        "check_live": ({"journey_id"}, set()),
        "finish": ({"journey_ids"}, {"clarification"}),
    }
    if not isinstance(name, str) or name not in fields or not isinstance(args, dict):
        raise InvalidAction("Unknown or malformed tool call")
    required, optional = fields[name]
    if not required <= args.keys() or set(args) - required - optional:
        raise InvalidAction("Tool arguments do not match its schema")
    for field, value in args.items():
        if field == "journey_ids":
            if (not isinstance(value, list) or len(value) > 5 or
                    any(not _bounded_text(x, 40) for x in value)):
                raise InvalidAction("Invalid journey IDs")
            if len(value) != len(set(value)):
                raise InvalidAction("Duplicate journey IDs")
        elif field == "max_transfers":
            if type(value) is not int or value not in (0, 1):
                raise InvalidAction("Invalid transfer limit")
        elif not _bounded_text(value):
            raise InvalidAction("Invalid tool argument")
    if "mode" in args and args["mode"] not in MODES:
        raise InvalidAction("Mode must be bus or metro")
    if "clarification" in args and args["clarification"] not in CLARIFICATIONS:
        raise InvalidAction("Invalid clarification category")
    if "clarification" in args and args.get("journey_ids"):
        raise InvalidAction("Clarification cannot assert a selected itinerary")


def _parse_instant(value, now, allow_now=False):
    if allow_now and value == "now":
        return now
    try:
        instant = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        raise InvalidAction("Use a dated ISO-8601 timestamp with timezone offset") from None
    if instant.utcoffset() is None:
        raise InvalidAction("Timestamp must include timezone offset")
    return instant.astimezone(routing.IST)


def _saved_deadline(value, depart, saved_depart_time=None):
    wall = time.fromisoformat(value)
    deadline = datetime.combine(depart.date(), wall, routing.IST)
    # Only a saved explicitly overnight preference allows rollover. A daytime
    # deadline is not silently moved to tomorrow after a late departure.
    if saved_depart_time is not None and wall < time.fromisoformat(saved_depart_time):
        deadline += timedelta(days=1)
    return deadline


def _explicit_clock(question, instant):
    # Permit an override when the user actually wrote the resolved clock time.
    clock24 = instant.strftime("%H:%M")
    h12 = instant.hour % 12 or 12
    suffix = "am" if instant.hour < 12 else "pm"
    normalized = question.casefold()
    if re.search(r"(?<![0-9])" + re.escape(clock24.lstrip("0")) + r"(?![0-9])", normalized):
        return True
    if re.search(r"(?<![0-9])" + re.escape(clock24) + r"(?![0-9])", normalized):
        return True
    minute = f":{instant.minute:02d}" if instant.minute else r"(?::00)?"
    return bool(re.search(r"(?<![0-9])" + str(h12) + minute + r"\s*" + suffix + r"\b", normalized))


def _deadline_result(journey, deadline):
    if deadline is None:
        return None
    leg = journey["legs"][-1]
    value = leg.get("arrival") or (leg.get("arrival_window") or [None])[-1]
    if value is None:
        status = "unknown"
    else:
        arrival = datetime.fromisoformat(value)
        status = "estimated_within_deadline" if arrival <= deadline else "estimated_after_deadline"
    return {"arrive_by": deadline.isoformat(), "status": status,
            "note": "Schedule/headway comparison only, not guaranteed arrival."}


def _safe_metadata(value):
    fields = ("mode", "source", "feed_version", "sha256", "built_at", "coverage")
    out = {k: v for k, v in value.items() if k in fields and
           isinstance(v, (str, int, float, bool))}
    if "source" in out:
        source = str(out["source"])
        if not source.startswith(("https://", "http://")):
            out["source"] = "Local GTFS index"
    return out


# Deliberately allow only derived live fields. Raw positions, vehicle IDs,
# trip-update records, notice bodies and provider payloads are never forwarded.
_LIVE_FIELDS = {
    "status", "mode", "checked_at", "observed_at", "timestamp", "feed_timestamp",
    "source_timestamp", "upstream_timestamp", "source_checked_at", "fresh",
    "sources", "source", "source_details", "source_status", "static_version",
    "static_sha256", "static_feed_version", "feed_version", "version",
    "feed_version_matches", "version_matches", "sha256", "age_seconds",
    "legs", "leg", "leg_index", "route_id", "from_stop_id", "to_stop_id",
    "stop_id", "matched_buses", "observed_buses", "matching_buses",
    "count", "route_observed", "alert_count", "advisory_count", "alerts_count",
    "live_status", "arrival_status", "scope", "note", "reason",
    "status_reason", "upstream_fresh", "source_fresh", "generated_at",
    "attribution", "type", "url", "health", "positions", "advisories",
    "matched_bus_count", "match_scope", "feed_age_seconds", "last_checked_at",
    "provider", "endpoint", "error", "details", "available", "valid",
    "limitation", "static_sha256", "board_prediction", "alight_prediction",
    "board_status", "alight_status", "matching_advisories", "unresolved_advisories",
    "minimum_evidence_timestamp",
    "effect_counts", "vehicle_positions", "trip_updates", "service_alerts",
    "upstream", "timestamps", "ages_seconds", "NO_SERVICE", "REDUCED_SERVICE",
    "SIGNIFICANT_DELAYS", "DETOUR", "ADDITIONAL_SERVICE", "MODIFIED_SERVICE",
    "OTHER_EFFECT", "UNKNOWN_EFFECT", "STOP_MOVED", "NO_EFFECT", "ACCESSIBILITY_ISSUE",
}


def _safe_live(value, depth=0):
    if depth > 5:
        return None
    if isinstance(value, dict):
        return {k: _safe_live(v, depth + 1) for k, v in value.items()
                if isinstance(k, str) and k in _LIVE_FIELDS}
    if isinstance(value, (list, tuple)):
        return [_safe_live(v, depth + 1) for v in value[:12]]
    if isinstance(value, str):
        # Controlled status/notes produced by the local evidence adapter only.
        return value[:500]
    if type(value) in (int, float, bool) and (type(value) is not float or math.isfinite(value)):
        return value
    return None


def _enrich(conn, journey):
    for leg in journey["legs"]:
        route = conn.execute("SELECT short_name,long_name FROM routes WHERE route_id=?",
                             (leg["route_id"],)).fetchone()
        if route:
            leg["route_number"], leg["route_name"] = route[0], route[1]
        for side in ("from", "to"):
            stop = conn.execute("SELECT name FROM stops WHERE stop_id=?",
                                (leg[side + "_stop_id"],)).fetchone()
            if stop:
                leg[side + "_stop_name"] = stop[0]
    journey["evidence"] = _safe_metadata(journey.get("evidence", {}))
    return journey


def _render(selected, plans, live_results):
    lines = ["Static schedule/headway plans only; these are not live ETAs or guaranteed service."]
    for jid in selected:
        plan = plans[jid]
        journey = plan["journey"]
        lines.append(f"{jid} [{plan['evidence_id']}] ({journey['transfers']} transfer(s)):")
        lines.append(f"Interpreted departure request: {plan['depart_at']}; maximum transfers {plan['max_transfers']}.")
        for leg in journey["legs"]:
            origin = leg.get("from_stop_name", leg["from_stop_id"])
            destination = leg.get("to_stop_name", leg["to_stop_id"])
            route = leg.get("route_number") or leg.get("route_name") or leg["route_id"]
            basis = leg["timing_basis"]
            if basis == "frequency_estimated":
                dep = " to ".join(leg["departure_window"])
                arr = " to ".join(leg["arrival_window"])
                timing = f"estimated departure window {dep}; estimated arrival window {arr}"
            else:
                timing = f"{basis.replace('_', ' ')} departure {leg['departure']}, arrival {leg['arrival']}"
            lines.append(f"- {origin} ({leg['from_stop_id']}) → {destination} "
                         f"({leg['to_stop_id']}) on {route} [{leg['route_id']}]: {timing}.")
        if journey.get("transfer"):
            tr = journey["transfer"]
            lines.append(f"Transfer minimum {tr['min_transfer_seconds']} seconds "
                         f"({tr['basis'].replace('_', ' ')}). " +
                         ("Assumed buffer, not an operator-verified connection."
                          if "assumed" in tr["basis"] else "Published transfer rule; not a guarantee."))
        deadline = journey.get("deadline")
        if deadline:
            lines.append(f"Arrival deadline {deadline['arrive_by']}: "
                         f"{deadline['status'].replace('_', ' ')}. Not guaranteed.")
        # Only the evidence adapter may interpret feed freshness and say what
        # route/leg was observed. Keep this separate from the static plan.
        if jid in live_results:
            live = live_results[jid]
            data = live["data"]
            lines.append(f"Independent live evidence [{live['id']}]: "
                         f"{str(data.get('status', 'unknown')).replace('_', ' ')}.")
            if data.get("checked_at") is not None:
                checked = data["checked_at"]
                try:
                    checked = datetime.fromtimestamp(checked, routing.IST).isoformat() if type(checked) is int else checked
                except (OSError, OverflowError, ValueError):
                    checked = "unknown"
                lines.append(f"Live evidence checked at {checked}.")
            for leg in data.get("legs") or []:
                if not isinstance(leg, dict):
                    continue
                label = leg.get("route_id", "leg")
                status = str(leg.get("status", leg.get("live_status", "unknown"))).replace("_", " ")
                count = leg.get("matched_buses", leg.get("matched_bus_count"))
                count_text = f"; {count} matched route observation(s)" if type(count) is int else ""
                lines.append(f"- {label}: {status}{count_text}.")
                if leg.get("status") in {"provider_cancellation_reported", "provider_stop_skipped_reported"}:
                    lines.append("  Provider reports a cancellation or skipped stop. Do not rely on this static itinerary.")
                for key, what in (("board_prediction", "boarding departure"),
                                  ("alight_prediction", "destination arrival")):
                    estimate = leg.get(key)
                    if type(estimate) is int:
                        try:
                            stamp = datetime.fromtimestamp(estimate, routing.IST).isoformat()
                            lines.append(f"  Provider-estimated {what}: {stamp}; not guaranteed.")
                        except (ValueError, OverflowError, OSError):
                            pass
                if type(leg.get("matching_advisories")) is int:
                    lines.append(f"  Matching advisories observed: {leg['matching_advisories']}.")
            lines.append("An observation does not confirm this planned trip; unknown or absent notices "
                         "do not prove normal operation.")
        else:
            lines.append("Live status unknown: no independent current observation was retrieved.")
    return "\n".join(lines)


def run_agent(question, *, model, index_dir, memory_db, clock=None, live=None, max_steps=6):
    """Execute at most six explicitly allowed model-selected read-only calls.

    A model adapter implements next_action(question, declarations, history).
    The model never receives a general-purpose tool. Model-native history is
    retained solely for its next call, not returned or persisted.
    """
    evidence, trace, history = [], [], []
    authorized = set()
    authorizing_queries = {}
    saved = []
    plans = {}
    live_results = {}
    searches = []
    saw_no_route = False

    def response(status, answer):
        return {"status": status, "answer": answer, "evidence": evidence, "trace": trace}

    def partial(status, note):
        if plans:
            note += "\nPartial result (first retrieved journey):\n" + _render(
                [next(iter(plans))], plans, live_results)
        return response(status, note)

    if (not isinstance(question, str) or not question.strip() or
            len(question) > MAX_QUESTION or type(max_steps) is not int or not 1 <= max_steps <= MAX_STEPS):
        return response("invalid_action", "Provide a bounded nonempty question and a tool budget of one to six steps.")
    try:
        now = _clock_now(clock)
    except (ValueError, TypeError, OverflowError, OSError):
        return response("invalid_action", "Invalid time reference.")
    declarations = _declarations(now)
    question_text = question.casefold()
    normalized_question = _normalize(question)
    requested_modes = _mode_intent(question)
    roles = _stop_spans(question)
    no_live = bool(re.search(
        r"\b(?:no|without)\s+(?:any\s+)?(?:live|real[- ]time)\b|"
        r"\b(?:do not|don't)\s+(?:use|check|fetch)\s+(?:any\s+)?(?:live|real[- ]time)\b|"
        r"\bschedule[- ]only\b", question_text))
    explicit_live = not no_live and bool(re.search(r"\blive\b|\breal[- ]time\b", question_text))
    if len(requested_modes) > 1:
        return response("clarification_needed", CLARIFICATIONS["ambiguous_mode"])

    def index(mode):
        return gtfs.open_index(Path(index_dir) / (mode + ".sqlite3"))

    def note_result(step, name, args, data, raw):
        eid = f"E{len(evidence)+1}"
        data["evidence_id"] = eid
        record = {"id": eid, "kind": name, "data": data}
        evidence.append(record)
        trace.append({"step": step, "name": name, "status": data.get("status", "unknown"),
                      "evidence_ids": [eid]})
        history.append({"name": name, "args": args, "result": data, "raw_content": raw})
        return record

    for step in range(1, max_steps + 1):
        try:
            action = model.next_action(question, deepcopy(declarations), deepcopy(history))
        except Exception:
            return partial("unavailable", "The configured model could not continue. No model-generated facts were used.")
        if not isinstance(action, dict):
            trace.append({"step": step, "name": "invalid", "status": "invalid_action", "evidence_ids": []})
            return partial("invalid_action", "The model returned an invalid tool action.")
        name, args = action.get("name"), action.get("args")
        raw = action.get("raw_content")
        try:
            _validate(name, args)
            if name == "finish":
                ids = args["journey_ids"]
                if any(jid not in plans for jid in ids):
                    raise InvalidAction("The model selected a journey not returned by a tool")
                clarification = args.get("clarification")
                trace.append({"step": step, "name": name, "status": "ok",
                              "evidence_ids": [plans[jid]["evidence_id"] for jid in ids]})
                if clarification:
                    answer = CLARIFICATIONS[clarification]
                    if clarification == "ambiguous_stop":
                        for result in searches:
                            if result.get("status") == "ambiguous":
                                answer += "\n" + "\n".join(
                                    f"- {x['name']} ({x['stop_id']}) — {result['mode']}"
                                    for x in result["candidates"])
                    return response("clarification_needed", answer)
                if ids:
                    missing_live = explicit_live and any(
                        jid not in live_results or str(live_results[jid]["data"].get("status", "unknown")).startswith(
                            ("unknown", "invalid", "stale", "source_version_mismatch", "malformed"))
                        for jid in ids)
                    answer = _render(ids, plans, live_results)
                    if missing_live:
                        answer = "Live evidence unavailable or not retrieved for a requested journey; partial static result.\n" + answer
                    return response("partial" if missing_live else "ok", answer)
                if saw_no_route and not plans:
                    return response("no_route", "No timed itinerary meeting the requested constraints was verified in the selected static feed. "
                                    "This is not proof that no current service exists.")
                # No successful retrieval means no journey can be presented.
                trace.pop()
                raise InvalidAction("Finish requires retrieved journeys or a clarification")

            if name == "get_commute":
                name_token = args["name"].strip()
                if not _phrase_mentioned(_normalize(name_token), normalized_question):
                    trace.append({"step": step, "name": name, "status": "clarification_needed",
                                  "evidence_ids": []})
                    return response("clarification_needed", CLARIFICATIONS["missing_commute"])
                commute = commutes.get_commute(memory_db, name_token)
                if commute is None:
                    data = {"status": "not_found", "commute": None}
                else:
                    # These IDs were explicitly saved by the user; the planner
                    # rechecks their existence in its current selected index.
                    mode = commute["mode"]
                    if mode not in MODES or (requested_modes and mode not in requested_modes):
                        raise InvalidAction("Saved commute mode conflicts with the requested mode")
                    saved.append(commute)
                    authorized.add((mode, commute["origin_id"]))
                    authorized.add((mode, commute["destination_id"]))
                    for sid in (commute["origin_id"], commute["destination_id"]):
                        authorizing_queries.setdefault((mode, sid), set()).add(_normalize(sid))
                    data = {"status": "ok", "commute": dict(commute),
                            "time_anchor": now.isoformat()}
                    old = commutes.get_commute_observation(memory_db, name_token)
                    if old is not None:
                        data["historical_observation"] = old
                        data["historical_observation_note"] = "Past saved aggregate only; never proof of current conditions."
                note_result(step, name, args, data, raw)
                continue

            if name == "search_stops":
                mode, query = args["mode"], args["query"].strip()
                if requested_modes and mode not in requested_modes:
                    raise InvalidAction("Stop lookup mode conflicts with the requested mode")
                if not _phrase_mentioned(_normalize(query), normalized_question) and (mode, query) not in authorized:
                    raise InvalidAction("Stop lookup was not grounded in the user question or saved commute")
                with closing(index(mode)) as conn:
                    rows = gtfs.search_stops(conn, query, 10)
                candidates = [{k: row.get(k) for k in
                               ("stop_id", "name", "parent_station", "location_type")} for row in rows]
                exact_id = [x for x in candidates if x["stop_id"] == query]
                exact_name = [x for x in candidates if _normalize(x["name"]) == _normalize(query)]
                choices = exact_id or exact_name or candidates
                # Exact-ID lookup cannot launder a prior ambiguity. The ID must
                # be explicitly in the user question or previously authorized.
                if exact_id:
                    eligible = [x for x in exact_id if
                                _token_mentioned(x["stop_id"], question) or
                                (mode, x["stop_id"]) in authorized or
                                (len(exact_name) == 1 and exact_name[0]["stop_id"] == x["stop_id"]
                                 and _phrase_mentioned(_normalize(query), normalized_question))]
                elif len(choices) == 1:
                    eligible = choices
                else:
                    eligible = [x for x in choices if _token_mentioned(x["stop_id"], question)]
                    # A single physical station parent handles both platforms
                    # deterministically; this is not a guess at a platform.
                    parents = [x for x in choices if x["location_type"] == 1]
                    if not eligible and len(parents) == 1 and all(
                            x["stop_id"] == parents[0]["stop_id"] or
                            x["parent_station"] == parents[0]["stop_id"] for x in choices):
                        eligible = parents
                # An earlier ambiguous result can't be laundered through a
                # unique fuzzy substring query. User must identify a candidate.
                if len(eligible) == 1 and any(
                        previous["mode"] == mode and previous["status"] == "ambiguous" and
                        eligible[0]["stop_id"] in {x["stop_id"] for x in previous["candidates"]}
                        for previous in searches) and (mode, eligible[0]["stop_id"]) not in authorized and not _token_mentioned(
                            eligible[0]["stop_id"], question):
                    eligible = []
                if len(eligible) == 1:
                    resolved = eligible[0]["stop_id"]
                    authorized.add((mode, resolved))
                    authorizing_queries.setdefault((mode, resolved), set()).update(
                        (_normalize(query), _normalize(resolved)))
                    status = "ok"
                elif not choices:
                    resolved, status = None, "not_found"
                else:
                    resolved, status = None, "ambiguous"
                data = {"status": status, "mode": mode, "query": query,
                        "candidates": candidates, "resolved_id": resolved}
                searches.append(data)
                note_result(step, name, args, data, raw)
                continue

            if name == "plan_journey":
                mode = args["mode"]
                if requested_modes and mode not in requested_modes:
                    raise InvalidAction("Plan mode conflicts with the requested mode")
                origin, destination = args["origin_id"], args["destination_id"]
                if ((mode, origin) not in authorized or (mode, destination) not in authorized
                        or origin == destination):
                    raise InvalidAction("Origin and destination must be distinct source-authorized exact IDs")
                if roles and any(not any(_phrase_mentioned(query, span)
                                         for query in authorizing_queries.get((mode, sid), ()))
                                 for sid, span in zip((origin, destination), roles)):
                    raise InvalidAction("The selected direction does not match the explicit origin/destination")
                depart = _parse_instant(args["depart_at"], now, allow_now=True)
                requested_depart = _clock_request(question, now)
                if requested_depart == "ambiguous":
                    trace.append({"step": step, "name": name, "status": "clarification_needed", "evidence_ids": []})
                    return response("clarification_needed", CLARIFICATIONS["missing_time"])
                if requested_depart is not None and depart != requested_depart:
                    raise InvalidAction("Departure time conflicts with the explicit user request")
                departure_text = re.split(r"\b(?:arrive\s+by|arrival\s+by|deadline)\b", question_text, maxsplit=1)[0]
                if "tomorrow" in departure_text and depart.date() != now.date() + timedelta(days=1):
                    raise InvalidAction("Departure date conflicts with tomorrow in the user request")
                if ("today" in departure_text and "tomorrow" not in departure_text and
                        depart.date() != now.date()):
                    raise InvalidAction("Departure date conflicts with today in the user request")
                if requested_depart is None and re.search(r"\b(?:now|next|current)\b", departure_text):
                    if abs((depart - now).total_seconds()) > 60:
                        raise InvalidAction("Current departure must match the trusted local time anchor")
                    depart = now
                matching = next((c for c in reversed(saved) if
                                 (c["mode"], c["origin_id"], c["destination_id"]) ==
                                 (mode, origin, destination)), None)
                # Saved OD is directional; reading a profile alone must not
                # grant a reversed or arbitrarily reassembled itinerary.
                if not roles and saved and not matching and (
                        (mode, origin) in {(c["mode"], c["destination_id"]) for c in saved} or
                        (mode, destination) in {(c["mode"], c["origin_id"]) for c in saved}):
                    raise InvalidAction("Journey direction differs from the named saved commute")
                limit = args.get("max_transfers", matching["max_transfers"] if matching else 1)
                if re.search(r"\b(?:no|zero|0|without)\s+(?:any\s+)?transfers?\b|\bdirect\s+(?:route|trip|journey|bus|train)\b|\bdirect\s+only\b|\bdirect\s+from\b", question_text):
                    limit = 0
                if "arrive_by" in args:
                    value = args["arrive_by"]
                    if re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
                        deadline = datetime.combine(depart.date(), time.fromisoformat(value), routing.IST)
                    else:
                        deadline = _parse_instant(value, now)
                else:
                    deadline = None
                requested_deadline = _clock_request(question, now, deadline=True, base_date=depart.date())
                if requested_deadline == "ambiguous":
                    trace.append({"step": step, "name": name, "status": "clarification_needed", "evidence_ids": []})
                    return response("clarification_needed", "Please specify an unambiguous arrival deadline.")
                if requested_deadline is not None:
                    if deadline is not None and deadline != requested_deadline:
                        raise InvalidAction("Arrival deadline conflicts with the explicit user request")
                    deadline = requested_deadline
                if (not matching and requested_depart is None and
                        not re.search(r"\b(?:now|current|next)\b", departure_text)):
                    trace.append({"step": step, "name": name, "status": "clarification_needed", "evidence_ids": []})
                    return response("clarification_needed", CLARIFICATIONS["missing_time"])
                if matching:
                    if (limit > matching["max_transfers"] and not re.search(
                            r"\b(?:one|1)\s+transfer\b|\ballow\s+transfers?\b", question_text)):
                        raise InvalidAction("The requested transfer limit would silently override saved preferences")
                    if matching.get("depart_time") and depart.strftime("%H:%M") != matching["depart_time"]:
                        if not (_explicit_clock(question, depart) or
                                (args["depart_at"] == "now" and re.search(r"\bnow\b", question_text))):
                            raise InvalidAction("Departure time would silently override the saved preference")
                    if matching.get("arrive_by"):
                        preferred = _saved_deadline(matching["arrive_by"], depart, matching.get("depart_time"))
                        if deadline is not None and deadline != preferred and not _explicit_clock(question, deadline):
                            raise InvalidAction("Arrival deadline would silently override the saved preference")
                        if deadline is None:
                            deadline = preferred
                if deadline is not None and deadline < depart:
                    data = {"status": "no_route", "mode": mode, "journeys": [],
                            "depart_at": depart.isoformat(), "arrive_by": deadline.isoformat(),
                            "reason": "The requested departure is later than the arrival deadline."}
                    saw_no_route = True
                    note_result(step, name, args, data, raw)
                    continue
                with closing(index(mode)) as conn:
                    result = routing.plan_journeys(conn, origin, destination, depart,
                                                   max_transfers=limit, limit=5)
                    data = {"status": result["status"], "mode": mode, "journeys": [],
                            "evidence": _safe_metadata(result.get("evidence", {})),
                            "depart_at": depart.isoformat(), "max_transfers": limit,
                            "origin_id": origin, "destination_id": destination,
                            "live_status": "not_evaluated"}
                    eid = f"E{len(evidence)+1}"
                    for journey in result.get("journeys", []):
                        deadline_info = _deadline_result(journey, deadline)
                        if deadline_info is not None:
                            journey["deadline"] = deadline_info
                            if deadline_info["status"] != "estimated_within_deadline":
                                data["deadline_excluded"] = data.get("deadline_excluded", 0) + 1
                                continue
                        jid = f"J{len(plans)+1}"
                        _enrich(conn, journey)
                        journey["journey_id"] = jid
                        data["journeys"].append(journey)
                        plans[jid] = {"mode": mode, "journey": journey, "evidence_id": eid,
                                      "depart_at": depart.isoformat(), "max_transfers": limit}
                if deadline is not None:
                    data["arrive_by"] = deadline.isoformat()
                if data["status"] == "ok" and not data["journeys"]:
                    data["status"] = "no_route"
                if data["status"] == "no_route":
                    saw_no_route = True
                note_result(step, name, args, data, raw)
                continue

            if name == "check_live":
                jid = args["journey_id"]
                if no_live:
                    raise InvalidAction("The user requested schedule-only information")
                if jid not in plans:
                    raise InvalidAction("Live check requires a journey returned by the planner")
                if jid in live_results:
                    cached = live_results[jid]
                    history.append({"name": name, "args": args, "result": cached["data"], "raw_content": raw})
                    trace.append({"step": step, "name": name, "status": "cached",
                                  "evidence_ids": [cached["id"]]})
                    continue
                plan = plans[jid]
                try:
                    if live is None:
                        from .evidence import LiveEvidence
                        live = LiveEvidence(clock=lambda: int(_clock_now(clock).timestamp()))
                    with closing(index(plan["mode"])) as conn:
                        observed = live.check(plan["mode"], plan["journey"], conn)
                    data = _safe_live(observed)
                    if not isinstance(data, dict) or not isinstance(data.get("status"), str):
                        data = {"status": "unknown"}
                except Exception:
                    data = {"status": "unknown", "reason": "Live evidence could not be checked."}
                data["journey_id"] = jid
                data["mode"] = plan["mode"]
                live_results[jid] = note_result(step, name, args, data, raw)
                continue
        except InvalidAction as exc:
            trace.append({"step": step, "name": name if isinstance(name, str) and
                          name in {"get_commute", "search_stops", "plan_journey", "check_live", "finish"}
                          else "invalid", "status": "invalid_action", "evidence_ids": []})
            return partial("invalid_action", str(exc) + ". No unsupported claim was used.")
        except (ValueError, OSError, sqlite3.Error, KeyError, TypeError):
            trace.append({"step": step, "name": name, "status": "unavailable", "evidence_ids": []})
            return partial("unavailable", "A required local data source could not be read. No unsupported claim was used.")
    return partial("budget_exhausted", "The bounded tool budget was reached before a final selection.")
