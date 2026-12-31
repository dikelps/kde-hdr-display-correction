"""Gamut and tone mapping for the quick profile.
A joint local CIEDE2000 and ICtCp distance guides the less constrained
out-of-sRGB directions. A continuous shoulder limits all highlights.
"""

import numpy as np
from .radiometry import D65, SRGB_TO_P3, P3, ICT, XYZ_LMS, smooth, ict, pq

# Bradford adaptation D65 to D50, divided by the D50 white.
ADAPT = np.array(
    [
        [1.0867931998242768, 0.02376972121989208, -0.05208058009275194],
        [0.029581782535639378, 0.9904835184637784, -0.017078707710714666],
        [-0.011215760503748565, 0.01827204204884315, 0.9112354631962986],
    ]
)
C = np.array([[0.0, 116.0, 0.0], [500.0, -500.0, 0.0], [0.0, 200.0, -200.0]])


def lab(xyz, gradient=False, white=105.0):
    m = ADAPT / white
    q = xyz @ m.T
    f = np.where(q > (6 / 29) ** 3, np.cbrt(q), (841 / 108) * q + 4 / 29)
    v = f @ C.T - [16.0, 0.0, 0.0]
    if not gradient:
        return v
    df = np.where(q > (6 / 29) ** 3, 1.0 / (3 * np.cbrt(np.maximum(q, 1.0e-10)) ** 2), 841 / 108.0)
    return v, (C[None, :, :] * df[:, None, :]) @ m


def metric(xyz, white=105.0):
    # Local CIEDE2000 metric evaluated at the requested color. The off-diagonal
    # term handles the blue hue rotation. Use a small additional luminance weight.
    L, a, b = lab(xyz, white=white).T
    c2 = a * a + b * b
    g = 1.5 - 0.5 * np.sqrt(c2**3.5 / (c2**3.5 + 25.0**7))
    a = a * g
    c = np.sqrt(a * a + b * b)
    h = np.mod(np.arctan2(b, a), 2 * np.pi)
    T = (
        1.0
        - 0.17 * np.cos(h - np.pi / 6)
        + 0.24 * np.cos(2 * h)
        + 0.32 * np.cos(3 * h + np.pi / 30)
        - 0.20 * np.cos(4 * h - np.deg2rad(63))
    )
    Sl = 1.0 + 0.015 * (L - 50) ** 2 / np.sqrt(20 + (L - 50) ** 2)
    Sc = 1.0 + 0.045 * c
    Sh = 1.0 + 0.015 * c * T
    rot = -np.sqrt(c**7 / (c**7 + 25.0**7)) * np.sin(
        np.deg2rad(60) * np.exp(-(((np.rad2deg(h) - 275) / 25) ** 2))
    )
    vec = np.zeros((len(a), 3, 3))
    vec[:, 0, 0] = 1.10 / Sl
    x = np.cos(h)
    y = np.sin(h)
    vec[:, 1, 1] = g * (x / Sc - rot * y / Sh)
    vec[:, 1, 2] = y / Sc + rot * x / Sh
    vec[:, 2, 1] = -g * y * np.sqrt(1 - rot**2) / Sh
    vec[:, 2, 2] = x * np.sqrt(1 - rot**2) / Sh
    return vec


def nearest_box(H, un, lo=0.0, hi=0.994):
    # 3D box-constrained convex quadratic. Evaluate the interior, faces, edges
    # and vertices so a channel can leave a limit during optimization.
    best = np.clip(un, lo, hi)

    def loss(d):
        return np.einsum("ni,nij,nj->n", d, H, d)

    score = loss(best - un)

    def retain(candidate):
        np.clip(candidate, lo, hi, out=candidate)
        err = loss(candidate - un)
        use = err < score
        best[use] = candidate[use]
        score[use] = err[use]

    A = np.linalg.inv(H)
    for i in range(3):
        edge = un.copy()
        other = np.array([j for j in range(3) if j != i])
        for bound in (lo, hi):
            xc = un + ((bound - un[:, i]) / A[:, i, i])[:, None] * A[:, :, i]
            retain(xc)
            for limit in (lo, hi):
                edge[:, other] = [bound, limit]
                edge[:, i] = (
                    un[:, i] - np.sum(H[:, i, other] * (edge[:, other] - un[:, other]), 1) / H[:, i, i]
                )
                retain(edge)
    return best


def project(xyz, q, r, white):
    p = q.clip(0, 0.994)
    target = lab(xyz, white=white)
    W = metric(xyz, white)
    for _ in range(4):
        z = r.xyz(p)
        now, J = lab(z, True, white)
        sens = np.stack([f(p[:, i], nu=1) for i, f in enumerate(r.curves)], axis=2) + r.M[None, :, :]
        grad = W @ J @ sens
        e = W @ (target - now)[..., None]
        gram = grad.transpose(0, 2, 1) @ grad
        reg = np.trace(gram, axis1=1, axis2=2) * 0.00004 + 0.0001
        H = gram + reg[:, None, None] * np.eye(3)
        delta = np.linalg.solve(H, grad.transpose(0, 2, 1) @ e)[..., 0]
        p = nearest_box(H, p + delta)
    return p


def differential(z):
    w = z @ XYZ_LMS.T
    # Centered finite difference on the normalized PQ encoding.
    h = np.maximum(1.0e-9, np.abs(w) * 0.0001)
    d = (pq(w + h) - pq(w - h)) / (2.0 * h)
    return (np.array([[720.0], [360.0], [720.0]]) * ICT * d[:, None, :]) @ XYZ_LMS


def project_mixed(xyz, q, r, white, k=0.38, power=4):
    p = q.clip(0, 0.994)
    W = metric(xyz, white)
    target0 = lab(xyz, white=white)
    target1 = ict(xyz)
    for _ in range(power):
        z = r.xyz(p)
        a, J = lab(z, True, white)
        sens = np.stack([f(p[:, i], nu=1) for i, f in enumerate(r.curves)], axis=2) + r.M[None, :, :]
        grad = np.concatenate([W @ J, k * differential(z)], axis=1) @ sens
        e = np.concatenate([W @ (target0 - a)[..., None], k * (target1 - ict(z))[..., None]], axis=1)
        gram = grad.transpose(0, 2, 1) @ grad
        reg = np.trace(gram, axis1=1, axis2=2) * 0.00004 + 0.0001
        H = gram + reg[:, None, None] * np.eye(3)
        delta = np.linalg.solve(H, grad.transpose(0, 2, 1) @ e)[..., 0]
        p = nearest_box(H, p + delta)
    return p


def mapped(aim, x):
    panel = aim.panel
    xyz = x @ P3.T
    Y = xyz[:, 1]
    above, t = aim.tone(Y)
    n = aim.neutral(above)
    intensity = aim.white * np.max(x, axis=1)
    visible = aim.above_black(intensity)
    span = float(np.max(-panel.linear(aim.floor * D65) / (D65 @ panel.inv.T)))
    if span > 1.0e-7:
        rate = visible / span
        b = min(0.70, 0.5 * aim.floor / span)
        availability = np.minimum(rate, 1.0) - np.maximum(0.0, b - np.abs(rate - 1.0)) ** 2 / (4.0 * b)
    else:
        availability = 1.0
    room = (visible + aim.floor * availability) / np.maximum(intensity, 1.0e-7)
    gain = np.minimum(aim.white * room, n[:, 1] / np.maximum(Y, 1.0e-8))
    raw = n + (xyz - Y[:, None] * D65) * gain[:, None]
    a = smooth(aim.white, min(aim.peak, 1.65 * aim.white), n[:, 1])
    neutral = panel.linear(n)
    diff = (raw - n) @ panel.inv.T
    remaining = panel.linear(aim.peak * D65) - neutral
    edge = np.maximum(diff / np.maximum(1.0e-7, remaining), -diff / np.maximum(1.0e-7, neutral))
    shrink = 1.0 - t * t
    amt = shrink / np.cbrt(1.0 + np.sum(edge**3, axis=1) * shrink**3)
    high = n + (raw - n) * amt[:, None]
    low = a < 1.0
    if not low.any():
        return high
    # Normalize the load of the leading primary by its measured headroom.
    top = panel.linear(aim.peak * D65)
    v = panel.linear(raw[low]) / np.maximum(top, 1.0e-8)
    load = np.maximum(0.0, v)
    bend = 0.45 * smooth(0.50, 1.90, np.sum(load**8, axis=1) ** 0.125)
    w = a[low] + (1.0 - a[low]) * bend
    inp = x[low]
    base = raw[low].copy()
    u = panel.inverse(base)
    clip = ((u < 0.0) | (u > 0.994)).any(1)
    if clip.any():
        z = base[clip]
        q = u[clip]
        display = panel.xyz(project(z, q, panel, aim.white))
        # Preserve the colorimetric sRGB region exactly.
        lin = inp[clip] @ np.linalg.inv(SRGB_TO_P3).T
        peak = np.maximum(1.0e-8, inp[clip].max(1))
        dist = np.linalg.norm(np.minimum(0.0, lin), axis=1) / (0.038 + peak)
        h = smooth(0.001, 0.029, dist)
        mix = h + (1.0 - h) * smooth(1.0, 1.67, peak)
        k = mix > 0.0
        if k.any():
            dest = panel.xyz(project_mixed(z[k], q[k], panel, aim.white))
            display[k] += (dest - display[k]) * mix[k, None]
        base[clip] = display
    high[low] = base + (high[low] - base) * w[:, None]
    return high
