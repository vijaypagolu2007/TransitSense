"""Local opt-in verification of the TransitSense agent's model compatibility.

Default (offline, no credentials read):
  python -B -m scripts.verify_agent_model

Optional, run on YOUR computer only, with your own configured model/quota:
  python -B -m scripts.verify_agent_model --real-model
  python -B -m scripts.verify_agent_model --real-model --env-file .env

The real-model lane uses two fixed fictional saved commutes/scopes and a
temporary database, never your commute memory, live transit or public archive.
At most four requests per scenario, eight total; no retries or quota bypass.
The aggregate report distinguishes a real selector completion from the usable
local fallback. A fixture success is not real Gemini compatibility evidence.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import timedelta
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from scripts.evaluate_auto_decision import fixture, BASE, FIX_IDS
from scripts.evaluate_commute_agent import run as controlled_evaluation
from transitsense import auto_commutes, gemini
from transitsense.console import ConsoleService

ROOT = Path(__file__).resolve().parents[1]
MAX_MODEL_REQUESTS = 8
MAX_PER_SCENARIO = 4
MAX_ENV_BYTES = 64 * 1024
_CREDENTIAL_KEYS = ("GEMINI_API_KEY", "GEMINI_MODEL")
_FIXTURE_NAME = "PRIVATE-v15-fictional-selected"
_OTHER_NAME = "PRIVATE-v15-fictional-unrelated"
_FIXTURE_KEY = "fixture-only-invalid-key-not-real"
_EXPECTED_TOOLS = {
    "overview": ("get_preferences", "get_current"),
    "changes": ("get_preferences", "get_current", "get_history"),
}
_SCENARIOS = ("overview", "changed_departure_scope")
_STATUSES = frozenset(("ok", "partial", "invalid_request", "scope_changed", "unavailable"))
_MODEL_STATUSES = frozenset(("not_requested", "completed", "quota_fallback", "unavailable_fallback",
                             "invalid_fallback", "incomplete_fallback"))
_RAW_KEYS = frozenset(("origin_id", "destination_id", "route_id", "trip_id", "vehicle_id", "latitude",
                       "longitude", "raw_content", "scope_key", "feed_sha256", "candidate_scope_key"))
_LIMITATIONS = [
    "Fixed local fictional commute scenarios are a narrow model/tool compatibility check, not a benchmark of model intelligence.",
    "Fixture transport is simulated; only an explicit user-side real-model run can establish a real model completed these scenarios.",
    "No live transit, real arrival accuracy, account capacity, physical device or production hosting claim.",
    "A model fallback can still return the correct local answer; it is never counted as model compatibility success.",
]


class VerificationError(ValueError):
    """Fixed diagnostic only; never raw credentials, request or response text."""


def _read_env(path):
    try:
        with Path(path).open("rb") as f:
            raw = f.read(MAX_ENV_BYTES + 1)
        if len(raw) > MAX_ENV_BYTES:
            raise VerificationError("The credential file is too large.")
        text = raw.decode("utf-8-sig", errors="strict")
    except VerificationError:
        raise
    except (OSError, UnicodeError):
        raise VerificationError("The optional credential file could not be read.") from None
    values = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = re.fullmatch(r"(?:export\s+)?(GEMINI_API_KEY|GEMINI_MODEL)\s*=\s*(.*)", stripped)
        if not match:
            # Ignore unrelated assignments; never execute or expand them.
            if re.match(r"(?:export\s+)?(?:GEMINI_API_KEY|GEMINI_MODEL)\b", stripped):
                raise VerificationError("Invalid Gemini credential assignment.")
            continue
        key, value = match.groups()
        if key in values:
            raise VerificationError("Duplicate Gemini credential assignment.")
        value = value.strip()
        if value.startswith(("'", '"')):
            if len(value) < 2 or value[-1] != value[0]:
                raise VerificationError("Invalid quoted Gemini credential assignment.")
            value = value[1:-1]
        if not value or any(ord(c) < 33 or ord(c) > 126 for c in value) or "$" in value or "`" in value:
            raise VerificationError("Invalid Gemini credential value.")
        values[key] = value
    return values


def load_credentials(*, environ=None, env_file=None):
    """Read only on explicit real-mode request; environment takes precedence."""
    environ = os.environ if environ is None else environ
    values = {k: environ.get(k) for k in _CREDENTIAL_KEYS}
    if not all(isinstance(v, str) and v for v in values.values()):
        path = Path(env_file) if env_file is not None else ROOT / ".env"
        if path.is_file():
            fallback = _read_env(path)
            for k in _CREDENTIAL_KEYS:
                if not values[k]:
                    values[k] = fallback.get(k)
        elif env_file is not None:
            raise VerificationError("The selected Gemini credential file is missing.")
    try:
        # Constructor validates format only; no request occurs.
        checked = gemini.GeminiModel(api_key=values["GEMINI_API_KEY"] or "",
                                     model=values["GEMINI_MODEL"] or "")
    except (ValueError, TypeError) as exc:
        raise VerificationError("Configure GEMINI_API_KEY and GEMINI_MODEL for the optional real-model check.") from None
    return values["GEMINI_API_KEY"], checked.model


def _digest(path):
    h = sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _privacy_json(value, forbidden):
    # Request/response bodies are checked in memory and never logged.
    def check(node, depth=0):
        if depth > 64:
            return False
        if isinstance(node, dict):
            return not (_RAW_KEYS & node.keys()) and all(check(k, depth+1) and check(v, depth+1) for k, v in node.items())
        if isinstance(node, list):
            return all(check(x, depth+1) for x in node)
        if isinstance(node, str):
            return not any(token and token in node for token in forbidden)
        return node is None or type(node) in (int, float, bool)
    return check(value)


class _BudgetedTransport:
    """Protect every attempted request before the explicitly chosen transport."""
    def __init__(self, model, key, transport, forbidden, total):
        self.expected = "https://generativelanguage.googleapis.com/v1beta/models/" + model + ":generateContent"
        self.key = key
        self.transport = transport
        self.forbidden = tuple(forbidden)
        self.total = total
        self.attempted = 0
        self.blocked = 0
        self.quota_reported = False

    def __call__(self, request, timeout):
        if (self.attempted >= MAX_PER_SCENARIO or self.total[0] >= MAX_MODEL_REQUESTS
                or request.full_url != self.expected or request.get_method() != "POST"):
            self.blocked += 1
            raise VerificationError("Model request budget or endpoint rejected.")
        try:
            body = json.loads(request.data)
            if (not _privacy_json(body, self.forbidden)
                    or self.key and len(self.key) >= 12 and self.key.encode() in request.data):
                raise ValueError
        except (ValueError, TypeError, OverflowError, RecursionError):
            self.blocked += 1
            raise VerificationError("Outbound model privacy gate rejected a request.") from None
        self.attempted += 1
        self.total[0] += 1
        try:
            response = self.transport(request, timeout)
            if response.getcode() == 429:
                self.quota_reported = True
            return response
        except HTTPError as err:
            if err.code == 429:
                self.quota_reported = True
            raise


class _Reply(BytesIO):
    def getcode(self):
        return 200


def _fixture_transport(focus):
    actions = iter(("get_current", "get_preferences", "finish") if focus == "overview"
                   else ("get_history", "get_current", "get_preferences", "finish"))
    def transport(request, timeout):
        name = next(actions)
        return _Reply(json.dumps({"candidates":[{"finishReason":"STOP","content":{
            "role":"model","parts":[{"functionCall":{"name":name,"args":{}}}]}}]}).encode())
    return transport


def _status(value, allowed):
    return value if isinstance(value, str) and value in allowed else "invalid_result"


def _evidence_map(result):
    rows = result.get("evidence", [])
    if not isinstance(rows, list) or len(rows) > 3:
        raise VerificationError("Invalid local evidence result.")
    mapped = {}
    for entry in rows:
        if (not isinstance(entry, dict) or entry.get("id") not in ("P1","D1","H1")
                or entry["id"] in mapped):
            raise VerificationError("Invalid local evidence result.")
        mapped[entry["id"]] = entry.get("data")
    return mapped


def _model_completed(result, required):
    trace = result.get("trace", [])
    if not isinstance(trace, list) or len(trace) != len(required) + 1:
        return False
    return (result.get("model_status") == "completed"
            and all(isinstance(r, dict) and r.get("actor") == "model" and r.get("status") == "ok" for r in trace)
            and trace[-1].get("name") == "finish"
            and set(r.get("name") for r in trace[:-1]) == set(required)
            and type(result.get("model_calls")) is int
            and result["model_calls"] == len(required) + 1)


def _paired(svc, profile, *, focus, depart, forbidden, credentials, lane_transport, total, scenario):
    """Same selected scope, actual planner; only aggregate comparison leaves."""
    key = {"name": profile["name"], "revision": profile["revision"]}
    payload = key | {"focus": focus, "depart_at": depart.isoformat(), "live": False}
    memory_before = _digest(svc.memory_db)
    baseline = svc.dispatch("auto-commute-agent", payload | {"use_model":False})
    if baseline.get("status") != "ok" or baseline.get("model_status") != "not_requested":
        raise VerificationError("The deterministic local baseline did not complete.")
    required_ids = {"P1","D1","H1"} if focus == "changes" else {"P1","D1"}
    base_evidence = _evidence_map(baseline)
    if set(base_evidence) != required_ids:
        raise VerificationError("The local baseline omitted required evidence.")
    if focus == "changes":
        h = base_evidence["H1"]
        if h.get("valid_count") != 1 or h.get("comparison",{}).get("comparable") is not False:
            raise VerificationError("The fictional changed-departure history scope was not distinguished.")
    wanted = credentials[1]
    budget = _BudgetedTransport(wanted, credentials[0], lane_transport, forbidden, total)
    svc.model_factory = lambda: gemini.GeminiModel(api_key=credentials[0], model=wanted, transport=budget)
    result = svc.dispatch("auto-commute-agent", payload | {"use_model":True})
    svc.model_factory = None
    result_evidence = _evidence_map(result)
    equal = baseline.get("answer") == result.get("answer") and base_evidence == result_evidence
    # The controller's local answer contains exact dated schedule data by design;
    # check raw private identity tokens separately from outbound dates/times.
    identity_forbidden = (profile["name"], profile["revision"], profile["origin_id"], profile["destination_id"],
                          *FIX_IDS, "PRIVATE-v15-", credentials[0])
    safe_result = all(x not in json.dumps(result) for x in identity_forbidden if x and len(x) >= 8)
    memory_unchanged = (_digest(svc.memory_db)==memory_before and
                        result.get("memory_written") is False and baseline.get("memory_written") is False)
    if not memory_unchanged or not safe_result:
        raise VerificationError("Read-only or privacy verification failed.")
    model_status = _status(result.get("model_status"), _MODEL_STATUSES)
    status = _status(result.get("status"), _STATUSES)
    completed = (_model_completed(result,_EXPECTED_TOOLS[focus]) and equal
                 and status=="ok" and not budget.blocked
                 and budget.attempted == result.get("model_calls"))
    return {"scenario":scenario,"focus":focus,"status":status,"model_status":model_status,
            "deterministic_answer_and_evidence_equal":equal,"model_selected_required_tools":completed,
            "local_fallback_usable":status=="ok" and equal and model_status!="completed",
            "model_request_attempts":budget.attempted,"blocked_requests":budget.blocked,
            "quota_reported":budget.quota_reported,"required_citations":len(required_ids),
            "memory_unchanged":memory_unchanged,"outbound_privacy_verified":not budget.blocked,
            "candidate_count":base_evidence["D1"]["candidate_count"],
            "deadline_fitting_options":base_evidence["D1"]["deadline_fitting_candidates"]}


def run_compatibility(*, credentials=None, real_transport=None):
    """Two production-console fixture scenarios; real transport only opt-in.

    Supplying credentials is the explicit real-lane boundary. Tests can inject
    a fake transport to exercise it without network; CLI never calls this lane
    without --real-model. No source or personal commute file is opened.
    """
    real = credentials is not None
    if credentials is None:
        if real_transport is not None:
            raise VerificationError("Unexpected real-model transport without credentials.")
        credentials = (_FIXTURE_KEY, "gemini-fixture")
    else:
        try:
            if (not isinstance(credentials,(tuple,list)) or len(credentials)!=2
                    or any(not isinstance(v,str) or not v for v in credentials)):
                raise ValueError
            model = gemini.GeminiModel(api_key=credentials[0], model=credentials[1])
            credentials = (credentials[0], model.model)
        except (ValueError, TypeError, IndexError):
            raise VerificationError("Invalid Gemini configuration.") from None
    total = [0]
    rows = []
    forbidden_provider = []
    def deny(*args, **kwargs):
        forbidden_provider.append(True)
        raise AssertionError("Transit provider is forbidden in this check")
    stopped = False
    with ExitStack() as stack:
        stack.enter_context(patch("transitsense.console.get_json", side_effect=deny))
        for scenario in _SCENARIOS:
            if stopped:
                rows.append({"scenario":scenario,"status":"not_run_after_quota_or_unavailable",
                             "model_request_attempts":0})
                continue
            with TemporaryDirectory(prefix="v15-fictional-model-verification-") as tmp:
                root = Path(tmp) / "fixture"
                fixture(root)
                now = [BASE - timedelta(minutes=5)]
                svc = ConsoleService(root,root/"memory.sqlite3",walk_dir=root/"walk",
                                     clock=lambda:now[0], live_factory=deny)
                form = {"name":_FIXTURE_NAME,"origin_id":FIX_IDS[0],"destination_id":FIX_IDS[-1],
                        "depart_time":"14:00","arrive_by":"18:00"}
                p = svc.dispatch("save-auto-commute",form)
                q = svc.dispatch("save-auto-commute",form|{"name":_OTHER_NAME})
                if p.get("status")!="ok" or q.get("status")!="ok":
                    raise VerificationError("Fictional profile fixture could not be created.")
                profile,other=p["profile"],q["profile"]
                focus = "overview" if scenario=="overview" else "changes"
                depart = BASE
                if focus=="changes":
                    seeded=svc.dispatch("check-auto-commute",{"name":profile["name"],"revision":profile["revision"],
                               "depart_at":BASE.isoformat(),"live":False,"remember":True})
                    if seeded.get("status")!="ok" or seeded.get("memory_change",{}).get("recorded") is not True:
                        raise VerificationError("The fictional memory baseline could not be created.")
                    # Same selected revision, intentionally different date/time scope.
                    now[0]+=timedelta(seconds=61)
                    depart=BASE+timedelta(minutes=5)
                forbidden = (_FIXTURE_NAME,_OTHER_NAME,profile["revision"],other["revision"],*FIX_IDS,
                             "2026-12-25","14:00","14:05","18:00","PRIVATE-first","PRIVATE-second",
                             "PRIVATE-direct","17.412345","78.512345")
                lane = ((real_transport or gemini._post) if real else _fixture_transport(focus))
                outcome = _paired(svc,profile,focus=focus,depart=depart,forbidden=forbidden,
                                  credentials=credentials,lane_transport=lane,total=total,scenario=scenario)
                rows.append(outcome)
                if real and (outcome["quota_reported"] or outcome["model_status"]=="unavailable_fallback"):
                    stopped=True
    if forbidden_provider:
        raise VerificationError("An unexpected transit provider operation was attempted.")
    completed=sum(r.get("model_selected_required_tools") is True for r in rows)
    return {"lane":"real_model_opt_in" if real else "fixture_transport",
            "scenarios_requested":2,"scenarios":rows,"completed_model_scenarios":completed,
            "usable_local_fallback_scenarios":sum(r.get("local_fallback_usable") is True for r in rows),
            "deterministic_matches":sum(r.get("deterministic_answer_and_evidence_equal") is True for r in rows),
            "model_request_attempts":total[0],"maximum_per_scenario":MAX_PER_SCENARIO,
            "maximum_total_requests":MAX_MODEL_REQUESTS,"real_model_request_attempts":total[0] if real else 0,
            "fixture_model_requests":0 if real else total[0],"live_provider_requests":0,
            "agent_memory_writes":0,"model_prose_or_bodies_persisted":False,
            "all_model_compatibility_checks_passed":completed==2}


def run_offline():
    """Reuse the historical independent V8 suite; add paired endpoint check."""
    import socket
    def deny(*args, **kwargs):
        raise AssertionError("External networking forbidden in offline verification")
    with patch.object(socket.socket,"connect",side_effect=deny):
        controlled=controlled_evaluation()
        metrics=controlled["metrics"]
        keys=("controlled_cases","mismatches","external_provider_requests","model_real_calls",
              "memory_writes","paired_lane_matches","fixture_model_calls","fixture_provider_calls",
              "privacy_allowlist_verified_cases")
        baseline={k:metrics[k] for k in keys}
        if baseline["mismatches"] or baseline["external_provider_requests"] or baseline["model_real_calls"] or baseline["memory_writes"]:
            raise VerificationError("The reused controlled regression did not pass.")
        pairs=run_compatibility()
    return {"mode":"offline_fixture","reused_controlled_evaluation":baseline,
            "paired_compatibility":pairs,"limitations":_LIMITATIONS}


def _not_tested_configuration():
    return {"lane":"real_model_opt_in","configuration_status":"not_configured_or_invalid",
            "scenarios_requested":2,"scenarios":[{"scenario":name,"status":"not_tested_no_valid_configuration",
                                                  "model_request_attempts":0} for name in _SCENARIOS],
            "completed_model_scenarios":0,"deterministic_matches":0,"model_request_attempts":0,
            "real_model_request_attempts":0,"fixture_model_requests":0,"live_provider_requests":0,
            "agent_memory_writes":0,"maximum_per_scenario":MAX_PER_SCENARIO,"maximum_total_requests":MAX_MODEL_REQUESTS,
            "model_prose_or_bodies_persisted":False,"all_model_compatibility_checks_passed":False,
            "note":"Set both Gemini environment values for real compatibility checks. Local schedule decisions remain available without a model."}


def _destination(value):
    if value is None:return None
    try:
        p=Path(value).expanduser()
        if p.exists() or p.is_symlink():raise VerificationError("Output already exists; choose a new file.")
        path=p.resolve()
        if path==ROOT or ROOT in path.parents or not path.parent.is_dir():
            raise VerificationError("Choose a new report path outside the project with an existing parent.")
        return path
    except (OSError, RuntimeError):
        raise VerificationError("Unable to validate report destination.") from None


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real-model",action="store_true",help="Explicit real-model quota use on your own computer")
    parser.add_argument("--env-file",type=Path,help="Simple optional Gemini credential file; real-model mode only")
    parser.add_argument("--output",type=Path,help="New aggregate JSON report path outside the project")
    args=parser.parse_args(argv)
    if args.env_file is not None and not args.real_model:
        parser.exit(2,"Credential files are read only with explicit --real-model.\n")
    try:
        dest=_destination(args.output)
        if args.real_model:
            try:
                key,model=load_credentials(env_file=args.env_file)
            except VerificationError:
                pairs=_not_tested_configuration()
            else:
                pairs=run_compatibility(credentials=(key,model))
            report={"mode":"real_model_opt_in","paired_compatibility":pairs,"limitations":_LIMITATIONS}
        else:
            report=run_offline()
        text=json.dumps(report,ensure_ascii=True,sort_keys=True,indent=2,allow_nan=False)+"\n"
        if dest is not None:
            with dest.open("x",encoding="utf-8",newline="\n") as f:f.write(text)
        print(text,end="")
        passed=report["paired_compatibility"]["all_model_compatibility_checks_passed"]
        return 0 if passed else 1
    except VerificationError as exc:
        parser.exit(1,str(exc)+"\n")
    except Exception:
        parser.exit(1,"The compatibility verification could not be completed; no raw request or response was logged.\n")


if __name__=="__main__":
    raise SystemExit(main())
