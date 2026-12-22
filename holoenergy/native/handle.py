"""Handle of one running native job (status, commands, heartbeat, stop) for the launcher."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

from .control import Sender, validate_command

FINAL_STATES = ("completed", "stopped", "failed")
OUTCOME_STATES = {
    "completed": "completed",
    "stopped_by_user": "stopped",
    "stopped_at_limit": "stopped",
    "stopped_launcher_lost": "stopped",
}
HEARTBEAT_S = 1.0


class NativeHandle:
    """Runner process inside its own :class:`~.procs.ProcessGroup`."""

    def __init__(self, process, group, document, token, receiver, log_path, *, lock=None,
                 startup_timeout_s=180.0):  # fmt: skip
        self.process, self.group = process, group
        self.run_id, self.mode = document["run_id"], document["mode"]
        self.run_dir = Path(document["runs_dir"]) / document["run_id"]
        self.pid, self.log_path = process.pid, log_path
        self.startup_timeout_s = startup_timeout_s
        self._token, self._receiver, self._lock_file = token, receiver, lock
        self._sender = None
        self._seq = 0
        self.killed = False
        self._closed = False
        self._lock = threading.Lock()
        self._beat = threading.Event()
        threading.Thread(target=self._heartbeat, daemon=True).start()

    # -- status ---------------------------------------------------------------------
    def _native(self):
        path = self.run_dir / "native.json"
        try:
            return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
        except (OSError, ValueError):
            return None

    def _log_tail(self, lines=15):
        try:
            text = Path(self.log_path).read_text(encoding="utf-8", errors="replace")
            return "\n".join(text.splitlines()[-lines:])
        except OSError:
            return None

    def _live(self):
        live = self._receiver.snapshot() or {}
        return {
            "run_id": self.run_id,
            "run_dir": str(self.run_dir),
            "pid": self.pid,
            "mode": self.mode,
            "state": live.get("state", "starting"),
            "sim_time_s": live.get("sim_time_s"),
            "phase": live.get("phase"),
            "manual_status": live.get("manual_status"),
            "soc": live.get("soc"),
            "last_error": live.get("last_error"),
            "control_port": (live.get("control") or {}).get("port"),
            "control": live.get("control"),
            "killed": self.killed,
            "returncode": None,
            "report_file": None,
        }

    def status(self):
        out = self._live()
        code = self.process.poll()
        if code is None:
            if out["state"] in FINAL_STATES:
                out["state"] = "stopping"
            return out
        self._release()
        out["returncode"] = code
        native = self._native()
        if native is None:
            reason = "runner killed" if self.killed else "runner exited without native.json"
            out.update(
                state="failed", last_error=out["last_error"] or reason, log_tail=self._log_tail()
            )
            return out
        report = self.run_dir.parent / f"{self.run_id}.json"
        out.update(
            state=OUTCOME_STATES.get(native.get("outcome"), "failed"),
            outcome=native.get("outcome"),
            sim_time_s=native.get("sim_time_s", out["sim_time_s"]),
            last_error=native.get("error"),
            report_file=str(report) if report.is_file() else None,
            partial=native.get("partial"),
        )
        if out["state"] == "failed":
            out["log_tail"] = self._log_tail()
        return out

    # -- commands -------------------------------------------------------------------
    def _send(self, command):
        if self.process.poll() is not None:
            raise RuntimeError("the run has ended")
        port = self._live()["control_port"]
        if port is None:
            raise RuntimeError("the runner has not opened its control channel yet")
        with self._lock:
            if self._sender is None or self._sender.address[1] != port:
                if self._sender is not None:
                    self._sender.close()
                self._sender = Sender(self._token, port)
            if command["type"] == "manual":
                self._seq += 1
                command = {**command, "seq": self._seq}
            if not self._sender.send(command):
                raise RuntimeError(f"command not sent: {self._sender.last_failure}")

    def send(self, command):
        """Send a validated command (manual axes, component state, stop) to the runner."""
        if not isinstance(command, dict):
            raise TypeError("command must be a mapping")
        self._send(validate_command(dict(command)))

    def _heartbeat(self):
        while not self._beat.wait(HEARTBEAT_S):
            if self.process.poll() is not None:
                return
            try:
                self._send({"type": "heartbeat"})
            except RuntimeError:
                pass

    # -- lifecycle ------------------------------------------------------------------
    def wait(self, timeout=None):
        try:
            self.process.wait(timeout)
        except subprocess.TimeoutExpired:
            pass
        return self.status()

    def _try_stop(self):
        try:
            self.send({"type": "stop"})
            return True
        except RuntimeError:  # control channel not open yet, or the run just ended
            return False

    def stop(self, timeout=60.0):
        """Stop and save a partial run; kill only this runner's group if it does not exit.

        While the runner is still starting HoloOcean, the timeout is at least
        ``startup_timeout_s`` (the runner honours the stop between startup stages).
        """
        if self.process.poll() is None:
            if self._live()["state"] == "starting":
                timeout = max(timeout, self.startup_timeout_s)
            deadline = time.monotonic() + timeout
            sent_at = time.monotonic() if self._try_stop() else None
            while self.process.poll() is None and time.monotonic() < deadline:
                if sent_at is None or time.monotonic() - sent_at > 5.0:
                    sent_at = time.monotonic() if self._try_stop() else sent_at
                time.sleep(0.2)
            if self.process.poll() is None:
                self.kill()
        return self.status()

    def kill(self):
        """Kill the runner and its Holodeck child (job members only)."""
        self.killed = True
        self.group.kill()
        try:
            self.process.wait(30)
        except subprocess.TimeoutExpired:
            pass

    def _release(self):
        if self._lock_file is not None:
            self._lock_file.release()

    def close(self):
        if self._closed:
            return
        if self.process.poll() is None:
            self.stop()
        self._closed = True
        self._beat.set()
        self.group.close()
        self._receiver.close()
        if self._sender is not None:
            self._sender.close()
        self._release()

    @property
    def running(self):
        return self.process.poll() is None
