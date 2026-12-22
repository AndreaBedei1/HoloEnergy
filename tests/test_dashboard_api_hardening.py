"""Regression tests for the web API hardening.

They drive the real local server over HTTP, like the browser does.
"""

import copy
import http.client
import json
import socket
import subprocess
import sys
import time

import pytest

from holoenergy.dashboard.api import DEFAULT_MISSION, TEMPLATES
from holoenergy.dashboard.server import DashboardServer

SHORT_MISSION = {"schema_version": 1, "name": "short", "phases": [{"name": "a", "duration_s": 2}]}


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    runs = tmp_path_factory.mktemp("runs")
    with DashboardServer(0, 0, runs_dir=runs) as srv:
        yield srv


def _port(server):
    return server.http.server_address[1]


def request(server, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", _port(server), timeout=120)
    data = (
        None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    )
    hdrs = {"Content-Type": "application/json"} if body is not None else {}
    hdrs.update(headers or {})
    conn.request(method, path, body=data, headers=hdrs)
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = None
    return response.status, payload


def post(server, path, body, **headers):
    return request(server, "POST", path, body, headers)


def robot():
    return copy.deepcopy(TEMPLATES["four-thruster-rov"]["robot"])


def assert_plain(status, payload, expected=422):
    assert status == expected, payload
    error = payload["error"]
    assert "Internal error" not in error["summary"]
    assert error["summary"] and error["summary"][0].isupper()
    return error


# 1. BlueROV2 Heavy + 4-value default mission: the error tells the user what to do.
def test_thrust_count_error_has_a_fix(server):
    blue = copy.deepcopy(TEMPLATES["bluerov2-heavy"]["robot"])
    status, pf = post(server, "/api/preflight", {"robot": blue, "mission": DEFAULT_MISSION})
    assert status == 200 and not pf["ok"]
    assert "thrust_N has 4 values" in pf["errors"][0]["technical"]
    assert "Propulsion" in pf["errors"][0]["fix"]
    padded = copy.deepcopy(DEFAULT_MISSION)
    for phase in padded["phases"]:
        if "propulsion" in phase:
            phase["propulsion"]["thrust_N"] += [0, 0, 0, 0]
    status, pf = post(server, "/api/preflight", {"robot": blue, "mission": padded})
    assert pf["ok"], pf["errors"]


# 5. Non-finite telemetry does not break /api/state.
def test_nan_and_infinity_in_telemetry_become_null(server):
    packet = (
        b'{"schema_version": 1, "event": "sample", "energy": {"time_s": 1.0, '
        b'"power_total_W": NaN, "soc": Infinity, "run_id": "nan", "episode": 0}}'
    )
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.sendto(packet, ("127.0.0.1", server.telemetry_port))
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        status, state = request(server, "GET", "/api/state")
        assert status == 200
        if state["latest"] and state["latest"].get("run_id") == "nan":
            break
        time.sleep(0.02)
    assert state["latest"]["power_total_W"] is None and state["latest"]["soc"] is None


# 6. Wrong types and broken saved runs give plain 422 messages.
@pytest.mark.parametrize("path", ["/api/robot/summary", "/api/preflight", "/api/run"])
def test_battery_given_as_a_number_is_a_plain_error(server, path):
    bad = robot()
    bad["battery"] = 5
    status, payload = post(server, path, {"robot": bad, "mission": SHORT_MISSION})
    error = assert_plain(status, payload)
    assert "battery" in error["summary"] and error["fix"]


def test_import_of_a_robot_with_a_number_battery_is_refused(server):
    status, payload = post(server, "/api/import", {"text": "battery: 5\n"})
    assert "battery" in assert_plain(status, payload)["summary"]


def test_saved_files_that_are_not_reports_are_refused(server):
    runs = server.runs_dir
    runs.mkdir(parents=True, exist_ok=True)
    (runs / "listfile.json").write_text("[1, 2]", encoding="utf-8")
    (runs / "noenergy.json").write_text(json.dumps({"label": "x"}), encoding="utf-8")
    status, payload = request(server, "GET", "/api/result/listfile.json")
    assert "not a HoloEnergy run report" in assert_plain(status, payload)["summary"]
    status, payload = post(server, "/api/compare", {"a": "noenergy.json", "b": "listfile.json"})
    assert_plain(status, payload)


# 6/7. Custom components: impossible powers and state names are refused.
@pytest.mark.parametrize(
    ("states", "words"),
    [
        ({"ACTIVE": "nan"}, "finite"),
        ({"ACTIVE": "inf"}, "finite"),
        ({"ACTIVE": "-5"}, "negative"),
        ({"ACTIVE": "1e308"}, "above"),
        ({"ACTIVE": "abc"}, "not a number"),
        ({"": "3"}, "no name"),
        ({"active": "1", "ACTIVE": "2"}, "twice"),
        ({"PING 10": "1"}, "letters"),
    ],
)
def test_custom_component_rejects_impossible_values(server, states, words):
    body = {"name": "dev", "states": states, "source_type": "measurement", "citation": "nb 1"}
    status, payload = post(server, "/api/component/custom", body)
    assert words in assert_plain(status, payload)["summary"]


def test_custom_datasheet_needs_a_doi_or_url(server):
    body = {
        "name": "pinger",
        "states": {"ACTIVE": "2.5"},
        "source_type": "datasheet",
        "citation": "Pinger datasheet rev B",
    }
    status, payload = post(server, "/api/component/custom", body)
    assert "DOI or URL" in assert_plain(status, payload)["summary"]
    status, payload = post(server, "/api/component/custom", {**body, "url": "javascript:alert(1)"})
    assert "http" in assert_plain(status, payload)["summary"]
    status, payload = post(
        server, "/api/component/custom", {**body, "url": "https://example.org/pinger.pdf"}
    )
    assert status == 200 and payload["grade"] == "A"


# 9. YAML anchors/aliases (billion laughs) are refused.
def test_yaml_aliases_are_refused(server):
    bomb = (
        "a: &a [x, x, x, x, x, x, x, x, x]\nb: &b [*a, *a, *a, *a, *a, *a, *a, *a]\nc: [*b, *b]\n"
    )
    status, payload = post(server, "/api/import", {"text": bomb})
    assert "anchors or aliases" in assert_plain(status, payload)["summary"]


# 8 + 10 + 15. Background run job, derived display values, unique run ids.
def _wait_job(server, job):
    deadline = time.monotonic() + 120
    while job["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.1)
        status, job = request(server, "GET", f"/api/job/{job['job_id']}")
        assert status == 200
    return job


def test_background_run_reports_progress_and_display_values(server):
    status, job = post(server, "/api/run/start", {"robot": robot(), "mission": DEFAULT_MISSION})
    assert status == 200 and job["status"] == "running" and job["steps"] == 5700
    assert isinstance(job["elapsed_s"], float)
    status, second = post(server, "/api/run/start", {"robot": robot(), "mission": SHORT_MISSION})
    assert status == 409 and "in progress" in second["error"]["summary"]
    job = _wait_job(server, job)
    assert job["status"] == "done" and job["progress_percent"] == 100.0
    report, display = job["result"]["report"], job["result"]["display"]
    assert display["soc_used_percent"] == pytest.approx(
        100 * (report["soc_initial"] - report["soc_final"])
    )
    shares = report["evidence"]["share_percent"]
    assert display["grade_ab_share_percent"] == pytest.approx(shares["A"] + shares["B"])
    status, saved = request(server, "GET", f"/api/result/{job['run_id']}.json")
    assert status == 200 and saved["display"] == display


def test_unknown_job_is_a_plain_404(server):
    status, payload = request(server, "GET", "/api/job/nope")
    assert_plain(status, payload, expected=404)


def test_two_runs_in_the_same_second_get_different_ids(monkeypatch):
    from holoenergy.dashboard import api

    monkeypatch.setattr(api.time, "strftime", lambda *_: "20260101-000000")
    body = {"robot": robot(), "mission": SHORT_MISSION, "label": "same"}
    ids = {api._prepare_run(body)["run_id"] for _ in range(2)}
    assert len(ids) == 2 and all(i.startswith("20260101-000000-") for i in ids)


# 15. Transport details.
def test_content_type_must_be_exactly_json(server):
    body = json.dumps({"robot": robot()}).encode()
    for kind, expected in (
        ("application/jsonp", 415),
        ("application/json-seq", 415),
        ("text/plain", 415),
        ("application/json; charset=utf-8", 200),
        ("Application/JSON", 200),
    ):
        status, _ = request(server, "POST", "/api/robot/summary", body, {"Content-Type": kind})
        assert status == expected, kind


def test_post_path_ignores_the_query_string(server):
    status, payload = post(server, "/api/robot/summary?x=1", {"robot": robot()})
    assert status == 200 and payload["actuator_count"] == 4


def test_ipv6_loopback_host_without_port_is_accepted(server):
    assert request(server, "GET", "/api/templates", headers={"Host": "[::1]"})[0] == 200
    assert request(server, "GET", "/api/templates", headers={"Host": "[::1]:1"})[0] == 200
    assert request(server, "GET", "/api/templates", headers={"Host": "evil.example"})[0] == 403


def test_origin_must_match_scheme_host_and_port(server):
    port = _port(server)
    body = {"robot": robot()}
    ok = post(server, "/api/robot/summary", body, Origin=f"http://127.0.0.1:{port}")
    assert ok[0] == 200
    for origin in (
        f"http://127.0.0.1:{port + 1}",
        "http://127.0.0.1",
        f"https://127.0.0.1:{port}",
        f"http://evil.example:{port}",
        "null",
    ):
        assert post(server, "/api/robot/summary", body, Origin=origin)[0] == 403, origin


def test_send_survives_a_client_that_aborted(server):
    handler_cls = server.http.RequestHandlerClass

    class Aborted:
        def write(self, data):
            raise ConnectionAbortedError("client went away")

        def flush(self):
            pass

    handler = handler_cls.__new__(handler_cls)
    handler.request_version = "HTTP/1.1"
    handler.requestline = "GET / HTTP/1.1"
    handler.command = "GET"
    handler.wfile = Aborted()
    handler.close_connection = False
    handler._send(200, b"{}", "application/json")  # must not raise
    assert handler.close_connection is True


def test_help_text_does_not_claim_read_only():
    out = subprocess.run(
        [sys.executable, "-m", "holoenergy.dashboard.server", "--help"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout
    assert "read-only" not in out and "editor" in out


# M1/M7: transport edge cases never kill a handler or the telemetry receiver.


def test_deep_json_unicode_port_and_oversized_body_get_plain_answers(server):
    status, _ = post(server, "/api/export", b"[" * 60000)
    assert status == 400
    # Arabic-Indic digits in the Host port: str.isdigit() accepts them, int() converts them.
    with socket.create_connection(("127.0.0.1", _port(server)), timeout=10) as raw:
        raw.sendall("GET /api/reference HTTP/1.1\r\nHost: 127.0.0.1:\u0663\u0663\r\n\r\n".encode())
        assert b" 403 " in raw.recv(64)
    status, _ = post(server, "/api/export", b" " * 4_000_100)
    assert status == 413
    assert request(server, "GET", "/api/reference")[0] == 200  # the server is still alive


def test_a_recursive_telemetry_datagram_does_not_stop_the_receiver(server):
    good = (
        b'{"schema_version": 1, "event": "sample", "energy": {"time_s": 2.0, '
        b'"power_total_W": 5.0, "run_id": "after-bomb", "episode": 0}}'
    )
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.sendto(b"[" * 60000, ("127.0.0.1", server.telemetry_port))
        time.sleep(0.2)
        sock.sendto(good, ("127.0.0.1", server.telemetry_port))
    deadline = time.monotonic() + 3
    latest = None
    while time.monotonic() < deadline:
        latest = request(server, "GET", "/api/state")[1]["latest"]
        if latest and latest.get("run_id") == "after-bomb":
            break
        time.sleep(0.05)
    assert latest and latest["run_id"] == "after-bomb"


def test_a_chosen_address_is_served_and_accepted_as_host_and_origin(tmp_path):
    with DashboardServer(0, 0, runs_dir=tmp_path, host="127.0.0.2") as srv:
        port = _port(srv)
        assert srv.url == f"http://127.0.0.2:{port}/"

        def call(method, path, body=None, headers=None):
            conn = http.client.HTTPConnection("127.0.0.2", port, timeout=60)
            data = None if body is None else json.dumps(body).encode()
            hdrs = {"Content-Type": "application/json"} if body is not None else {}
            hdrs.update(headers or {})
            conn.request(method, path, body=data, headers=hdrs)
            status = conn.getresponse().status
            conn.close()
            return status

        own = f"127.0.0.2:{port}"
        assert call("GET", "/api/templates", headers={"Host": own}) == 200
        assert call("GET", "/api/templates", headers={"Host": "evil.example"}) == 403
        body = {"robot": robot()}
        origin = {"Host": own, "Origin": f"http://{own}"}
        assert call("POST", "/api/robot/summary", body, origin) == 200
        other = {"Host": own, "Origin": "http://127.0.0.3:%d" % port}
        assert call("POST", "/api/robot/summary", body, other) == 403
        # Telemetry never leaves loopback.
        assert srv.udp.getsockname()[0] == "127.0.0.1"


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "::1", "224.0.0.1", "not-an-address"])
def test_wildcard_ipv6_and_invalid_addresses_are_refused(tmp_path, host):
    with pytest.raises(ValueError):
        DashboardServer(0, 0, runs_dir=tmp_path, host=host)
