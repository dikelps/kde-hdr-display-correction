"""Colorimetry for a two-stage HDR calibration. Light is in cd/m²."""

from dataclasses import dataclass
import numpy as np
from scipy.interpolate import PchipInterpolator

P3 = np.array(
    [
        [0.4865709486, 0.2656676932, 0.1982172852],
        [0.2289745641, 0.6917385218, 0.0792869141],
        [0.0, 0.0451133819, 1.0439443689],
    ]
)
D65 = P3.sum(1)
BT2020 = np.array(
    [
        [0.6369580483, 0.1446169036, 0.1688809752],
        [0.262700212, 0.6779980715, 0.0593017165],
        [0.0, 0.028072693, 1.0609850577],
    ]
)
P3_TO_2020 = np.linalg.solve(BT2020, P3)
SRGB_TO_P3 = np.array(
    [
        [0.8224619689, 0.1775380312, 0.0],
        [0.0331941988, 0.9668058013, 0.0],
        [0.0170826307, 0.0723974406, 0.9105199286],
    ]
)
XYZ_LMS = (
    np.array([[1688, 2146, 262], [683, 2951, 462], [99, 309, 3688]]) / 4096.0 @ np.linalg.inv(BT2020)
)
ICT = np.array([[2048, 2048, 0], [6610, -13613, 7003], [17933, -17390, -543]]) / 4096.0
PQ_M1 = 2610.0 / 16384
PQ_M2 = 2523.0 / 32
C1, C2, C3 = 3424.0 / 4096, 2413.0 / 128, 2392.0 / 128


def pq(light):
    a = (np.maximum(light, 0.0) * 0.0001) ** PQ_M1
    return ((C1 + C2 * a) / (1.0 + C3 * a)) ** PQ_M2


def unpq(signal):
    r = np.clip(signal, 0.0, 1.0) ** (1.0 / PQ_M2)
    return 1.0e4 * (np.maximum(0.0, r - C1) / (C2 - C3 * r)) ** (1.0 / PQ_M1)


def ict(xyz):
    return (pq(xyz @ XYZ_LMS.T) @ ICT.T) * [720.0, 360.0, 720.0]


def itp(x, y):
    return np.linalg.norm(ict(x) - ict(y), axis=1)


def encode(x):
    return np.where(x <= 0.0031308, 12.92 * x, 1.055 * np.maximum(x, 0.0) ** (1.0 / 2.4) - 0.055)


def decode(x):
    return np.where(x <= 0.04045, x / 12.92, ((np.maximum(x, 0.0) + 0.055) / 1.055) ** 2.4)


def smooth(lo, hi, x):
    t = np.clip((x - lo) / (hi - lo), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def grays(x):
    return np.repeat(np.array(x)[:, None], 3, axis=1)


def triple(x):
    return np.repeat(np.asarray(x)[:, None], 3, axis=1)


def xyy(z):
    return np.column_stack([z[:, :2] / np.maximum(z.sum(1, keepdims=True), 1.0e-10), z[:, 1]])


def compress(x, e=0.4):
    return (np.maximum(0.0, x) + 0.0006) ** e - 0.0006**e


def expand(x, e=0.4):
    return np.maximum(0.0006**e + x, 0.0) ** (1.0 / e) - 0.0006


class Primaries:
    """Fit the changing chromaticity along each primary from its own ramp."""

    def __init__(self, rgb, xyz):
        self.black = black = xyz[np.all(rgb == 0.0, axis=1)].mean(0)
        if not np.isfinite(black).all() or black[1] < 0:
            raise ValueError("Need a valid black measurement")
        M = []
        data = []
        limit = []
        for k in range(3):
            ids = np.flatnonzero((rgb[:, k] > 0.0) & (np.count_nonzero(rgb, axis=1) == 1))
            ids = ids[np.argsort(rgb[ids, k])]
            if len(ids) < 5:
                raise ValueError("Not enough primary readings")
            z = xyz[ids] - black
            # Use a median on the upper plateau to avoid relying on a single sample.
            top = z[:, k].max()
            high = z[:, k] > 0.981 * top
            M.append(np.median(z[high], axis=0))
            data.append(z)
            limit.append(float(rgb[ids[np.where(high)[0][0]], k]))
        self.limit = np.array(limit)
        self.M = np.column_stack(M)
        if not np.isfinite(self.M).all() or np.linalg.cond(self.M) > 35.0 or np.any(self.M[1] <= 0):
            raise ValueError("Invalid primary measurement")
        self.inv = np.linalg.inv(self.M)
        self.curves = []
        for i, z in enumerate(data):
            v = z[:, i] / self.M[i, i]
            order = np.argsort(v)
            a = v[order]
            b = z[order]
            mask = (a > 0.00005) & (a < 0.986) & np.r_[True, np.diff(a) > 0.00006]
            xp = np.r_[0.0, a[mask], 1.0]
            xz = np.r_[np.zeros((1, 3)), b[mask], self.M[:, i][None]]
            self.curves.append(PchipInterpolator(xp, xz - xp[:, None] * self.M[:, i]))

    def xyz(self, p):
        return (
            p @ self.M.T + self.black + sum(c(np.clip(x, 0.0, 1.0)) for x, c in zip(p.T, self.curves))
        )

    def linear(self, z):
        return (z - self.black) @ self.inv.T

    def inverse(self, z):
        q = self.linear(z)
        for _ in range(4):
            q += (z - self.xyz(q)) @ self.inv.T
        return q

    def ceiling(self):
        d = D65 @ self.inv.T
        if np.min(d) <= 0.0:
            raise ValueError("Measured colors do not enclose D65")
        return float(np.min((0.987 + self.black @ self.inv.T) / d))


def source_limits(white, peak, floor):
    """Range for the source endpoint, in PQ nits before paper-white scaling.

    The knee of this Hermite shoulder is K = 1.5 P - 0.5 S in PQ
    coordinates relative to black. K >= W requires S <= 3 P - 2 W.
    At the lower end, reserve the last eighth of the PQ distance between
    paper white and peak for a smooth transition to the plateau. This
    reserve is a policy for auto mode, never a limit on explicit inputs.
    """
    if not 0.0 <= floor < white < peak:
        raise ValueError("Paper white needs to be below the measured D65 peak.")
    p = pq(peak - floor)
    w = pq(white - floor)

    def source(code):
        linear = unpq(min(float(pq(10000.0 - floor)), code))
        return min(10000.0, float((floor + linear) * 203.0 / white))

    return source(p + 0.25 * (p - w)), source(p + 2.0 * (p - w))


@dataclass
class Aim:
    white: float = 105.0
    peak: float = 365.0
    source_peak: float = 1600.0

    def __post_init__(self):
        if not (30.0 <= self.white < self.peak <= 2000.0 and 203.0 < self.source_peak <= 10000.0):
            raise ValueError("Need an SDR white below the selected peak and a valid PQ limit")

    def measure(self, panel):
        # Without expanding luminance an explicit low source peak may run
        # out of signal below the physical ceiling. Use that lower goal
        # for the solver, the verification reference and the report.
        self.peak = min(self.peak, panel.ceiling(), self.white * self.source_peak / 203.0)
        self.floor = float(panel.black[1])
        self.panel = panel
        self.span = self.white * self.source_peak / 203.0 - self.floor
        self.max_signal = self.peak - self.floor
        if not (0.0 <= self.floor < self.white < self.peak and self.span <= 1.0e4):
            raise ValueError("Inconsistent white, black or peak. Check the display and instrument.")
        self.reach = min(1.0, (pq(self.max_signal) - pq(0.0)) / (pq(self.span) - pq(0.0)))
        self.knee = max(0.0, 1.5 * self.reach - 0.5)
        if self.above_black(self.white) > self.knee_light() + 1.0e-6:
            _, limit = source_limits(self.white, self.peak, self.floor)
            raise ValueError(
                f"Preserving paper white requires a lower source peak. Set --source-peak at or below {np.floor(limit):.0f} cd/m², or lower paper white."
            )
        return self

    def above_black(self, y):
        if self.floor < 1.0e-8:
            return np.maximum(0.0, y)
        delta = y - self.floor
        w = self.floor * 0.5
        return np.maximum(0.0, delta - w) + np.clip(delta + w, 0.0, 2.0 * w) ** 2 / (4.0 * w)

    def knee_light(self):
        return unpq(pq(0.0) + self.knee * (pq(self.span) - pq(0.0)))

    def tone(self, linear):
        l = self.above_black(linear * self.white)
        if self.reach == 1.0:
            return np.minimum(l, self.span), np.zeros_like(l)
        k = self.knee
        top = self.reach
        unit = (pq(l) - pq(0.0)) / (pq(self.span) - pq(0.0))
        t = np.clip((unit - k) / (1.0 - k), 0.0, 1.0)
        u = (
            k
            + (top - k) * (3.0 * t * t - 2.0 * t**3)
            + min(1.0 - k, 3.0 * (top - k)) * t * (1.0 - t) ** 2
        )
        return np.where(unit <= k, l, unpq(pq(0.0) + u * (pq(self.span) - pq(0.0)))), t

    def neutral(self, above):
        floor = self.floor
        offset = self.panel.linear(floor * D65)
        span = float(np.max(-offset / (D65 @ self.panel.inv.T)))
        if span < 1.0e-8:
            return (above + floor)[:, None] * D65
        l = above / span
        w = min(0.70, 0.50 * floor / span)
        tint = np.minimum(l, 1.0) - np.maximum(0.0, w - np.abs(l - 1.0)) ** 2 / (4.0 * max(w, 1.0e-8))
        return D65 * (floor + above[:, None]) + (1.0 - tint[:, None]) * (self.panel.black - D65 * floor)
