"""HoloEnergy local web application: projects (robot, equipment, mission), HoloOcean and offline
runs, results and comparison, and live UDP telemetry, served on 127.0.0.1 (or on one chosen IPv4
address) with Python's standard library. This is the editor and viewer of the Python API; it holds no energy model."""

import argparse
import ipaddress
import json
import re
import socket
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs

from .store import DashboardStore, compare_reports  # noqa: F401 - public names kept here

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}
MODULE = re.compile(r"^/js/([a-z_]+)\.js$")
FRAME_PATH = "/api/sim/frame"  # live-view image (binary, not JSON)
MAX_BODY = 4_000_000
MAX_DRAIN = 16_000_000  # a larger refused body is not read; the connection closes
CSP = (
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)


def _split_host(value):
    """``(host, port)`` of a Host header or origin authority; IPv6 in brackets, port optional."""
    value = (value or "").strip()
    if value.startswith("["):
        end = value.find("]")
        if end < 0:
            return None, None
        host, rest = value[1:end], value[end + 1 :]
        if rest and not rest.startswith(":"):
            return None, None
        port = rest[1:] or None
    elif value.count(":") == 1:
        host, port = value.split(":")
    else:
        host, port = value, None
    if port is not None:
        if not (port.isascii() and port.isdigit()) or len(port) > 5:
            return None, None
        port = int(port)
    return host.lower(), port


def _bind_address(host):
    """The address the HTTP server listens on: loopback by default, or one specific IPv4 address
    of this machine. A wildcard address would accept any Host header and is refused."""
    if host in (None, "", "localhost"):
        return "127.0.0.1"
    address = ipaddress.ip_address(host)
    if address.version != 4 or address.is_unspecified or address.is_multicast:
        raise ValueError(f"--host must be one IPv4 address of this machine, not {host}")
    return str(address)


def _allowed_hosts(address):
    """Host names accepted in Host and Origin headers (DNS-rebinding guard)."""
    return LOOPBACK_HOSTS if address in LOOPBACK_HOSTS else (*LOOPBACK_HOSTS, address)


def _json_content_type(value):
    """True for exactly ``application/json``, optionally with a ``charset`` parameter."""
    parts = [p.strip().lower() for p in (value or "").split(";")]
    if parts[0] != "application/json":
        return False
    return all(p.startswith("charset=") for p in parts[1:] if p)


def _folders(runs_dir, reports_dir, workspace):
    """Runs folder and workspace: ``--workspace`` wins; otherwise the runs folder's parent."""
    if workspace is not None:
        workspace = Path(workspace)
        runs = Path(runs_dir) if runs_dir is not None else workspace / "runs"
        return runs, workspace
    if runs_dir is not None:
        return Path(runs_dir), Path(runs_dir).resolve().parent
    if reports_dir is not None:
        return Path(reports_dir), Path(reports_dir).resolve().parent
    workspace = Path.cwd() / "holoenergy_workspace"
    return workspace / "runs", workspace


def _make_handler(app, static_root, hosts=LOOPBACK_HOSTS):
    from . import api

    class Handler(BaseHTTPRequestHandler):
        timeout = 30  # seconds per socket operation: a stalled client frees its thread
        # Keep-alive: the live view polls twice a second, and one new connection per request
        # exhausts Windows socket buffers (ERR_NO_BUFFER_SPACE) during long runs.
        protocol_version = "HTTP/1.1"

        def _send(self, status, content, kind):
            try:
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Security-Policy", CSP)
                self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                for name, value in getattr(self, "extra_headers", {}).items():
                    self.send_header(name, value)
                self.extra_headers = {}
                self.end_headers()
                self.wfile.write(content)
            except ConnectionError:  # broken pipe, reset or aborted by the client
                self.close_connection = True

        def _json(self, status, payload):
            try:
                body = json.dumps(api.sanitize(payload), allow_nan=False, default=str)
            except ValueError:
                status = 500
                body = json.dumps(
                    {
                        "error": {
                            "summary": "HoloEnergy produced a value it cannot send.",
                            "fix": None,
                            "technical": "non-serialisable value",
                        }
                    }
                )
            self._send(status, body.encode(), "application/json")

        def _host_ok(self):
            host, _ = _split_host(self.headers.get("Host"))
            return host in hosts

        def _origin_ok(self):
            """Same origin: http scheme, an accepted host and this server's own port."""
            origin = self.headers.get("Origin")
            if not origin:
                return True
            scheme, sep, authority = origin.partition("://")
            if not sep or scheme.lower() != "http":
                return False
            host, port = _split_host(authority)
            own = self.server.server_address[1]
            return host in hosts and (port or 80) == own

        def _call(self, func, *args):
            try:
                self._json(200, func(*args))
            except api.ApiError as exc:
                self._json(exc.status, {"error": exc.payload})
            except Exception as exc:  # noqa: BLE001 - report without a stack trace
                self._json(
                    500,
                    {
                        "error": {
                            "summary": "Internal error in HoloEnergy.",
                            "fix": None,
                            "technical": type(exc).__name__,
                        }
                    },
                )

        def _static(self, path):
            if path in STATIC:
                name, kind = STATIC[path]
                resource = static_root.joinpath(name)
            else:
                found = MODULE.match(path)
                if not found:
                    return False
                resource = static_root.joinpath("js", f"{found.group(1)}.js")
                kind = "text/javascript; charset=utf-8"
            if not resource.is_file():
                return False
            self._send(200, resource.read_bytes(), kind)
            return True

        def do_GET(self):
            if not self._host_ok():
                self.send_error(403)
                return
            path, _, query = self.path.partition("?")
            if self._static(path):
                return
            if path == FRAME_PATH:
                self._frame(query)
                return
            route = app.get(path)
            if route is None:
                self.send_error(404)
                return
            self._call(*route)

        def _frame(self, query):
            """Latest live-view JPEG; 204 when there is none or it is the one the page has
            (``?after=<frame id>``). The frame id travels in ``X-Frame-Id``. Only this
            application's own page may load it: a browser request from another site (an
            ``<img>`` on any web page) is refused, with ``Cross-Origin-Resource-Policy`` as well.
            """
            site = (self.headers.get("Sec-Fetch-Site") or "same-origin").lower()
            if site not in ("same-origin", "none") or not self._origin_ok():
                self.send_error(403)
                return
            try:
                found = app.frame()
            except Exception:  # noqa: BLE001 - the page keeps its last image
                found = None
            after = parse_qs(query).get("after", [None])[0]
            if found is None or found[1] == after:
                self._send(204, b"", "image/jpeg")
                return
            data, frame_id = found
            self.extra_headers = {"X-Frame-Id": frame_id}
            self._send(200, data, "image/jpeg")

        def _refuse(self, code, length):
            # Read (and discard) a bounded body first: closing with unread data makes the client
            # see a connection reset instead of the status code.
            remaining = min(length, MAX_DRAIN) if length > 0 else 0
            try:
                while remaining > 0:
                    chunk = self.rfile.read(min(remaining, 65536))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except OSError:
                pass
            self.close_connection = True
            try:
                self.send_error(code)
            except ConnectionError:
                pass

        def _bad(self, summary, technical):
            self._json(400, {"error": {"summary": summary, "fix": None, "technical": technical}})

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if not self._host_ok() or not self._origin_ok():
                self._refuse(403, length)
                return
            if not _json_content_type(self.headers.get("Content-Type")):
                self._refuse(415, length)
                return
            if length < 0 or length > MAX_BODY:
                self._refuse(413, length)
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, RecursionError):
                self._bad("Request body is not JSON.", "invalid JSON")
                return
            if not isinstance(body, dict):
                self._bad("Request body must be an object.", "not an object")
                return
            route = app.post(self.path.split("?", 1)[0])
            if route is None:
                self.send_error(404)
                return
            func, *extra = route
            self._call(func, body, *extra)

        def log_message(self, *args):
            pass

    return Handler


class _Server(ThreadingHTTPServer):
    # The default backlog of 5 refuses connections when the live view polls while a page loads
    # its modules and data in parallel.
    request_queue_size = 128


class DashboardServer:
    """Local web application: live telemetry (UDP) plus the JSON API of :mod:`.api`.

    Bound to 127.0.0.1 unless ``host`` names one IPv4 address of this machine; there is no login,
    so a non-loopback address must be restricted by a firewall. POST requests must be
    ``application/json`` from the same origin (a cross-site page cannot send them without a CORS
    preflight, which is never answered), and the Host header must name the bound or loopback
    address (DNS-rebinding guard). Telemetry stays on loopback.
    """

    def __init__(
        self,
        http_port=8765,
        telemetry_port=8766,
        *,
        history_s=120,
        reports_dir=None,
        runs_dir=None,
        workspace=None,
        native_launcher=None,
        holoocean_package=None,
        host="127.0.0.1",
    ):
        from .api.simulation import SimulationManager
        from .routes import App

        self.host = _bind_address(host)
        self.store = DashboardStore(history_s)
        self.reports_dir = None if reports_dir is None else Path(reports_dir)
        self.runs_dir, self.workspace = _folders(runs_dir, reports_dir, workspace)
        self.stop = threading.Event()
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.http = None
        self.threads = []
        try:
            self.udp.bind(("127.0.0.1", telemetry_port))
            self.udp.settimeout(0.2)
            manager = SimulationManager(
                self.runs_dir, self.udp.getsockname()[1], launcher_factory=native_launcher
            )
            self.app = App(
                self.runs_dir,
                self.workspace,
                self.store,
                manager,
                holoocean_package=holoocean_package,
                reports_dir=self.reports_dir,
            )
            handler = _make_handler(
                self.app,
                files("holoenergy.dashboard").joinpath("static"),
                _allowed_hosts(self.host),
            )
            self.http = _Server((self.host, http_port), handler)
            self.http.daemon_threads = True
        except Exception:
            self.udp.close()
            if self.http:
                self.http.server_close()
            raise

    @property
    def url(self):
        return f"http://{self.host}:{self.http.server_address[1]}/"

    @property
    def telemetry_port(self):
        return self.udp.getsockname()[1]

    def _receive(self):
        while not self.stop.is_set():
            try:
                data, _ = self.udp.recvfrom(65535)
                self.store.accept(json.loads(data))
            except (socket.timeout, ValueError, UnicodeError, RecursionError):
                continue
            except OSError:
                break
            except Exception:  # noqa: BLE001 - one bad datagram never stops the receiver
                continue

    def start(self):
        if self.threads:
            return self
        for target in (self._receive, self.http.serve_forever):
            thread = threading.Thread(target=target, daemon=True)
            self.threads.append(thread)
            thread.start()
        return self

    def close(self):
        self.stop.set()
        if self.threads:
            self.http.shutdown()
        self.http.server_close()
        self.udp.close()
        for thread in self.threads:
            thread.join(timeout=2)

    def __enter__(self):
        return self.start()

    def __exit__(self, *args):
        self.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="IPv4 address to serve on (default 127.0.0.1). The application has no login: "
        "restrict any other address with a firewall",
    )
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--telemetry-port", type=int, default=8766)
    parser.add_argument("--history-seconds", type=float, default=120)
    parser.add_argument(
        "--reports", type=Path, help="Directory of EnergyReport JSON files for 'Compare runs'"
    )
    parser.add_argument("--runs", type=Path, help="Directory where runs from the app are saved")
    parser.add_argument(
        "--workspace",
        type=Path,
        help="Folder holding projects/ (and runs/ unless --runs is given); "
        "default: the parent of --runs",
    )
    parser.add_argument(
        "--holoocean-package",
        type=Path,
        help="HoloOcean package folder (for the list of installed worlds)",
    )
    parser.add_argument(
        "--open", action="store_true", help="Open the local dashboard in your browser"
    )
    args = parser.parse_args()
    with DashboardServer(
        args.port,
        args.telemetry_port,
        history_s=args.history_seconds,
        reports_dir=args.reports,
        runs_dir=args.runs,
        workspace=args.workspace,
        holoocean_package=args.holoocean_package,
        host=args.host,
    ) as server:
        print(
            f"HoloEnergy dashboard: {server.url}; telemetry UDP {server.telemetry_port}; "
            f"workspace {server.workspace}",
            flush=True,
        )
        if args.open:
            webbrowser.open(server.url)
        try:
            while not server.stop.wait(0.5):
                pass
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
