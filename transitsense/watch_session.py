"""In-process, request-driven foreground commute watch; no scheduler/storage."""
from dataclasses import dataclass
from copy import deepcopy
import math
import secrets
import time

POLL_SECONDS = 60
SESSION_SECONDS = 30 * 60
IDLE_SECONDS = 150
MAX_DEPARTURE_AHEAD = 2 * 60 * 60

@dataclass
class WatchSession:
    id: str
    name: str
    revision: str
    depart_at: str
    arrive_by: str | None
    expires_at: int
    hard_until: float
    idle_until: float
    state: dict | None = None
    network: str = "bus_metro"
    bus_transfers: int = 0

class WatchSessions:
    """One server-local session; callers serialize access via ConsoleService._actions."""
    def __init__(self, monotonic=None):
        self.monotonic = monotonic or time.monotonic
        self.active = None
        self.next_attempt = float('-inf')

    def current(self, now):
        s = self.active
        mono = self.monotonic()
        if s is not None and (now >= s.expires_at or mono >= s.hard_until or mono >= s.idle_until):
            self.active = None
        return self.active

    def find(self, session_id, now):
        s = self.current(now)
        return s if s is not None and s.id == session_id else None

    def public(self, s, now):
        mono = self.monotonic()
        remaining = max(0, math.ceil(min(s.expires_at - now, s.hard_until - mono)))
        wait = min(remaining, max(0, math.ceil(self.next_attempt - mono))) if math.isfinite(self.next_attempt) else 0
        return {'id':s.id, 'name':s.name,'revision':s.revision,'depart_at':s.depart_at,'arrive_by':s.arrive_by,
                'expires_at':s.expires_at,'remaining_seconds':remaining,'next_poll_after_seconds':wait,
                'events':deepcopy((s.state or {}).get('events',[])),**({'network':s.network,'bus_transfers':s.bus_transfers} if s.network=='bus_only' else {})}

    def start(self, profile, departure, deadline, now):
        if self.current(now) is not None:
            return None
        epoch = int(departure.timestamp())
        if not now < epoch <= now + MAX_DEPARTURE_AHEAD:
            raise ValueError('Choose a future departure within the next two hours.')
        if deadline is not None and deadline <= departure:
            raise ValueError('Choose an arrival deadline after departure.')
        mono = self.monotonic()
        expires = min(now+SESSION_SECONDS,epoch)
        network=profile.get('network','bus_metro');transfers=profile.get('bus_transfers',0)
        if network not in ('bus_metro','bus_only') or type(transfers) is not int or transfers not in (0,1) or (network=='bus_metro' and transfers!=0) or (network=='bus_only' and 'bus_transfers' not in profile):
            raise ValueError('Invalid saved watch network scope.')
        self.active = WatchSession(secrets.token_urlsafe(24),profile['name'],profile['revision'],departure.isoformat(),
                                   deadline.isoformat() if deadline else None,expires,mono+expires-now,mono+IDLE_SECONDS,network=network,bus_transfers=transfers)
        return self.active

    def reserve(self, s, now):
        if self.current(now) is not s:
            return False
        mono = self.monotonic()
        if mono < self.next_attempt:
            return False
        self.next_attempt = mono+POLL_SECONDS
        s.idle_until = mono+IDLE_SECONDS
        return True

    def complete_attempt(self):
        mono = self.monotonic()
        self.next_attempt = max(self.next_attempt, mono+POLL_SECONDS)
        if self.active is not None:
            self.active.idle_until = mono+IDLE_SECONDS

    def stop(self, session_id, now):
        s = self.find(session_id,now)
        if s is None:
            return False
        self.active = None
        return True

    def invalidate(self, name, revision=None):
        s = self.active
        if s is not None and s.name == name and s.revision != revision:
            self.active = None
