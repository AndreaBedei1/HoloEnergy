"""Extract battery and thruster-command series from the ROS 1 bags to CSV.

Reads ``/mavros/battery`` (sensor_msgs/BatteryState: pack voltage and current, as reported by
the autopilot) and ``/docking_control/pwm`` (mavros_msgs/OverrideRCIn, all 18 RC channels: the
topic the vehicle forwarded to the autopilot, carrying both the joystick and the MPC commands;
validate_power.py tells them apart). The bags also hold ``/docking_control/mpc_pwm``, which the
controller published only for its own commands, next to each one it sent on
``/docking_control/pwm``. Their count must match the MPC-signature messages on
``/docking_control/pwm`` up to MAX_MISSING_FRACTION (in one run, one of 12 141 MPC messages has
no counterpart on ``/docking_control/pwm``), which checks the signature. Needs the ``rosbags``
package, which parses bag files without ROS:

    uv run --with rosbags python -I extract_bags.py <bag_dir> <csv_dir>
"""

import csv
import pathlib
import sys

BATTERY, PWM, MPC_PWM = "/mavros/battery", "/docking_control/pwm", "/docking_control/mpc_pwm"
CHANNELS = 18
MPC_TAIL_US = 1600  # channels 10-17 of every MPC message (see validate_power.py)
MAX_MISSING_FRACTION = 0.001


def check_mpc_count(rows, n_mpc, name):
    """MPC-signature command rows must match the MPC topic's message count."""
    n_signature = sum(all(x == MPC_TAIL_US for x in row[10:18]) for row in rows)
    if not 0 <= n_mpc - n_signature <= MAX_MISSING_FRACTION * n_mpc:
        raise SystemExit(f"{name}: {n_signature} MPC-signature commands, {n_mpc} on {MPC_PWM}")
    return n_signature


def extract(bag, out_dir):
    from rosbags.highlevel import AnyReader
    from rosbags.typesys import Stores, get_typestore

    battery, pwm, n_mpc = [], [], 0
    with AnyReader([bag], default_typestore=get_typestore(Stores.ROS1_NOETIC)) as reader:
        conns = [c for c in reader.connections if c.topic in (BATTERY, PWM, MPC_PWM)]
        if {c.topic for c in conns} != {BATTERY, PWM, MPC_PWM}:
            raise SystemExit(f"{bag.name}: missing {BATTERY}, {PWM} or {MPC_PWM}")
        for conn, stamp, raw in reader.messages(connections=conns):
            msg = reader.deserialize(raw, conn.msgtype)
            if conn.topic == BATTERY:
                battery.append((repr(stamp / 1e9), msg.voltage, msg.current))
            elif conn.topic == MPC_PWM:
                n_mpc += 1
            else:
                if len(msg.channels) != CHANNELS:
                    raise SystemExit(f"{bag.name}: {len(msg.channels)} RC channels, not 18")
                pwm.append((repr(stamp / 1e9), *(int(x) for x in msg.channels)))
    check_mpc_count(pwm, n_mpc, bag.name)
    for name, rows, header in (
        ("battery", battery, ["time_s", "voltage_V", "current_A"]),
        ("pwm", pwm, ["time_s"] + [f"pwm{k}_us" for k in range(1, CHANNELS + 1)]),
    ):
        with (out_dir / f"{bag.stem}.{name}.csv").open("w", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(header)
            writer.writerows(rows)
    return len(battery), len(pwm), n_mpc


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    bag_dir, out_dir = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    for bag in sorted(bag_dir.glob("*.bag")):
        if bag.stem.startswith("wrench"):
            continue  # wrench-only bags: no battery or thruster commands
        n_battery, n_pwm, n_mpc = extract(bag, out_dir)
        print(f"{bag.name}: {n_battery} battery samples, {n_pwm} commands ({n_mpc} from the MPC)")


if __name__ == "__main__":
    main()
