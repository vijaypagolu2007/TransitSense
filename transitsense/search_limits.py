"""Cooperative, request-local limits for read-only route searches.

No timers, threads or persistent state. A child planner shares its caller's
deadline. The browser can opt in to cancellation on a closed loopback socket.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import time


_current = ContextVar("route_search", default=None)
_cancelled = ContextVar("route_cancelled", default=None)


@contextmanager
def cancel_when(callback):
    token = _cancelled.set(callback)
    try:
        yield
    finally:
        _cancelled.reset(token)


class Search:
    def __init__(self, seconds):
        self.start = time.monotonic()
        self.end = self.start + seconds
        self.shape_end = self.end
        self.check_client = _cancelled.get()
        self.next_check = self.start
        self.reason = None
        self.timetables = {}
        self.remaining_rows = 60_000
        self.unavailable_shapes = set()

    def client_closed(self, now):
        if self.check_client and self.reason != "request_cancelled" and now >= self.next_check:
            self.next_check = now + .05
            if self.check_client():
                self.reason = "request_cancelled"
        return self.reason == "request_cancelled"

    def stopped(self):
        if not self.reason:
            now = time.monotonic()
            if now >= self.end:
                self.reason = "search_time_budget"
            else:
                self.client_closed(now)
        return self.reason


@contextmanager
def search(seconds, *, shape_grace=0.):
    window = Search(seconds)
    window.shape_end += shape_grace
    if _current.get() is not None:
        window.end = min(window.end, _current.get().end)
        window.shape_end = min(window.shape_end, _current.get().end)
    token = _current.set(window)
    try:
        yield window
    finally:
        _current.reset(token)


def stopped():
    window = _current.get()
    return window.stopped() if window else None


def read_timeout():
    """Limit time in SQLite's busy handler independently of VM progress."""
    window = _current.get()
    return max(0., min(.12, window.end-time.monotonic())) if window else 5.


def restore_progress_handler(conn):
    callback = (lambda: int(bool(stopped()))) if _current.get() is not None else None
    conn.set_progress_handler(callback, 10000 if callback else 0)


def configure_read(conn):
    window = _current.get()
    if window is not None:
        # Cache only inside this owned read-only transaction. Even an
        # identically named trip on another connection has a separate cache.
        restore_progress_handler(conn)
        conn.execute("BEGIN")
        window.timetables[conn] = {}


def timetable(conn):
    window = _current.get()
    if window is not None and conn.in_transaction:
        return window.timetables.get(conn)


def remember_times(conn, trip_id, sequence):
    cache = timetable(conn)
    window = _current.get()
    if cache is not None and 0 < len(sequence) <= window.remaining_rows:
        cache[trip_id] = tuple(sequence)
        window.remaining_rows -= len(sequence)


def shapes_stopped():
    """A bounded output allowance never resumes routing or permits lock waits."""
    window = _current.get()
    if window is None:
        return False
    now = time.monotonic()
    return now >= window.shape_end or window.client_closed(now)


def skip_shapes(path, *, failed=False):
    window = _current.get()
    if window is None:
        return False
    if failed:
        window.unavailable_shapes.add(path)
    return shapes_stopped() or path in window.unavailable_shapes
