"""Measured HDR display model and BT.2020 -> device inverse for KWin.

Model the display's internal gamut conversion before the per-primary response.
Fitting raw primaries alone would count the display's channel clipping twice.
"""

import numpy as np
from scipy.interpolate import PchipInterpolator
from scipy.ndimage import map_coordinates
from scipy.optimize import least_squares

from engine.radiometry import BT2020, D65, Primaries, itp
from icc import DRIVE, SHAPER, T, grid

PROBE_PEAK = 305
SIDE = 81


def validate_raw(x, y):
    if x.shape != y.shape or x.ndim != 2 or x.shape[1] != 3 or not np.isfinite(y).all():
        raise ValueError("Incomplete measurement file")
    for value in (0, 100, 400):
        refs = y[np.all(np.isclose(x, value), axis=1), 1]
        if len(refs) < 2 or np.ptp(refs) > max(0.06, 0.04 * refs.mean()):
            raise ValueError(f"The {value} reference moved. Keep the sensor still and repeat.")
    neutral = np.ptp(x, axis=1) < 1e-6
    rise = y[neutral, 1][np.argsort(x[neutral, 0])]
    if rise.max() < 90 or rise.min() > 0.02 * rise.max() or np.min(np.diff(rise)) < -0.04 * rise.max():
        raise ValueError("Invalid grayscale response. Check HDR mode and the meter.")


def monotonic_axis(t, q):
    unique = np.unique(t)
    z = np.array([np.median(q[t == v]) for v in unique])
    z[0] = 0
    good = np.r_[True, z[1:] > np.maximum.accumulate(z[:-1]) + 0.00006]
    # Ignore the saturated tail. The earliest drive reaching the plateau is enough.
    good &= np.r_[True, np.maximum.accumulate(z[:-1]) < 0.994]
    t = unique[good]
    z = z[good]
    if len(t) < 6 or z[-1] < 0.85:
        raise ValueError("Inconsistent gray and primary maxima")
    return PchipInterpolator(t, z), PchipInterpolator(z, t), t[-1], z[-1]


class Panel:
    def __init__(self, x, y, limit=None):
        validate_raw(x, y)
        self.panel = Primaries(x, y)
        self.black = self.panel.black
        self.native = (self.panel.M / self.panel.M.sum(0)).T[:, :2]
        self.peak_raw = float(np.median(y[np.all(np.isclose(x, DRIVE), axis=1), 1]))
        q = self.panel.inverse(y)
        n = np.ptp(x, axis=1) < 1e-6
        self.axes = [monotonic_axis(x[n, 0], q[n, i]) for i in range(3)]
        self.maxq = np.array([min(1.0, a[3]) for a in self.axes])
        cap = min(self.panel.ceiling(), self.peak_raw * 0.985)
        self.peak = int(np.floor(cap * 0.98 / 5) * 5)
        while self.peak > 65 and np.any(self.panel.inverse(D65[None] * self.peak) > 0.98 * self.maxq):
            self.peak -= 5
        if self.peak < 70:
            raise ValueError("Insufficient D65 headroom")
        if limit:
            if limit > self.peak or limit < 70:
                raise ValueError(f"Requested peak exceeds the supported range of 70–{self.peak} nits")
            self.peak = int(limit)
        self.A = self.fit_matrix(x, q)
        if np.linalg.cond(self.A) > 8:
            raise ValueError("Unstable device inverse")
        self.Ainv = np.linalg.inv(self.A)
        self.sample_error = itp(self.predict(x), y)

    def fit_matrix(self, x, q):
        rows = []

        def fit_channel(i, f, t):
            # The row sums are fixed to one so that the gray axis stays anchored.
            other = [j for j in range(3) if i != j]

            def row(p):
                result = np.empty(3)
                result[i] = 1 - p.sum()
                result[other] = p
                return result

            def loss(p):
                y = f(np.clip(x @ row(p), 0, t))
                return (y - q[:, i]) / (0.06 + np.maximum(0, q[:, i]) ** 0.6)

            fit = least_squares(loss, [-0.05, -0.05], loss="soft_l1", f_scale=0.012, bounds=(-0.9, 0.32))
            return row(fit.x)

        for i, (f, _, t, _) in enumerate(self.axes):
            rows.append(fit_channel(i, f, t))
        return np.array(rows)

    def apparent(self, drive):
        u = drive @ self.A.T
        return np.column_stack([a[0](np.clip(v, 0, a[2])) for v, a in zip(u.T, self.axes, strict=True)])

    def predict(self, drive):
        return self.panel.xyz(self.apparent(drive))

    def to_drive(self, q):
        v = np.column_stack([a[1](np.clip(c, 0, a[3])) for c, a in zip(q.T, self.axes, strict=True)])
        return np.clip(v @ self.Ainv.T, 0, DRIVE)

    def stats(self):
        return dict(
            peak=self.peak,
            white_raw=self.peak_raw,
            black=self.black.tolist(),
            primaries=self.native.tolist(),
            matrix=self.A.tolist(),
            model_median=float(np.median(self.sample_error)),
            model_p90=float(np.percentile(self.sample_error, 90)),
        )


def evaluate_cube(cube, rgb, peak):
    p = np.interp(np.clip(rgb / peak, 0, 1), T, SHAPER) * (len(cube) - 1)
    return (
        np.column_stack([map_coordinates(cube[..., k], p.T, order=1, mode="nearest") for k in range(3)])
        ** 2
        * DRIVE
    )


class Rendering:
    """Translate between KWin scene-linear BT.2020 and the Mac engine's P3 EDR units."""

    def __init__(self, panel, white=109.07, source=1600.0):
        from engine.radiometry import P3, Aim

        self.model = panel
        self.aim = Aim(float(white), float(panel.peak), float(source)).measure(panel.panel)
        self.peak = panel.peak
        self.p3 = np.linalg.solve(P3, BT2020)
        # Leave enough headroom for the entire source shoulder. KDE's output
        # brightness is a scene reference in HDR, independent of the backlight.
        self.slider = int(np.floor(100 * (self.peak * 203 / source - 5) / (self.peak - 5)))
        if not 1 <= self.slider <= 99 or self.aim.peak < self.peak - 0.01:
            raise ValueError("Source range is incompatible with this screen and paper white")
        self.reference = 5 + (self.peak - 5) * self.slider / 100
        self.max_input = self.peak * 203 / self.reference

    def aim_xyz(self, pq_nits):
        from engine.gamut import mapped

        return mapped(self.aim, np.asarray(pq_nits) @ self.p3.T / 203.0)

    def cube(self, side=SIDE):
        g = grid(side)
        inputs = np.interp(g, SHAPER, T).reshape(-1, 3) * self.max_input
        result = []
        for k in range(0, len(inputs), 8192):
            desired = self.aim_xyz(inputs[k : k + 8192])
            q = self.model.panel.inverse(desired)
            result.append(np.sqrt(self.model.to_drive(q) / DRIVE))
        cube = np.vstack(result).reshape(g.shape)
        cube[0, 0, 0] = 0.0
        if not np.isfinite(cube).all():
            raise ValueError("Non-finite transformed color")
        return cube
