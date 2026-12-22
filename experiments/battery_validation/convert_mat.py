"""Convert Panasonic 18650PF .mat files (MATLAB v5, struct ``meas``) to plain CSV.

Reads only numeric arrays with scipy.io.loadmat; no code from the dataset is executed.
Run with an interpreter that has scipy, in isolated mode:

    python -I convert_mat.py <input_dir> <output_dir>

Output: one CSV per .mat with columns
time_s, voltage_V, current_A, ah_Ah, battery_temp_C, chamber_temp_C
Sign convention of the dataset is kept: current < 0 = discharge.
"""

import csv
import pathlib
import sys

import numpy as np
from scipy.io import loadmat

FIELDS = (
    ("time_s", "Time"),
    ("voltage_V", "Voltage"),
    ("current_A", "Current"),
    ("ah_Ah", "Ah"),
    ("battery_temp_C", "Battery_Temp_degC"),
    ("chamber_temp_C", "Chamber_Temp_degC"),
)


def convert(src, dst):
    meas = loadmat(src, squeeze_me=False, struct_as_record=True)["meas"][0, 0]
    names = meas.dtype.names
    cols = []
    for _out_name, mat_name in FIELDS:
        if mat_name not in names:
            raise KeyError(f"{src.name}: field {mat_name} missing (has {names})")
        cols.append(np.asarray(meas[mat_name], dtype=float).ravel())
    n = {len(c) for c in cols}
    if len(n) != 1:
        raise ValueError(f"{src.name}: unequal column lengths {n}")
    with dst.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([f for f, _ in FIELDS])
        for row in zip(*cols, strict=True):
            # Time keeps full precision (repeated timestamps at 6 digits would lose samples).
            w.writerow([repr(float(row[0]))] + [f"{x:.6g}" for x in row[1:]])
    return len(cols[0])


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    src_dir, out_dir = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    for src in sorted(src_dir.glob("*.mat")):
        stem = src.stem.split(" ", 1)[-1].replace(" ", "_")
        n = convert(src, out_dir / f"{stem}.csv")
        print(f"{src.name} -> {stem}.csv ({n} rows)")


if __name__ == "__main__":
    main()
