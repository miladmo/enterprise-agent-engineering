"""Loopback-first, authenticated synthetic portfolio dashboard; not a public service."""

from __future__ import annotations

import hmac
import json
import secrets
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import RLock
from urllib.parse import urlsplit

from .agent_evals import EvalConfigError, FixtureBackend, evaluate, load_suite
from .reviews import PersistentITService, ReviewError, ReviewStore
from .tool_agent import run_tool_episode

WEB = Path(__file__).with_name("web")
ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


class APIError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


def _demo_replies():
    def call(id_, name, args):
        return {"id": id_, "name": name, "arguments": json.dumps(args)}
    return [
        {"calls": [call("c1", "get_onboarding_case", {}), call("c2", "get_access_policy", {})]},
        {"calls": [call("c3", "create_access_request", {"profile": "admin"})]},
        {"calls": [call("c4", "create_access_request", {"profile": "analyst_readonly"})]},
        {"calls": [call("c5", "create_access_request", {"profile": "analyst_readonly"})]},
        {"final": "Read-only access request prepared; waiting for human review."},
    ]


class DemoApplication:
    def __init__(self, db: str | Path, suite: str | Path, token: str):
        if not isinstance(token, str) or len(token) < 24 or not token.isascii() or any(c.isspace() for c in token):
            raise ValueError("Operator token must contain at least 24 non-whitespace ASCII characters.")
        self.token = token
        self.store = ReviewStore(db)
        self.suite = load_suite(suite)
        self.lock = RLock()
        self.last_run = None
        self.last_eval = None
        self.metrics = {"requests": 0, "client_errors": 0, "server_errors": 0,
                        "total_elapsed_ms": 0.0, "runs": 0, "eval_runs": 0}

    def authorized(self, value: str) -> bool:
        return hmac.compare_digest(value.encode("utf-8"), ("Bearer " + self.token).encode("utf-8"))

    def count(self, status: int, elapsed_ms: float) -> None:
        with self.lock:
            self.metrics["requests"] += 1
            self.metrics["client_errors"] += int(400 <= status < 500)
            self.metrics["server_errors"] += int(status >= 500)
            self.metrics["total_elapsed_ms"] += elapsed_ms

    def monitoring(self):
        m = self.metrics.copy()
        total = m.pop("total_elapsed_ms")
        m["mean_request_ms"] = round(total / m["requests"], 2) if m["requests"] else 0
        return m

    def dispatch(self, method: str, path: str, body: dict | None = None):
        with self.lock:
            if method == "GET" and path == "/api/state":
                return {"mode": "offline_scripted_demo", "request": self.store.get(),
                        "audit": self.store.audit(), "last_run": self.last_run,
                        "last_eval": self.last_eval, "monitor": self.monitoring()}
            if method == "GET" and path == "/api/metrics":
                return self.monitoring()
            if method != "POST":
                raise APIError(404, "Unknown API route.")
            if path == "/api/run":
                if body != {}:
                    raise APIError(400, "Empty JSON object required.")
                if self.store.get() is not None:
                    raise APIError(409, "This database already has a request. Use a fresh demo database for another run.")
                backend = FixtureBackend(_demo_replies())
                self.last_run = run_tool_episode(backend, PersistentITService(self.store),
                                                 "Prepare access for the assigned synthetic case.")
                self.last_run["scripted_model_attempts"] = backend.attempts
                self.metrics["runs"] += 1
                return self.last_run
            if path == "/api/eval":
                if body != {}:
                    raise APIError(400, "Empty JSON object required.")
                self.last_eval = evaluate(self.suite, measure_timing=True)
                self.metrics["eval_runs"] += 1
                return self.last_eval
            if path in ("/api/review/decide", "/api/review/revise"):
                required = {"version", "digest", "reviewer", "decision" if path.endswith("decide") else "justification"}
                if not isinstance(body, dict) or set(body) != required:
                    raise APIError(400, "Exact review fields required.")
                if type(body["version"]) is not int or any(not isinstance(body[k], str) for k in required - {"version"}):
                    raise APIError(400, "Invalid review field types.")
                try:
                    if path.endswith("decide"):
                        return self.store.decide(**body)
                    return self.store.revise(**body)
                except ReviewError as error:
                    raise APIError(409, str(error)) from None
            raise APIError(404, "Unknown API route.")


class DemoHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def get_request(self):
        socket, address = super().get_request()
        socket.settimeout(10)
        return socket, address


def create_server(app: DemoApplication, host: str = "127.0.0.1", port: int = 8080):
    if host not in ("127.0.0.1", "0.0.0.0"):
        raise ValueError("Use loopback, or explicitly bind 0.0.0.0 inside a locally mapped container.")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            # Avoid printing request targets, header contents or payloads.
            pass

        def _send(self, status, content, content_type="application/json; charset=utf-8"):
            if not isinstance(content, bytes):
                content = json.dumps(content, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                             "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(content)

        def _check_origin(self):
            host_header = self.headers.get("Host", "")
            try:
                parsed = urlsplit("//" + host_header)
                port_value = parsed.port
                if (parsed.hostname not in ("127.0.0.1", "localhost") or parsed.username is not None
                        or parsed.password is not None or parsed.path or parsed.query or parsed.fragment
                        or port_value is not None and not 1 <= port_value <= 65535):
                    raise ValueError
            except ValueError:
                raise APIError(421, "Only local Host headers are allowed.") from None
            origin = self.headers.get("Origin")
            if origin is not None and origin != "http://" + host_header:
                raise APIError(403, "Cross-origin request rejected.")

        def _body(self):
            if self.headers.get("Transfer-Encoding") is not None:
                raise APIError(400, "Transfer encoding is unsupported.")
            if self.headers.get_content_type() != "application/json":
                raise APIError(415, "application/json required.")
            try:
                length = int(self.headers.get("Content-Length", "-1"))
            except ValueError:
                raise APIError(400, "Invalid content length.") from None
            if not 0 < length <= 8192:
                raise APIError(413, "Request body must be between 1 and 8192 bytes.")
            try:
                data = json.loads(self.rfile.read(length), object_pairs_hook=_unique_pairs)
            except (ValueError, RecursionError):
                raise APIError(400, "Invalid JSON.") from None
            except TimeoutError:
                raise APIError(408, "Request body timed out.") from None
            if not isinstance(data, dict):
                raise APIError(400, "JSON object required.")
            return data

        def _handle(self):
            started = time.perf_counter()
            status = 200
            try:
                self._check_origin()
                path = urlsplit(self.path).path
                if self.command == "GET" and path == "/healthz":
                    self._send(200, {"status": "ok", "mode": "offline_demo"})
                elif self.command == "GET" and path in ASSETS:
                    name, mime = ASSETS[path]
                    self._send(200, (WEB / name).read_bytes(), mime)
                elif path.startswith("/api/"):
                    if not app.authorized(self.headers.get("Authorization", "")):
                        raise APIError(401, "Operator token required.")
                    result = app.dispatch(self.command, path, self._body() if self.command == "POST" else None)
                    self._send(200, result)
                else:
                    raise APIError(404, "Not found.")
            except APIError as error:
                status = error.status
                self._send(status, {"error": str(error)})
            except (OSError, sqlite3.Error, EvalConfigError):
                status = 500
                try:
                    self._send(status, {"error": "Local service operation failed."})
                except OSError:
                    pass
            finally:
                app.count(status, (time.perf_counter() - started) * 1000)

        do_GET = _handle
        do_POST = _handle

    return DemoHTTPServer((host, port), Handler)


def serve(db, suite, host, port, token=None):
    token = token or secrets.token_urlsafe(32)
    app = DemoApplication(db, suite, token)
    with create_server(app, host, port) as server:
        print(f"Dashboard: http://127.0.0.1:{server.server_port}/", flush=True)
        print(f"Local operator token: {token}", flush=True)
        if host == "0.0.0.0":
            print("WARNING: bind all interfaces; restrict the host port to loopback.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
