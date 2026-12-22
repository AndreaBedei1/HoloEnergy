"""DESERT communications of a native run: modem energy from the network the vehicle really uses.

The application's mission may enable communication activity for one installed modem. The job
then carries a ``communications`` block (validated by :func:`validate_comms`, which needs no
``holo_desert``); the runner adds a :class:`DesertHook` that

* connects to a DESERT engine the user started (``holo_desert.NetworkSession`` with
  ``manage_engine=False``: HoloEnergy never starts, stops or rebuilds an engine or a container);
* advances DESERT one HoloOcean tick at a time (``physics_hz`` = the scenario's
  ``ticks_per_sec``; DESERT time and HoloOcean time are the same ``k / hz``), sending the
  vehicle's pose measured by HoloOcean after every tick;
* sends ``message_bytes`` to a stationary destination node every ``interval_s`` (rounded to
  whole ticks) while the current phase is one of ``active_phases``;
* charges the modem through :class:`holoenergy.integrations.desert.DesertEnergyAdapter`
  (TX/RX from the PHY events DESERT reports, the idle state - LISTEN - in between), on the
  same battery as propulsion and equipment.

One charge at a time (no double counting, no lost device): the modem stays in the scheduled
component model with its own states and evidence. In an active phase the runner sets it to
``OFF`` (0 W) and the adapter charges the modem's real activity; in any other phase the adapter
charges nothing and the modem consumes the state the plan gives it (OFF, SLEEP, LISTEN...), as
without DESERT. If DESERT cannot be reached or fails during the run, the run fails with that
error: no fixed-power substitute is ever charged in its place.
"""

from __future__ import annotations

import copy
import math
import re
from pathlib import Path

VEHICLE_NODE = "auv_01"
DESTINATION_NODE = "auv_02"
DEFAULT_DESERT_PORT = 5571  # the HoloEnergy engine (not holo_desert's default 5555)
FORBIDDEN_PORTS = frozenset({5555})  # holo_desert's default engine: never the application's
MEDIA = ("acoustic", "optical", "em")
# holo_desert's MAC protocols that run with two nodes and static routing; the non-acoustic
# media are verified only with CSMA-ALOHA (holo_desert medium_config.validate_media_stack).
MACS = {"acoustic": ("csma_aloha", "aloha"), "optical": ("csma_aloha",), "em": ("csma_aloha",)}
OPTICAL_DEPTH_M = (0.0, 20.0)  # holo_desert optical noise table: z in [-20, 0)
MAX_PHYSICS_HZ = 240  # holo_desert Scenario.physics_hz upper bound
MAX_MESSAGE_BYTES = 2048  # holo_desert wire limit 4096 B including envelope and base64
INTERVAL_RANGE_S = (0.5, 3600.0)
# holo_desert scenarios.config.Flow defaults: 32-byte payload every 3 s, 20 s time to live.
DEFAULT_MESSAGE_BYTES = 32
DEFAULT_INTERVAL_S = 3.0
MESSAGE_TTL_S = 20.0
# Destination offset from the mission start used as the default (along +x): the distance of
# holo_desert's E01 chat scenario for acoustic links (30 m) and the optical link of the
# HoloEnergy cross-layer experiment (5 m, LUMA 250LP rated to 7 m). EM in sea water reaches a
# few metres at most; the same 5 m is used and the user is expected to set it.
DEFAULT_RANGE_M = {"acoustic": 30.0, "optical": 5.0, "em": 5.0}
LOOPBACK = ("127.0.0.1", "localhost")
DEVICE_PREFIX = re.compile(r"^([A-Za-z0-9_]+)\.")
ACTIVE_STATE = "OFF"  # scheduled state of the modem while DESERT charges it (always 0 W)


class CommsError(ValueError):
    """Invalid communication settings or a DESERT failure."""


def _number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise CommsError(f"{name} must be a number")
    if not low <= float(value) <= high:
        raise CommsError(f"{name} must be between {low:g} and {high:g}")
    return float(value)


def _point(value, name):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise CommsError(f"{name} must be [x, y, z] in metres")
    return [_number(v, f"{name}[{i}]", -1e6, 1e6) for i, v in enumerate(value)]


def _resolved(robot):
    from .coupling import resolve_robot

    try:
        config, _ = resolve_robot(robot)
    except Exception as exc:  # noqa: BLE001 - reported as a settings error
        raise CommsError(f"The robot configuration does not resolve: {exc}") from exc
    return config


def _components(robot):
    """Installed components of the robot as resolved (profile references merged)."""
    return [c for c in _resolved(robot).get("components") or [] if isinstance(c, dict)]


def modem_profile(robot, name):
    """Electrical profile mapping of the installed modem ``name`` (states, idle state, medium)."""
    entry = next((c for c in _components(robot) if c.get("name") == name), None)
    if entry is None:
        raise CommsError(f"No installed modem is called {name!r}")
    if entry.get("category") != "communications":
        raise CommsError(f"{name} is not a communication device")
    data = copy.deepcopy(entry)
    medium = data.get("medium") or _medium_from_catalogue(data.get("device"))
    if medium not in MEDIA:
        raise CommsError(f"{name}: the communication medium is unknown (expected {MEDIA})")
    states = data.get("states") or {}
    if not states:
        raise CommsError(f"{name} has no electrical states")
    return {
        "name": data.get("device") or name,
        "medium": medium,
        "states": states,
        "idle_state": data.get("idle_state") or ("LISTEN" if "LISTEN" in states else None),
        "relation": data.get("relation", "exact"),
        "includes": data.get("includes", ["modem_signal_processing"]),
        "initial_state": data.get("initial_state"),
    }


def _medium_from_catalogue(device):
    if not device:
        return None
    from ..catalog import modem_profile as catalogue_profile

    try:
        return catalogue_profile(str(device).replace("_", "-")).get("medium")
    except Exception:  # noqa: BLE001 - unknown device: medium stays unknown
        return None


def modem_media(robot):
    """``{installed modem name: medium}`` (``None`` for an unknown medium)."""
    out = {}
    for c in _components(robot):
        if c.get("category") == "communications" and c.get("name"):
            medium = c.get("medium") or _medium_from_catalogue(c.get("device"))
            out[c["name"]] = medium if medium in MEDIA else None
    return out


def modem_names(robot):
    return list(modem_media(robot))


def _check_profile(profile, robot):
    """The electrical profile the adapter will use must have TX, RX and an idle power."""
    from ..evidence import registry_for
    from ..integrations.communications import ModemPowerProfile

    data = {k: profile[k] for k in ("name", "states", "idle_state", "relation", "includes")}
    if not data["idle_state"]:
        raise CommsError(f"{profile['name']}: the modem needs a LISTEN (or idle) state power")
    try:
        model = ModemPowerProfile.from_mapping(data, registry=registry_for(_resolved(robot)))
    except Exception as exc:  # noqa: BLE001 - ConfigurationError and evidence lookups
        raise CommsError(f"{profile['name']}: {exc}") from exc
    if not model.configured:
        raise CommsError(f"{profile['name']}: TX, RX and the idle state need power values")


def validate_comms(value, robot, phase_names, start_m=None):
    """Normalised ``communications`` block of a job, or ``None`` when activity is off.

    ``phase_names``: names of the plan phases (``["manual"]`` for manual piloting).
    ``start_m``: the vehicle start position, for the depth checks of optical links.
    """
    if value is None or value is False or (isinstance(value, dict) and not value.get("enabled")):
        return None
    if not isinstance(value, dict):
        raise CommsError("communications must be a mapping")
    known = {"enabled", "modem", "host", "port", "destination_m", "message_bytes", "interval_s",
             "active_phases", "mac", "ack"}  # fmt: skip
    unknown = set(value) - known
    if unknown:
        raise CommsError(f"communications has unknown keys {sorted(unknown)}")
    modems = modem_names(robot)
    if not modems:
        raise CommsError("Communication activity needs an installed modem")
    modem = value.get("modem") or modems[0]
    if modem not in modems:
        raise CommsError(f"{modem!r} is not an installed modem ({modems})")
    profile = modem_profile(robot, modem)
    _check_profile(profile, robot)
    medium = profile["medium"]
    host = value.get("host", "127.0.0.1")
    if host not in LOOPBACK:
        raise CommsError("The DESERT engine must run on this computer (127.0.0.1)")
    port = value.get("port", DEFAULT_DESERT_PORT)
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        raise CommsError("DESERT port must be an integer between 1024 and 65535")
    if port in FORBIDDEN_PORTS:
        raise CommsError(f"Port {port} is holo_desert's default engine; use HoloEnergy's own")
    if "destination_m" not in value:
        raise CommsError("Set the position of the communication destination")
    destination = _point(value["destination_m"], "destination_m")
    if destination[2] > 0:  # the same rule as Mission -> Communications
        raise CommsError("The communication destination must be under water (z at or below 0 m)")
    size = value.get("message_bytes", DEFAULT_MESSAGE_BYTES)
    if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= MAX_MESSAGE_BYTES:
        raise CommsError(f"Message size must be an integer from 1 to {MAX_MESSAGE_BYTES} bytes")
    interval = _number(value.get("interval_s", DEFAULT_INTERVAL_S), "Interval", *INTERVAL_RANGE_S)
    active = value.get("active_phases", list(phase_names))
    if not isinstance(active, list) or any(p not in phase_names for p in active):
        raise CommsError(f"active_phases must name phases of the mission ({list(phase_names)})")
    mac = value.get("mac", MACS[medium][0])
    if mac not in MACS[medium]:
        raise CommsError(f"MAC {mac!r} is not available for {medium} links ({MACS[medium]})")
    ack = value.get("ack", False)
    if not isinstance(ack, bool):
        raise CommsError("ack must be true or false")
    if medium == "optical":
        _optical_depths([destination] + ([list(start_m)] if start_m else []))
    return {
        "enabled": True,
        "modem": modem,
        "profile": profile,
        "medium": medium,
        "host": "127.0.0.1",
        "port": port,
        "destination_m": destination,
        "message_bytes": size,
        "interval_s": interval,
        "active_phases": list(active),
        "mac": mac,
        "ack": ack,
    }


def _optical_depths(points):
    low, high = OPTICAL_DEPTH_M
    for p in points:
        if not -high <= p[2] < -low:
            raise CommsError(
                "Optical links can be simulated only between 0 and 20 m deep (DESERT optical "
                f"noise table); a node would be at {-p[2]:g} m"
            )


def plan_depth_points(plan, start_m):
    """Every z the plan sends the vehicle to (targets, depth changes, return), from the start."""
    z0 = float(start_m[2])
    z, out = z0, [[0.0, 0.0, z0]]
    for phase in plan.get("phases") or []:
        obj = phase.get("objective") or {}
        if isinstance(obj.get("target"), list):
            z = float(obj["target"][2])
        elif obj.get("type") == "depth":
            if obj.get("depth_m") is not None:
                z = -float(obj["depth_m"])
            elif obj.get("depth_change_m") is not None:
                z = min(0.0, z - float(obj["depth_change_m"]))
        elif obj.get("type") == "return":
            z = z0
        out.append([0.0, 0.0, z])
    return out


def check_route_depths(comms, plan, start_m):
    """Optical links: every depth of the plan must stay in the optical depth range. (The run
    also fails, with DESERT's own message, if the vehicle leaves it, e.g. by overshoot.)"""
    if comms and comms["medium"] == "optical":
        _optical_depths(plan_depth_points(plan, start_m))


def scheduled_plan(plan, comms, initial_state):
    """Plan with the modem's state explicit in every phase: ``OFF`` (DESERT charges it) in an
    active phase; in the others the state the plan gives it, carried forward from
    ``initial_state`` as the component model does (a phase without a state keeps the last one).
    """
    out = copy.deepcopy(plan)
    modem, active = comms["modem"], set(comms["active_phases"])
    state = initial_state
    for phase in out.get("phases") or []:
        states = phase.setdefault("component_states", {})
        state = states.get(modem, state)
        if phase["name"] in active:
            states[modem] = ACTIVE_STATE
        elif state is not None:
            states[modem] = state
    return out


def network_bitrate(profile, registry):
    """Published bitrate (bit/s) of the modem for optical/EM PHYs, if the evidence has one."""
    for state in (profile.get("states") or {}).values():
        if isinstance(state, dict) and "evidence" in state:
            match = DEVICE_PREFIX.match(str(state["evidence"]))
            if not match:
                continue
            try:
                record = registry.get(f"{match.group(1)}.bitrate")
            except Exception:  # noqa: BLE001 - no bitrate record
                return None
            return record.si("value") if record.configured and record.value is not None else None
    return None


def network_scenario(comms, start_m, ticks_per_sec, bitrate_bps=None):
    """holo_desert scenario mapping: the vehicle and one stationary destination node."""
    network = {"medium": comms["medium"], "mac": {"protocol": comms["mac"], "ack": comms["ack"]}}
    if comms["medium"] in ("optical", "em") and bitrate_bps:
        network[comms["medium"]] = {"bitrate_bps": float(bitrate_bps)}
    return {
        "name": "holoenergy_mission_comms",
        "description": "HoloEnergy native mission: vehicle and a stationary destination",
        "physics_hz": int(ticks_per_sec),
        "nodes": [
            {"id": VEHICLE_NODE, "position": [float(v) for v in start_m]},
            {"id": DESTINATION_NODE, "position": list(comms["destination_m"])},
        ],
        "network": network,
    }


def pose_of(matrix):
    """(x, y, z, yaw, pitch, roll) in metres and degrees from a HoloOcean PoseSensor matrix."""
    m = [[float(v) for v in row] for row in matrix]
    yaw = math.degrees(math.atan2(m[1][0], m[0][0]))
    pitch = math.degrees(math.atan2(-m[2][0], math.hypot(m[2][1], m[2][2])))
    roll = math.degrees(math.atan2(m[2][1], m[2][2]))
    return (m[0][3], m[1][3], m[2][3], yaw, pitch, roll)


class ActivePhaseSource:
    """Load source on the battery: the adapter's energy in active phases only.

    The adapter keeps observing every event (its ledger and network metrics are complete); in an
    inactive phase its energy is consumed and dropped, because the scheduled modem state is
    charged instead. Capabilities are not declared again: the modem component already declares
    them (same physical device), so no spurious double-counting warning is raised.
    """

    category = "communications"

    def __init__(self, adapter, hook):
        self.adapter, self.hook = adapter, hook
        self.name = adapter.name
        self.charged_J = {}

    def consume(self, t_end):
        delta = self.adapter.consume(t_end)
        if not self.hook.active:
            return {device: {} for device in delta}
        for device, states in delta.items():
            for state, joules in states.items():
                key = f"{device}.{state}"
                self.charged_J[key] = self.charged_J.get(key, 0.0) + joules
        return delta

    def __getattr__(self, name):
        if name in ("grades", "relations", "bounds", "records", "used_powers"):
            return getattr(self.adapter, name)
        raise AttributeError(name)


class DesertHook:
    """Runner hook: DESERT stepped with HoloOcean, modem energy from its PHY events."""

    def __init__(self, comms, *, run_dir, start_m, ticks_per_sec, pose_key="PoseSensor",
                 session_factory=None):  # fmt: skip
        self.comms = comms
        self.run_dir = Path(run_dir)
        self.start_m = [float(v) for v in start_m]
        self.hz = int(ticks_per_sec)
        self.pose_key = pose_key
        self.session_factory = session_factory
        self.interval_ticks = max(1, round(comms["interval_s"] * self.hz))
        self.session = self.adapter = self.source = self.env = None
        self.active = False
        self.next_tick = 0
        self.tick = 0
        self.sent = 0
        self.skipped_cutoff = 0
        self.events = 0
        self.max_drift_s = 0.0
        self.last_t = 0.0
        self.error = None
        self.engine = None
        self.export = None
        self.metrics = None
        self.summary = None
        self.bitrate = None
        self.closed = False

    # -- runner hook protocol -----------------------------------------------------
    def on_start(self, env, job):
        from ..integrations.communications import ModemPowerProfile
        from ..integrations.desert import DesertEnergyAdapter

        self.env = env
        registry = getattr(env, "evidence_registry", None)
        data = {k: self.comms["profile"][k] for k in ("name", "states", "idle_state",
                                                       "relation", "includes")}  # fmt: skip
        profile = ModemPowerProfile.from_mapping(data, registry=registry)
        if registry is not None and self.comms["medium"] in ("optical", "em"):
            self.bitrate = network_bitrate(self.comms["profile"], registry)
        scenario = network_scenario(self.comms, self.start_m, self.hz, self.bitrate)
        self.session = self._open(scenario)
        medium = self.comms["medium"]
        self.adapter = DesertEnergyAdapter(
            {medium: profile},
            node=VEHICLE_NODE,
            node_map=self.session.scenario.node_map,
            name="comms",
            registry=registry,
        )
        self.adapter.ensure_interfaces([medium])  # LISTEN accrues also without traffic
        self.source = ActivePhaseSource(self.adapter, self)
        env.attach(self.source)

    def _open(self, scenario):
        if self.session_factory is not None:
            return self.session_factory(scenario)
        try:
            import holo_desert as h
        except ImportError as exc:
            raise CommsError(
                "holo_desert is not installed in the HoloOcean interpreter: DESERT cannot run"
            ) from exc
        try:
            model = h.Scenario.model_validate(scenario)
        except Exception as exc:  # noqa: BLE001 - pydantic ValidationError, in plain words
            raise CommsError(f"DESERT refuses the communication settings: {exc}") from exc
        session = h.NetworkSession(
            model, host=self.comms["host"], port=self.comms["port"], manage_engine=False,
            timeout=10,
        )  # fmt: skip
        try:
            session.start()
        except Exception as exc:
            raise CommsError(
                f"DESERT engine on 127.0.0.1:{self.comms['port']} is not available "
                f"({type(exc).__name__}: {exc})"
            ) from exc
        self.engine = dict(session.engine_info)
        return session

    def _battery_out(self):
        battery = getattr(self.env, "battery", None)
        return bool(getattr(battery, "cutoff", False))

    def before_step(self, phase, sim_time_s):
        """Queue the due message, then advance DESERT over [t, t + dt] (events of this tick
        are observed before the energy step that charges them)."""
        self.active = phase in self.comms["active_phases"]
        if not self.active:
            self.next_tick = self.tick  # resume at once when an active phase starts
        elif self.tick >= self.next_tick:
            if self._battery_out():
                self.skipped_cutoff += 1  # an empty pack powers no modem
            else:
                payload = bytes(self.comms["message_bytes"])
                self.session.node(VEHICLE_NODE).send(DESTINATION_NODE, payload, ttl=MESSAGE_TTL_S)
                self.sent += 1
            self.next_tick = self.tick + self.interval_ticks
        events = self.session.step(1)
        self.tick += 1
        self.events += len(events)
        self.adapter.observe(events)

    def on_tick(self, state, sim_time_s):
        drift = abs(self.session.time - sim_time_s)
        self.max_drift_s = max(self.max_drift_s, drift)
        self.last_t = sim_time_s
        if drift > 0.5 / self.hz:
            raise CommsError(
                f"DESERT time {self.session.time:.4f} s and HoloOcean time {sim_time_s:.4f} s "
                "diverged"
            )
        self.session.update_pose(VEHICLE_NODE, pose_of(state[self.pose_key]))

    def on_close(self):
        if self.closed or self.session is None:
            return
        self.closed = True
        try:
            # Metrics at the last tick both simulators completed (a failed HoloOcean step
            # leaves DESERT one tick ahead; that tick was never charged).
            self.metrics = self.adapter.network_metrics(self.last_t) if self.adapter else None
            try:
                self.summary = dict(self.session.summary() or {})
            except Exception as exc:  # noqa: BLE001 - recorded
                self.error = self.error or f"summary failed: {type(exc).__name__}: {exc}"
            try:
                # the file name only: it sits in the run folder, and reports carry no local path
                self.export = Path(self.session.export(self.run_dir / "desert_events.zip")).name
            except Exception as exc:  # noqa: BLE001 - recorded
                self.error = self.error or f"export failed: {type(exc).__name__}: {exc}"
        finally:
            self.session.close()

    def counters(self):
        metrics = dict(self.metrics or {})
        summary = self.summary or {}
        return {
            "engine": "DESERT (holo_desert NetworkSession, engine not managed by HoloEnergy)",
            "port": self.comms["port"],
            "medium": self.comms["medium"],
            "modem": self.comms["modem"],
            "mac": self.comms["mac"],
            "destination_m": self.comms["destination_m"],
            "message_bytes": self.comms["message_bytes"],
            "interval_s": self.comms["interval_s"],
            "effective_interval_s": self.interval_ticks / self.hz,
            "active_phases": self.comms["active_phases"],
            "network_bitrate_bps": self.bitrate,
            "engine_info": self.engine,
            "messages_sent": self.sent,
            "messages_skipped_battery_cutoff": self.skipped_cutoff,
            "desert_steps": self.tick,
            "events_observed": self.events,
            "max_clock_drift_s": self.max_drift_s,
            # Delivery counts come from holo_desert's own host telemetry (session.summary());
            # raw step() events carry no 'generated'/'delivered' records.
            "network": {
                "generated": summary.get("generated"),
                "delivered": summary.get("received"),
                "delivery_ratio": summary.get("pdr_generated"),
                "mean_latency_s": summary.get("mean_latency_s"),
            },
            "phy": {
                "event_counts": metrics.get("event_counts"),
                "rx_outcomes": metrics.get("rx_outcomes"),
                "interfaces": metrics.get("interfaces"),
                "basis": "adapter ledger over the whole run (listening also in inactive phases; "
                "only active phases are charged to the battery)",
            },
            "charged_to_battery_Wh": {
                k: v / 3600 for k, v in (self.source.charged_J if self.source else {}).items()
            },
            "events_export": self.export,
            "error": self.error,
        }
