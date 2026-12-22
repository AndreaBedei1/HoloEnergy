"""Localhost UDP control and status channels between the launcher and a native runner.

Every datagram is a UTF-8 JSON object carrying the per-job random ``token``. A datagram with a
wrong or missing token, from a non-loopback address, larger than :data:`MAX_DATAGRAM`, not
JSON (including pathologically nested JSON) or with an invalid command is counted as rejected
and dropped; no datagram can stop the receiving thread. Commands (launcher -> runner)::

    {"token": T, "type": "manual", "seq": 17, "axes": {"surge": 0.5, "sway": 0, "heave": 0, "yaw": 0}}
    {"token": T, "type": "state", "component": "light_1", "state": "ACTIVE"}
    {"token": T, "type": "stop"}
    {"token": T, "type": "heartbeat"}

``seq`` (optional, integer) orders manual commands: a manual command whose ``seq`` is not
larger than the last accepted one is dropped (UDP may reorder). Status (runner -> launcher,
~2 Hz and on every state change)::

    {"token": T, "type": "status", "state": "running", "sim_time_s": 12.3, "phase": "transit",
     "control": {"port": 50123, ...}, "last_error": null, ...}
"""

from __future__ import annotations

import hmac
import json
import queue
import secrets
import socket
import threading
import time

from .manual import ManualInputError, validate_axes

MAX_DATAGRAM = 8192
MAX_NAME = 64
MAX_STATUS_TEXT = 200
COMMAND_TYPES = ("manual", "state", "stop", "heartbeat")
LOOPBACK = "127.0.0.1"


class ProtocolError(ValueError):
    """A datagram is not a valid, authenticated message."""


def new_token():
    return secrets.token_urlsafe(24)


def encode(message, token):
    data = json.dumps({**message, "token": token}, allow_nan=False).encode("utf-8")
    if len(data) > MAX_DATAGRAM:
        raise ProtocolError("message too large")
    return data


def _token_matches(supplied, token):
    if not isinstance(supplied, str):
        return False
    # bytes comparison: compare_digest refuses non-ASCII str (TypeError)
    return hmac.compare_digest(supplied.encode("utf-8"), token.encode("utf-8"))


def authenticate(data, token):
    """Decoded message without its token; raises ProtocolError unless the token matches."""
    if len(data) > MAX_DATAGRAM:
        raise ProtocolError("datagram too large")
    try:
        message = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ProtocolError("datagram is not JSON") from exc
    if not isinstance(message, dict):
        raise ProtocolError("datagram is not a JSON object")
    if not _token_matches(message.pop("token", None), token):
        raise ProtocolError("missing or wrong token")
    return message


def _name(value, what):
    if not isinstance(value, str) or not value or len(value) > MAX_NAME:
        raise ProtocolError(f"{what} must be a nonempty string of at most {MAX_NAME} characters")
    return value


def validate_command(message):
    """Normalised command mapping; raises ProtocolError for an invalid command."""
    kind = message.get("type")
    if kind not in COMMAND_TYPES:
        raise ProtocolError(f"command type must be one of {list(COMMAND_TYPES)}")
    if kind == "manual":
        try:
            command = {"type": "manual", "axes": validate_axes(message.get("axes"))}
        except ManualInputError as exc:
            raise ProtocolError(str(exc)) from exc
        seq = message.get("seq")
        if seq is not None:
            if isinstance(seq, bool) or not isinstance(seq, int) or not 0 <= seq < 2**63:
                raise ProtocolError("seq must be a non-negative integer")
            command["seq"] = seq
        return command
    if kind == "state":
        component = _name(message.get("component"), "component")
        state = _name(message.get("state"), "state")
        if state != state.upper():
            raise ProtocolError("state command needs an uppercase state name")
        return {"type": "state", "component": component, "state": state}
    return {"type": kind}


def from_loopback(address):
    return address[0] == LOOPBACK


class _Receiver:
    """Bound loopback UDP socket with a background thread that authenticates datagrams."""

    def __init__(self, token, handler):
        self.token = token
        self.handler = handler
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind((LOOPBACK, 0))
        self.socket.settimeout(0.2)
        self.port = self.socket.getsockname()[1]
        self.accepted = self.rejected = 0
        self.last_rejection = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _reject(self, reason):
        self.rejected += 1
        self.last_rejection = str(reason)[:MAX_STATUS_TEXT]

    def _receive_one(self):
        try:
            data, address = self.socket.recvfrom(MAX_DATAGRAM + 1)
        except (TimeoutError, socket.timeout):
            return
        except OSError as exc:  # e.g. WSAEMSGSIZE for an oversized datagram
            if not self._stop.is_set():
                self._reject(f"receive error: {exc.__class__.__name__}")
            return
        if not from_loopback(address):
            self._reject("non-loopback sender")
            return
        try:
            self.handler(authenticate(data, self.token))
            self.accepted += 1
        except ProtocolError as exc:
            self._reject(exc)
        except Exception as exc:  # noqa: BLE001 - no datagram may stop the channel
            self._reject(f"invalid datagram ({type(exc).__name__})")

    def _loop(self):
        while not self._stop.is_set():
            self._receive_one()

    @property
    def alive(self):
        return self._thread.is_alive()

    def close(self):
        self._stop.set()
        self._thread.join(timeout=2)
        self.socket.close()


class ControlServer(_Receiver):
    """Runner side: validated commands are queued; ``stop`` also sets :attr:`stop_requested`."""

    def __init__(self, token):
        self.commands = queue.Queue()
        self.stop_requested = threading.Event()
        self.last_heartbeat = None
        self._last_seq = -1
        super().__init__(token, self._accept)

    def _accept(self, message):
        command = validate_command(message)
        now = time.monotonic()
        if command["type"] == "heartbeat":
            self.last_heartbeat = now
            return
        if command["type"] == "manual" and "seq" in command:
            if command["seq"] <= self._last_seq:
                raise ProtocolError("stale manual command (seq not increasing)")
            self._last_seq = command["seq"]
        if command["type"] == "stop":
            self.stop_requested.set()
        # Receive time (monotonic) lets the manual watchdog age commands queued before use.
        self.commands.put({**command, "received_s": now})

    def drain(self):
        items = []
        while True:
            try:
                items.append(self.commands.get_nowait())
            except queue.Empty:
                return items

    def counters(self):
        return {
            "port": self.port,
            "accepted": self.accepted,
            "rejected": self.rejected,
            "last_rejection": self.last_rejection,
        }


class StatusReceiver(_Receiver):
    """Launcher side: keeps the latest authenticated status message."""

    def __init__(self, token):
        self.latest = None
        self.lock = threading.Lock()
        super().__init__(token, self._accept)

    def _accept(self, message):
        if message.get("type") != "status":
            raise ProtocolError("expected a status message")
        with self.lock:
            self.latest = message

    def snapshot(self):
        with self.lock:
            return None if self.latest is None else dict(self.latest)


def fit_status(message):
    """Status message that always fits one datagram: long strings are truncated."""
    out = {}
    for key, value in message.items():
        if isinstance(value, str) and len(value) > MAX_STATUS_TEXT:
            value = value[: MAX_STATUS_TEXT - 3] + "..."
        out[key] = value
    if len(json.dumps(out, default=str)) > MAX_DATAGRAM - 200:
        keep = ("type", "state", "run_id", "mode", "sim_time_s", "phase", "last_error")
        out = {k: out.get(k) for k in keep} | {"truncated": True}
    return out


class Sender:
    """Sender that adds the token to every message; failures are counted and kept."""

    def __init__(self, token, port):
        self.token = token
        self.address = (LOOPBACK, int(port))
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sent = self.failed = 0
        self.last_failure = None

    def send(self, message):
        try:
            self.socket.sendto(encode(message, self.token), self.address)
            self.sent += 1
            return True
        except (OSError, ProtocolError, ValueError, TypeError) as exc:
            self.failed += 1
            self.last_failure = f"{type(exc).__name__}: {exc}"[:MAX_STATUS_TEXT]
            return False

    def counters(self):
        return {"sent": self.sent, "failed": self.failed, "last_failure": self.last_failure}

    def close(self):
        self.socket.close()
