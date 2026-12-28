"""Request-driven automatic exact-stop watch, local and read-only.

No provider/model calls, persistence, threads, scheduler, or background work.
The integrating server supplies a trusted local V8 decision recomputation and
a scope guard that revalidates the saved revision and source signatures.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
import math
import secrets
from threading import RLock
import time

from . import auto_commutes, source_health

POLL_SECONDS = 60
SESSION_SECONDS = 30 * 60
IDLE_SECONDS = 150
MAX_DEPARTURE_AHEAD = 2 * 60 * 60
MAX_EVENTS = 12
_SOURCE_AGE = 90
_FUTURE = 30
_POSITIVE = frozenset(("route_observed", "provider_trip_evidence",
                      "alternative_recommended", "confirmed_disruption_no_feasible_alternative"))
_SCOPE_FIELDS = ("scope_key", "depart_at", "arrive_by", "feed_sha256", "feed_version",
                 "graph_sha256", "candidate_scope_key", "candidate_count", "search_truncated")
_MEANING_FIELDS = ("state", "deadline_status", "recommendation_key", "disrupted_candidate_keys",
                   "checked_legs", "unknown_legs")


def _clock(wall, mono):
    w, m = wall(), mono()
    if type(w) is not int or source_health.canonical_epoch(w) is None:
        raise ValueError("Invalid watch clock")
    if type(m) not in (int, float) or not math.isfinite(m) or m < 0:
        raise ValueError("Invalid watch clock")
    return w, m


def _fresh(stamp, now):
    return type(stamp) is int and source_health.canonical_epoch(stamp) is not None and -_FUTURE <= now-stamp <= _SOURCE_AGE


@dataclass
class _Session:
    token: str
    revision: str
    depart_at: str
    arrive_by: str | None
    scope_key: str
    expires_at: int
    hard_until: float
    idle_until: float
    last_wall: int
    last_mono: float
    scope: dict | None = None
    checked: dict | None = None
    public_check: dict | None = None
    last_meaning: tuple | None = None
    source_high: dict = field(default_factory=dict)
    events: list = field(default_factory=list)


class AutoWatch:
    """One local in-memory session; explicit start/refresh/stop only.

    start(revision, depart_at, arrive_by, *, guard) validates current scope
    and returns an opaque token. guard() must return exactly True only while
    the exact revision and pinned local schedule/graph sources remain current.

    tick(token, *, guard, recompute) reserves the single attempt before calling
    recompute() outside the lock. Its input-free callback is trusted server code
    closing over the saved revision, departure/deadline and live opt-in; returns
    {summary: sanitized automatic check + revision scope_key,
     minimum_evidence_timestamp: oldest contributing exact evidence timestamp
       (None only when no positive evidence/disruption was asserted)}.
    No caller-supplied decision is accepted. Callback implementations must
    themselves enforce provider bounds and read-only behavior. Guard runs
    before and after; stop/invalidation while in flight drops the result.
    Status never returns a stale current recommendation or raw evidence.
    """

    def __init__(self, *, wall=None, monotonic=None):
        self._wall = wall or (lambda: int(time.time()))
        self._mono = monotonic or time.monotonic
        self._lock = RLock()
        self._active = None
        self._busy = False
        self._next_attempt = 0.0
        self._last_mono = None

    @staticmethod
    def _guard(guard):
        try:
            return callable(guard) and guard() is True
        except Exception:
            return False

    def _current(self):
        try:
            w, m = _clock(self._wall, self._mono)
        except (ValueError, TypeError, OverflowError, OSError):
            self._active = None
            return None, None, None
        # Stop on rollback, including across session boundaries; resetting the
        # cooldown after rollback could otherwise permit premature requests.
        if self._last_mono is not None and m < self._last_mono:
            self._active = None
            self._next_attempt = max(self._next_attempt,self._last_mono+POLL_SECONDS)
            return None, w, m
        self._last_mono = m
        s = self._active
        if s is not None:
            if w < s.last_wall or w >= s.expires_at or m >= s.hard_until or m >= s.idle_until:
                self._active = None
                s = None
            else:
                s.last_wall, s.last_mono = w, m
        return s,w,m

    def _view(self, s, w, m, status="active", *, changed=False):
        remaining = max(0, math.floor(min(s.expires_at-w,s.hard_until-m,s.idle_until-m)))
        wait = min(remaining, max(0, math.ceil(self._next_attempt-m)))
        current = deepcopy(s.public_check)
        if current is not None and (w >= current["valid_until"] or m >= current["valid_mono"]):
            current = None
        if current is not None:
            current["valid_for_seconds"]=max(0, math.floor(min(current["valid_until"]-w,current["valid_mono"]-m)))
            current.pop("valid_mono")
        return {"status":status,"session_id":s.token,"remaining_seconds":remaining,
                "next_poll_after_seconds":wait,"changed":changed,"current":current,
                "events":deepcopy(s.events),
                "note":"Local foreground checks only. Missing or expired evidence leaves actual service unknown."}

    def start(self, revision, depart_at, arrive_by=None, *, guard):
        try:
            a,b=auto_commutes._dated(depart_at,arrive_by)
            key=auto_commutes.scope_key(revision,a,b)
            departure=int(datetime.fromisoformat(a).timestamp())
        except (TypeError,ValueError,OverflowError,OSError):
            return {"status":"invalid_scope"}
        with self._lock:
            s,w,m=self._current()
            if s is not None or self._busy:
                return {"status":"watch_busy"}
            if w is None or self._last_mono != m:
                return {"status":"clock_unavailable"}
            if not w < departure <= w+MAX_DEPARTURE_AHEAD:
                return {"status":"invalid_departure"}
            if not self._guard(guard):
                return {"status":"scope_changed"}
            # A trusted guard may itself take time; verify again before creation.
            _,w2,m2=self._current()
            if w2 is None or w2<w or m2<m or not w2<departure<=w2+MAX_DEPARTURE_AHEAD:
                return {"status":"clock_unavailable"}
            expiry=min(w2+SESSION_SECONDS,departure)
            s=_Session(secrets.token_urlsafe(24),revision,a,b,key,expiry,m2+expiry-w2,
                       m2+IDLE_SECONDS,w2,m2)
            self._active=s
            return self._view(s,w2,m2)

    def scope_active(self, token):
        """Internal server guard: enforce session lifetime/clock during fetch."""
        with self._lock:
            active,_,_=self._current()
            return active is not None and type(token) is str and active.token==token

    def defer_until(self, deadline):
        """Share cooldown with another explicitly selected foreground watch."""
        if type(deadline) in (int,float) and math.isfinite(deadline):
            with self._lock:
                self._next_attempt=max(self._next_attempt,deadline)

    def next_attempt(self):
        with self._lock:
            return self._next_attempt

    def status(self, token, *, guard):
        with self._lock:
            s,w,m=self._current()
            if s is None or type(token) is not str or token != s.token:
                return {"status":"inactive"}
            return self._guarded_view(s,guard,"checking" if self._busy else "active")

    def _guarded_view(self,s,guard,status):
        # Even a throttled refresh can expose a cached recommendation. Recheck
        # its exact revision and sources and account for time spent in the guard.
        if not self._guard(guard):
            if self._active is s:
                self._active=None
            return {"status":"scope_changed"}
        active,w,m=self._current()
        if active is not s:
            return {"status":"inactive"}
        return self._view(s,w,m,status)

    def stop(self, token):
        with self._lock:
            s,_,_=self._current()
            if s is None or type(token) is not str or token != s.token:
                return {"status":"inactive"}
            self._active=None
            return {"status":"stopped"}

    def invalidate(self, revision):
        """Discard the exact superseded local revision; no automatic restart."""
        with self._lock:
            if self._active is not None and self._active.revision == revision:
                self._active=None

    @staticmethod
    def _validated(result,s,started,now):
        if type(result) is not dict or set(result)!={"summary","minimum_evidence_timestamp"}:
            raise ValueError("Invalid local decision")
        check=auto_commutes.sanitize_summary(result["summary"],s.revision)
        if check["scope_key"]!=s.scope_key or (check["depart_at"],check["arrive_by"])!=(s.depart_at,s.arrive_by):
            raise _ScopeChanged
        scope={k:check[k] for k in _SCOPE_FIELDS}
        if s.scope is not None and s.scope!=scope:
            raise _ScopeChanged
        if not started <= check["checked_at"] <= now:
            raise ValueError("Invalid check time")
        floor=result["minimum_evidence_timestamp"]
        is_positive=check["state"] in _POSITIVE or check["disrupted_candidates"]>0
        if is_positive:
            timestamps=check["source_timestamps"]
            if not timestamps or not _fresh(floor,now) or any(not _fresh(t,now) for t in timestamps.values()):
                raise ValueError("Expired or missing evidence")
            if floor>check["checked_at"]+_FUTURE:
                raise ValueError("Invalid evidence time")
        elif floor is not None:
            raise ValueError("Unexpected evidence annotation")
        if any(t<s.source_high.get(k,t) for k,t in check["source_timestamps"].items()):
            raise ValueError("Source generation rollback")
        # Only the trip-update feed can establish a cancellation or skip.
        # New vehicle positions cannot resolve a conflicting reused update.
        updates=check["source_timestamps"].get("trip_updates")
        if check["disrupted_candidates"] and updates is None:
            raise ValueError("Missing disruption source")
        if (updates is not None and updates==s.source_high.get("trip_updates")
                and s.checked is not None
                and check["disrupted_candidate_keys"]!=s.checked["disrupted_candidate_keys"]):
            raise ValueError("Contradictory repeated trip updates")
        if s.checked is not None and check["checked_at"]<=s.checked["checked_at"]:
            raise ValueError("Repeated check")
        # Reused source generations cannot promote a changed interpretation.
        if is_positive and s.source_high and check["source_timestamps"] and not any(
                t>s.source_high.get(k,-1) for k,t in check["source_timestamps"].items()):
            if s.checked is None or any(check[k]!=s.checked[k] for k in _MEANING_FIELDS):
                raise ValueError("Repeated generation changed interpretation")
        return check,scope,floor if is_positive else None

    def tick(self, token, *, guard, recompute):
        with self._lock:
            s,w,m=self._current()
            if s is None or type(token) is not str or token!=s.token:
                return {"status":"inactive"}
            if self._busy:
                return self._guarded_view(s,guard,"checking")
            if m<self._next_attempt:
                return self._guarded_view(s,guard,"cooldown")
            self._busy=True
            self._next_attempt=max(self._next_attempt,m+POLL_SECONDS)
            s.idle_until=m+IDLE_SECONDS
            # Do not present the preceding check as current while refreshing.
            s.public_check=None
        try:
            allowed=self._guard(guard)
            result=None
            if allowed:
                with self._lock:
                    if self._current()[0] is not s:
                        return {"status":"inactive"}
                try:
                    result=recompute()
                except Exception:
                    result=None
                allowed=self._guard(guard)
            with self._lock:
                active,now,mono=self._current()
                if active is not s:
                    return {"status":"inactive"}
                self._next_attempt=max(self._next_attempt,mono+POLL_SECONDS)
                if not allowed:
                    self._active=None
                    return {"status":"scope_changed"}
                try:
                    check,scope,floor=self._validated(result,s,w,now)
                except _ScopeChanged:
                    self._active=None
                    return {"status":"scope_changed"}
                except (ValueError,TypeError,KeyError,OverflowError,AttributeError):
                    # An unavailable check clears the earlier current result,
                    # not the historic source high-water or scope.
                    meaning=("unknown",)
                    changed=s.last_meaning!=meaning
                    s.last_meaning=meaning
                    if changed:self._event(s,now,"evidence_unavailable")
                    return self._view(s,now,mono,"evidence_unavailable",changed=changed)
                previous=s.checked
                meaning=tuple(str(check[k]) for k in _MEANING_FIELDS)
                changed=s.last_meaning!=meaning
                category="baseline" if s.last_meaning is None else "evidence_changed"
                if previous is not None and set(previous["disrupted_candidate_keys"])-set(check["disrupted_candidate_keys"]):
                    category="disruption_no_longer_confirmed"
                elif previous is not None and previous["recommendation_key"]!=check["recommendation_key"]:
                    category="recommendation_changed"
                s.scope=scope
                s.checked=check
                s.last_meaning=meaning
                for k,t in check["source_timestamps"].items():
                    s.source_high[k]=max(t,s.source_high.get(k,t))
                # No raw identifiers, even derived hashes, in the public check.
                valid=min(now+POLL_SECONDS,s.expires_at,
                          floor+_SOURCE_AGE+1 if floor is not None else now+POLL_SECONDS,
                          *(t+_SOURCE_AGE+1 for t in check["source_timestamps"].values()))
                s.public_check={"checked_at":check["checked_at"],"state":check["state"],
                                "deadline_status":check["deadline_status"],
                                "candidate_count":check["candidate_count"],
                                "disrupted_candidates":check["disrupted_candidates"],
                                "recommendation_available":check["recommendation_key"] is not None,
                                "search_truncated":check["search_truncated"],
                                "valid_until":valid,"valid_mono":mono+max(0,valid-now)}
                if changed:self._event(s,now,category)
                return self._view(s,now,mono,changed=changed)
        finally:
            with self._lock:
                _,_,done=self._current()
                if done is not None:
                    self._next_attempt=max(self._next_attempt,done+POLL_SECONDS)
                self._busy=False

    @staticmethod
    def _event(s,at,kind):
        s.events.append({"checked_at":at,"kind":kind})
        del s.events[:-MAX_EVENTS]


class _ScopeChanged(Exception):
    pass
