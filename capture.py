import json
import time
from pathlib import Path

import numpy as np

from icc import pq
from instrument import CCSS, Meter, Screen, measure


def capture(
    output,
    dest,
    chart,
    reference,
    size=480,
    correction=CCSS,
    phase="Measure",
    progress=print,
    settle=0.33,
    encoding="pq",
    check=None,
    meter_port=None,
    meter_backend=None,
):
    dest = Path(dest)
    if dest.exists():
        raise FileExistsError(dest)
    chart = np.asarray(chart)
    if not np.isfinite(chart).all() or chart.min() < 0 or reference <= 0:
        raise ValueError("Invalid chart or output reference white")
    # KWin absolute intent preserves white chromaticity and scales the source
    # reference (203 cd/m² for PQ) to the output reference before compositing.
    signals = pq(chart * (203 / reference)) if encoding == "pq" else chart
    if not ((signals >= 0) & (signals <= 1)).all():
        raise ValueError("Patch signal would clip")
    data = []
    with (
        Meter(correction, meter_port, meter_backend) as meter,
        Screen(output, encoding, size=size) as s,
        dest.open("x") as log,
    ):
        s.put(signals[0])
        time.sleep(0.7)
        for i, (x, rgb) in enumerate(zip(chart, signals, strict=True), 1):
            if check and (i == 1 or i % 20 == 0 or i == len(chart)):
                check()
            xyz = measure(s, meter, rgb, settle)
            data.append(xyz)
            print(json.dumps([x.tolist(), xyz.tolist()]), file=log, flush=True)
            progress(phase, i, len(chart), x, xyz)
            if phase == "Characterize":
                if i == 1 and xyz[1] < 20:
                    raise RuntimeError("Patch too dim. Check the diffuser and meter position.")
                if i == 3 and (data[1][1] < 70 or xyz[1] > 0.025 * data[1][1]):
                    raise RuntimeError("Meter did not see both the white and black patch.")
    return np.array(data)


def readings(dest):
    return tuple(
        np.array(col)
        for col in zip(*(json.loads(line) for line in Path(dest).read_text().splitlines()), strict=True)
    )
