"""Compare the measured verification patches with the calibration targets."""

import numpy as np

from engine.radiometry import itp


def assess(chart, measured, rendering):
    aim = rendering.aim_xyz(chart)
    gray = np.ptp(chart, axis=1) < 1e-6
    delta = itp(measured, aim)
    xyy = measured[:, :2] / np.maximum(measured.sum(1)[:, None], 1e-8)
    peak_id = np.argmax(np.where(gray, chart[:, 1], -1))
    white_id = np.argmin(np.where(gray, abs(chart[:, 1] - 203), np.inf))
    errors = np.abs(measured[gray, 1] - aim[gray, 1])
    return dict(
        count=len(chart),
        median=float(np.median(delta)),
        mean=float(delta.mean()),
        maximum=float(delta.max()),
        p95=float(np.percentile(delta, 95)),
        gray_median=float(np.median(delta[gray])),
        color_median=float(np.median(delta[~gray])),
        gray_mean_abs_nits=float(errors.mean()),
        white_xy=xyy[white_id].tolist(),
        white_Y=float(measured[white_id, 1]),
        peak_Y=float(measured[peak_id, 1]),
        peak_xy=xyy[peak_id].tolist(),
        black_Y=float(measured[0, 1]),
        gray_monotone=bool(np.all(np.diff(measured[gray, 1]) > -0.02)),
    )
