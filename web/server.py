"""Local web front-end server for SmartLang (Phase 10, D-050 to D-054).

Standard library only. Listens on 127.0.0.1 (never on other interfaces), writes nothing to
disk, and turns every unexpected exception into a 500 JSON reply without a traceback.

Usage: python web/server.py [--port 8000]
"""
import argparse
import json
import os
import socketserver
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

sys.dont_write_bytecode = True   # "nothing is written to disk": no __pycache__ from this run
# `python web/server.py` puts web/ (not the repo root) on sys.path, so add the root first.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from web.api import compile_source  # noqa: E402

HOST = "127.0.0.1"
DEFAULT_PORT = 8000
MAX_BODY = 256 * 1024
MAX_DRAIN = 1024 * 1024          # read (and discard) an oversized body up to this size
# Deep programs recurse about 1000 Python frames; the default thread stack on macOS is too
# small for that, so worker threads get a larger one (D-052).
THREAD_STACK_BYTES = 64 * 1024 * 1024
STATIC_DIR = os.path.join(ROOT, "web", "static")
SAMPLES_DIR = os.path.join(ROOT, "samples")
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8"}
SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'self'; script-src 'self'; style-src 'self'; "
                                "img-src 'self' blob:; object-src 'none'; base-uri 'none'; "
                                "form-action 'none'; frame-ancestors 'none'"),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


class RequestRejected(Exception):
    """A client mistake that becomes a JSON error reply with this status code."""

    def __init__(self, status: int, message: str) -> None:
        """Remember the HTTP status and the one-line message for the client."""
        super().__init__(message)
        self.status = status
        self.message = message


def listed_file(directory: str, name: str, suffixes: tuple[str, ...]) -> str | None:
    """Return the path of `name` only if it is a regular file listed in `directory`.

    The name must match a directory entry exactly, so `..`, `/` and encoded tricks never
    resolve to anything outside the folder (whitelist, not path cleaning).
    """
    if name not in os.listdir(directory) or not name.endswith(suffixes):
        return None
    path = os.path.join(directory, name)
    return path if os.path.isfile(path) else None


def sample_names() -> list[str]:
    """Every `.sl` file in samples/, sorted (the old PNG in that folder is not a sample)."""
    return sorted(n for n in os.listdir(SAMPLES_DIR)
                  if n.endswith(".sl") and os.path.isfile(os.path.join(SAMPLES_DIR, n)))


def parse_compile_body(raw: bytes) -> tuple[str, bool]:
    """Validate `{"source": "...", "svg": true}`; return (source, with_svg) or raise 400."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise RequestRejected(400, "body is not valid UTF-8 JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("source"), str):
        raise RequestRejected(400, "JSON body must be an object with a string 'source'")
    with_svg = data.get("svg", True)
    if not isinstance(with_svg, bool):
        raise RequestRejected(400, "'svg' must be true or false")
    return data["source"], with_svg


class Handler(BaseHTTPRequestHandler):
    """Routes: GET /, /static/<file>, /api/samples, /api/samples/<name>; POST /api/compile."""

    server_version = "SmartLangWeb/1.0"
    timeout = 10   # seconds per socket read, so a stalled client cannot hold a thread forever

    def do_GET(self) -> None:
        """Dispatch a GET request through the safety wrapper."""
        self.handle_safely(self.route_get)

    def do_POST(self) -> None:
        """Dispatch a POST request through the safety wrapper."""
        self.handle_safely(self.route_post)

    def handle_safely(self, route) -> None:
        """Run one route; client mistakes become 4xx, anything else a 500 without traceback."""
        try:
            route()
        except RequestRejected as exc:
            self.send_json(exc.status, {"error": exc.message})
        except Exception:   # never crash, never leak a traceback to the client
            self.close_connection = True
            try:
                self.send_json(500, {"error": "internal server error"})
            except Exception:
                pass   # the client is already gone; nothing more can be done

    def route_get(self) -> None:
        """GET routes; unknown paths are 404."""
        path = unquote(urlsplit(self.path).path)
        if path in ("/", "/index.html"):
            self.send_file(os.path.join(STATIC_DIR, "index.html"))
        elif path.startswith("/static/"):
            self.send_static(path[len("/static/"):])
        elif path == "/api/samples":
            self.send_json(200, {"samples": sample_names()})
        elif path.startswith("/api/samples/"):
            self.send_sample(path[len("/api/samples/"):])
        else:
            self.not_found()

    def route_post(self) -> None:
        """POST /api/compile is the only POST route; other paths are 404."""
        if urlsplit(self.path).path != "/api/compile":
            self.not_found()
            return
        source, with_svg = parse_compile_body(self.read_body())
        self.send_json(200, compile_source(source, with_svg=with_svg))

    def read_body(self) -> bytes:
        """Read the request body after checking Content-Length (400 or 413 on problems)."""
        header = self.headers.get("Content-Length")
        if header is None or not header.strip().isdigit():
            raise RequestRejected(400, "a numeric Content-Length header is required")
        length = int(header)
        if length > MAX_BODY:
            self.discard_body(length)
            raise RequestRejected(413, f"body is larger than {MAX_BODY // 1024} KB")
        return self.rfile.read(length)

    def discard_body(self, length: int) -> None:
        """Drain a moderately oversized body so the client can read the 413 reply."""
        self.close_connection = True
        remaining = length if length <= MAX_DRAIN else 0
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 64 * 1024))
            if not chunk:
                break
            remaining -= len(chunk)

    def send_static(self, name: str) -> None:
        """One whitelisted file from web/static, or 404."""
        path = listed_file(STATIC_DIR, name, tuple(CONTENT_TYPES))
        if path is None:
            self.not_found()
            return
        self.send_file(path)

    def send_sample(self, name: str) -> None:
        """One whitelisted sample as `{"name", "source"}`, newlines kept as stored."""
        path = listed_file(SAMPLES_DIR, name, (".sl",))
        if path is None:
            self.not_found()
            return
        with open(path, encoding="utf-8", newline="") as handle:
            self.send_json(200, {"name": name, "source": handle.read()})

    def send_file(self, path: str) -> None:
        """Send one static file with its content type."""
        with open(path, "rb") as handle:
            body = handle.read()
        self.send_bytes(200, CONTENT_TYPES[os.path.splitext(path)[1]], body)

    def not_found(self) -> None:
        """404 as JSON."""
        self.send_json(404, {"error": "not found"})

    def send_json(self, status: int, data: dict) -> None:
        """Send `data` as a JSON reply."""
        body = json.dumps(data).encode("utf-8")
        self.send_bytes(status, "application/json; charset=utf-8", body)

    def send_bytes(self, status: int, content_type: str, body: bytes) -> None:
        """Write status, the security headers and the body."""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        """Log one line per request to stderr unless the server is quiet (tests)."""
        if not getattr(self.server, "quiet", False):
            super().log_message(format, *args)


class LocalServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that skips reverse DNS on startup and logs errors in one line."""

    daemon_threads = True

    def server_bind(self) -> None:
        """Bind on 127.0.0.1 without calling socket.getfqdn() (no network/DNS lookup)."""
        socketserver.TCPServer.server_bind(self)
        self.server_name = HOST
        self.server_port = self.server_address[1]

    def handle_error(self, request, client_address) -> None:
        """Called for exceptions outside the route handlers (e.g. a reset connection)."""
        if not getattr(self, "quiet", False):
            print(f"connection error from {client_address[0]}: {sys.exc_info()[1]!r}",
                  file=sys.stderr)


def make_server(port: int = DEFAULT_PORT, quiet: bool = False) -> LocalServer:
    """Create (not start) the server on 127.0.0.1:`port`; port 0 picks a free port.

    The thread stack size is set here, so tests that call make_server get it too (D-052).
    """
    threading.stack_size(THREAD_STACK_BYTES)
    server = LocalServer((HOST, port), Handler)
    server.quiet = quiet
    return server


def parse_port(argv: list[str]) -> int:
    """Read the optional `--port N` argument (1 to 65535)."""
    parser = argparse.ArgumentParser(description="SmartLang local web front-end")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"port on {HOST} (default {DEFAULT_PORT})")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    return args.port


def main(argv: list[str]) -> int:
    """Start the server and serve until Ctrl+C; exit 2 if the port cannot be used."""
    port = parse_port(argv)
    try:
        server = make_server(port)
    except OSError as exc:
        print(f"error: cannot listen on {HOST}:{port}: {exc.strerror or exc}", file=sys.stderr)
        return 2
    print(f"SmartLang web front-end on http://{HOST}:{port}  (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
