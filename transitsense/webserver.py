"""Private loopback-only HTTP console using the Python standard library."""

import hmac
import json
import math
import secrets
import socket
import select
import time
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path

from . import search_limits


MAX_JSON_BYTES = 64 * 1024
TOKEN_HEADER = "X-TransitSense-Token"
_PLACEHOLDER = "__TRANSITSENSE_TOKEN__"
_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/map.js": ("map.js", "text/javascript; charset=utf-8"),
    "/map.css": ("map.css", "text/css; charset=utf-8"),
    "/vendor/maplibre-gl-csp.js": ("vendor/maplibre-gl-csp.js", "text/javascript; charset=utf-8"),
    "/vendor/maplibre-gl.css": ("vendor/maplibre-gl.css", "text/css; charset=utf-8"),
    "/basemap/hyderabad.geojson": ("basemap/hyderabad.geojson", "application/geo+json; charset=utf-8"),
    "/vendor/maplibre-gl-csp-worker.js": ("vendor/maplibre-gl-csp-worker.js", "text/javascript; charset=utf-8"),
}
_ACTIONS = {"recommend", "search", "save", "forget", "check", "ask", "replay", "plan", "multimodal", "nearby", "nearby-walk", "bus-walk-transfer", "auto-bus-walk-transfer","auto-bus-decision","save-auto-commute","list-auto-commutes","check-auto-commute","auto-commute-history","auto-commute-agent","auto-watch-start","auto-watch-refresh","auto-watch-status","auto-watch-stop","auto-departure-advisor","forget-auto-commute", "places", "point-catalog", "auto-point-bus", "map-snapshot", "save-point-commute", "check-point-commute", "forget-point-commute", "point-history", "departure-advisor", "watch-start", "watch-refresh", "watch-stop", "stop-board", "access-points"}
_POST_PATHS = {"/api/" + action: action for action in _ACTIONS}
_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data: blob: https://tiles.openfreemap.org; "
    "connect-src 'self' https://tiles.openfreemap.org; font-src 'self'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'none'; object-src 'none'; "
    "frame-src 'none'; worker-src 'self'; media-src 'none'"
)


def _reject_constant(_value):
    raise ValueError("Non-finite value")


def _finite_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Number outside supported range")
    return result


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _finish_rejection(connection):
    """Send EOF first, then discard in-flight bytes without interpreting them.

    On Windows, closing with unread upload bytes can reset the connection
    before the client receives a 4xx response. Never wait for a declared
    Content-Length or let a slow sender monopolize the serial server.
    """
    connection.shutdown(socket.SHUT_WR)
    deadline = time.monotonic() + 0.1
    remaining = MAX_JSON_BYTES
    while remaining:
        timeout = deadline - time.monotonic()
        if timeout <= 0:
            break
        connection.settimeout(timeout)
        data = connection.recv(min(remaining, 8192))
        if not data:
            break
        remaining -= len(data)


class _ConsoleHTTPServer(HTTPServer):
    # Do not permit sharing this listening address with another local server.
    allow_reuse_address = False

    def handle_error(self, request, client_address):
        # The default logs raw tracebacks; don't expose request metadata,
        # questions, local paths, or possible provider credentials.
        return


def make_server(index_dir, memory_db, port=8765, service=None):
    """Create a serial HTTPServer bound exclusively to IPv4 loopback.

    Use port=0 to have the OS select a free port. A provided service must expose
    state() and dispatch(action, payload), returning JSON-serializable data.
    Creating this server does not contact external APIs.
    """
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("Port must be an integer between 0 and 65535.")
    token = secrets.token_urlsafe(32)
    token_bytes = token.encode("ascii")
    web_dir = Path(__file__).with_name("web")
    # Load only explicit known local assets; never arbitrary files or a proxy.
    # The optional map renderer/vendor assets may be absent in CLI-only installs.
    assets = {}
    for filename in {value[0] for value in _ASSETS.values()}:
        try:
            path = web_dir / filename
            if path.is_symlink() or (path.parent != web_dir and path.parent.is_symlink()) or not path.is_file():
                raise OSError("Missing regular asset")
            raw = path.read_bytes()
        except OSError:
            if filename in {"index.html", "style.css", "app.js"}:
                raise ValueError("Web console assets are missing.") from None
            continue
        if filename == "index.html":
            placeholder = _PLACEHOLDER.encode("ascii")
            if raw.count(placeholder) != 1:
                raise ValueError("Web console token placeholder is missing or duplicated.")
            raw = raw.replace(placeholder, token_bytes)
        assets[filename] = raw
    if service is None:
        from .console import ConsoleService
        service = ConsoleService(index_dir, memory_db)

    class Handler(BaseHTTPRequestHandler):
        server_version = "TransitSense"
        sys_version = ""
        protocol_version = "HTTP/1.0"

        def setup(self):
            # Partial requests cannot wait indefinitely for their next bytes.
            self.request.settimeout(10)
            super().setup()

        def log_message(self, format, *args):
            return  # No raw URL, header, body, exception or question logs.

        def parse_request(self):
            if not super().parse_request():
                return False
            # Python's BaseHTTPRequestHandler normalizes repeated leading
            # slashes in targets. Serve only the explicit, original paths.
            target = self.requestline.split()[1]
            if target != self.path:
                if self._check_origin_and_host():
                    self._error(404, "Not found.")
                return False
            return True

        def _send(self, status, media_type, body):
            self.close_connection = True
            try:
                self.send_response(status)
                self.send_header("Content-Type", media_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Security-Policy", _CSP)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Connection", "close")
                if status == 405:
                    self.send_header("Allow", "GET, POST")
                self.end_headers()
                if getattr(self, "command", None) != "HEAD":
                    self.wfile.write(body)
                if status >= 400:
                    self.wfile.flush()
                    _finish_rejection(self.connection)
            except OSError:
                # Caller may have closed the browser or disconnected.
                return

        def _json(self, status, payload):
            try:
                raw = json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii")
            except (TypeError, ValueError, OverflowError, RecursionError):
                status = 500
                raw = b'{"status":"error","message":"The console could not format the result."}'
            self._send(status, "application/json; charset=utf-8", raw)

        def _error(self, status, message):
            self._json(status, {"status": "error", "message": message})

        def send_error(self, code, message=None, explain=None):
            # Called by BaseHTTPRequestHandler for malformed HTTP or unsupported
            # methods. Never echo parser errors or requested paths.
            if code == 501:
                if self._check_origin_and_host():
                    self._error(405, "Method not allowed.")
                return
            if code in (414, 431):
                self._error(code, "HTTP request headers or path are too large.")
            else:
                self._error(code, "Invalid HTTP request.")

        def _check_origin_and_host(self):
            headers = getattr(self, "headers", None)
            authority = "127.0.0.1:" + str(self.server.server_address[1])
            if headers is None or headers.get_all("Host", []) != [authority]:
                self._error(403, "This console accepts requests only at its loopback address.")
                return False
            origins = headers.get_all("Origin", [])
            if origins not in ([], ["http://" + authority]):
                self._error(403, "Cross-origin requests are not allowed.")
                return False
            return True

        def _check_token(self):
            supplied = self.headers.get_all(TOKEN_HEADER, [])
            valid = False
            if len(supplied) == 1:
                try:
                    valid = hmac.compare_digest(supplied[0].encode("ascii"), token_bytes)
                except UnicodeError:
                    pass
            if not valid:
                self._error(403, "Missing or invalid console request token.")
            return valid

        def _parse_json_body(self):
            # Reject ambiguous framing, chunked uploads, and duplicate headers.
            if self.headers.get_all("Transfer-Encoding", []):
                self._error(400, "Transfer encoding is not supported.")
                return None
            lengths = self.headers.get_all("Content-Length", [])
            if not lengths:
                self._error(411, "Content-Length is required.")
                return None
            if (len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal()
                    or len(lengths[0]) > 19):
                self._error(400, "Invalid Content-Length.")
                return None
            length = int(lengths[0])
            if length > MAX_JSON_BYTES:
                self._error(413, "JSON request exceeds 64 KiB.")
                return None
            types = self.headers.get_all("Content-Type", [])
            if len(types) != 1 or types[0].split(";", 1)[0].strip().lower() != "application/json":
                self._error(415, "Content-Type must be application/json.")
                return None
            try:
                raw = self.rfile.read(length)
            except OSError:
                self._error(400, "Incomplete JSON request body.")
                return None
            if len(raw) != length:
                self._error(400, "Incomplete JSON request body.")
                return None
            try:
                payload = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant,
                                     parse_float=_finite_float,
                                     object_pairs_hook=_unique_object)
            except (ValueError, UnicodeError, RecursionError):
                self._error(400, "Request body must be valid UTF-8 JSON.")
                return None
            if not isinstance(payload, dict):
                self._error(400, "Request body must be a JSON object.")
                return None
            return payload

        def _call(self, operation):
            try:
                result = operation()
            except ValueError:
                # Do not echo raw exception strings: local paths, arbitrary
                # model text and credentials might appear in them. Services may
                # return their own explicitly curated validation messages.
                self._error(400, "Invalid request. Check the selected fields and try again.")
            except Exception:
                self._error(500, "The console could not complete this operation.")
            else:
                self._json(200, result)

        def do_GET(self):
            if not self._check_origin_and_host():
                return
            if self.path in _ASSETS:
                filename, media_type = _ASSETS[self.path]
                if filename in assets:
                    self._send(200, media_type, assets[filename])
                else:
                    self._error(404, "Not found.")
            elif self.path == "/api/state":
                if self._check_token():
                    self._call(service.state)
            elif self.path in _POST_PATHS:
                self._error(405, "Method not allowed.")
            else:
                self._error(404, "Not found.")

        def _client_closed(self):
            """Probe a fully consumed request without reading from the socket."""
            try:
                ready, _, _ = select.select([self.connection], [], [], 0)
                return bool(ready) and not self.connection.recv(1, socket.MSG_PEEK)
            except (OSError, ValueError):
                return True

        def do_POST(self):
            if not self._check_origin_and_host():
                return
            action = _POST_PATHS.get(self.path)
            if action is None:
                self._error(405 if self.path in _ASSETS or self.path == "/api/state" else 404,
                            "Method not allowed." if self.path in _ASSETS or self.path == "/api/state" else "Not found.")
                return
            if not self._check_token():
                return
            payload = self._parse_json_body()
            if payload is not None:
                # Only an opt-in, read-only lookup can be cancelled by EOF.
                # Raw clients may legitimately half-close their write side.
                if (action in ("recommend", "nearby") and
                        self.headers.get_all("X-TransitSense-Cancel-On-Close", []) == ["1"]):
                    with search_limits.cancel_when(self._client_closed):
                        self._call(lambda: service.dispatch(action, payload))
                else:
                    self._call(lambda: service.dispatch(action, payload))

        def do_OPTIONS(self):
            if self._check_origin_and_host():
                self._error(405, "Method not allowed.")

        def do_HEAD(self):
            if self._check_origin_and_host():
                self._error(405, "Method not allowed.")

    # HTTPServer is deliberately serial; there are no concurrent service
    # mutations to lock and no worker threads to terminate on Ctrl+C.
    return _ConsoleHTTPServer(("127.0.0.1", port), Handler)


def serve(index_dir, memory_db, port=8765):
    """Start the local console until Ctrl+C; never offer a public bind option."""
    with make_server(index_dir, memory_db, port) as server:
        print("TransitSense local console: http://127.0.0.1:" + str(server.server_address[1]) + "/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
