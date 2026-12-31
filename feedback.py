"""Bounded, smooth residual correction, learned on a separate feedback chart."""

import numpy as np
from scipy.interpolate import PchipInterpolator
from scipy.spatial.distance import cdist

from engine.radiometry import itp
from icc import DRIVE, SHAPER, T, grid
from model import evaluate_cube


def polar(u):
    norm = np.maximum(np.linalg.norm(u, axis=1, keepdims=True), 1.0e-7)
    return np.column_stack([u / norm / 0.38, np.log(norm) / 0.72])


def refine(render, cube, source, measured):
    p = render.model
    aim = render.aim_xyz(source)
    error = itp(aim, measured)
    if np.median(error) > 12 or abs(measured[0, 1] - render.aim.white) > 0.1 * render.aim.white:
        raise RuntimeError(
            "Profile verification failed before feedback. Check brightness and the meter."
        )
    if np.linalg.norm(measured[-1] - measured[0]) > 0.06 * render.aim.white:
        raise RuntimeError("Desktop white drifted during feedback")
    # Convert observed XYZ errors into changes of the actual LUT output coordinates.
    u = np.interp(source / render.max_input, T, SHAPER)
    v = evaluate_cube(cube, source, render.max_input)
    shift = p.to_drive(p.panel.inverse(aim)) - p.to_drive(p.panel.inverse(measured))
    delta = np.sqrt(np.clip((v + shift) / DRIVE, 0, 1)) - np.sqrt(v / DRIVE)
    cap = np.minimum(0.016, 0.006 + 0.04 * u.mean(1))[:, None]
    delta = np.clip(delta, -cap, cap)
    neutral = np.ptp(source, axis=1) < 1e-8
    knots = np.unique(u[neutral, 0])
    bias = [delta[neutral & (u[:, 0] == k)].mean(0) for k in knots]
    ramp = PchipInterpolator(np.r_[0.0, knots], np.vstack([np.zeros(3), bias]), axis=0)

    def neutral_shift(g):
        s = g.mean(1)
        dist = np.std(g, axis=1) / (0.028 + s)
        weight = np.exp(-0.5 * (dist / 0.27) ** 2)
        # Use conservative gains in the very dark, steep part of the response.
        amp = 0.58 + 0.18 * np.clip((s - 0.04) / 0.13, 0, 1)
        return ramp(np.minimum(s, knots[-1])) * (amp * weight)[:, None]

    c = ~neutral
    centers = polar(u[c])

    def kernel(points):
        return np.exp(-0.5 * cdist(points, centers, metric="sqeuclidean"))

    resid = 0.73 * delta[c] - neutral_shift(u[c])
    weights = np.linalg.solve(kernel(centers) + 0.23 * np.eye(len(centers)), resid)
    g = grid(len(cube)).reshape(-1, 3)
    corrections = []
    for start in range(0, len(g), 8192):
        coords = g[start : start + 8192]
        # Suppress any leakage from chromatic samples onto the neutral axis.
        sat = np.std(coords, axis=1) / (0.012 + coords.mean(1))
        w = 1.0 - np.exp(-((sat / 0.19) ** 2))
        corrections.append(neutral_shift(coords) + (kernel(polar(coords)) @ weights) * w[:, None])
    corrected = cube + np.vstack(corrections).reshape(cube.shape)
    corrected[0, 0, 0] = 0
    return np.clip(corrected, 0, 1)
