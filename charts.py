"""Patch definitions. Raw drive is specified in PQ-equivalent nits per channel."""

import numpy as np

from engine.radiometry import BT2020, P3, SRGB_TO_P3, decode

SRGB = P3 @ SRGB_TO_P3
SRGB2020 = np.linalg.solve(BT2020, SRGB)
P32020 = np.linalg.solve(BT2020, P3)
HUES = np.vstack([np.eye(3), 1 - np.eye(3)])


def gray(values):
    return np.repeat(np.array(values, dtype=float)[:, None], 3, axis=1)


def characterize(dense=False):
    rows = [
        gray(
            [
                100,
                400,
                0,
                1,
                3,
                6,
                10,
                15,
                22,
                32,
                45,
                63,
                80,
                100,
                125,
                150,
                170,
                185,
                200,
                210,
                220,
                228,
                235,
                242,
                250,
                265,
                290,
                330,
                400,
                100,
            ]
        )
    ]
    axes = []
    for v in np.eye(3):
        axes += [v * x for x in [10, 25, 50, 75, 95, 120, 140, 160, 180, 198, 215, 232, 270, 320, 400]]
    for v in 1 - np.eye(3):
        axes += [v * x for x in [20, 65, 115, 190, 260, 340]]
    for v in HUES @ SRGB2020.T:
        axes += [v * x for x in [22, 75, 145, 205]]
    for v in HUES @ P32020.T:
        axes += [v * x for x in [96, 190]]
    rng = np.random.default_rng(742)
    for i in range(138 if dense else 54):
        p = rng.uniform(0.035, 1.0, 3) ** 1.6
        if i % 3 == 0:
            p = 1 - 0.36 * p
        v = p / p.max() * rng.uniform(4, 15) ** 2
        axes.append(v @ SRGB2020.T if i % 3 == 1 else v)
    rng.shuffle(axes)
    for k in range(0, len(axes), 36):
        rows.extend([axes[k : k + 36], gray([100])])
    rows.append(gray([0, 400, 100]))
    return np.maximum(0, np.vstack(rows))


def evaluation(peak):
    # Independent colors and luminances. No raw data are used as predictions.
    gray_test = gray(
        [0, 0.55, 1.7, 4, 9, 18, 36, 70, 110, 145, 190, 240, 0.91 * peak, 0.97 * peak, peak]
    )
    patches = np.array(
        [
            [0.91, 0.42, 0.21],
            [0.12, 0.57, 0.74],
            [0.54, 0.74, 0.28],
            [0.57, 0.33, 0.27],
            [0.8, 0.58, 0.46],
            [0.22, 0.29, 0.64],
            [0.48, 0.64, 0.90],
            [0.8, 0.22, 0.44],
            [0.77, 0.79, 0.36],
            [0.25, 0.74, 0.66],
            [0.56, 0.23, 0.7],
            [0.82, 0.78, 0.69],
        ]
    )
    colors = np.vstack(
        [
            HUES * min(0.44 * peak, 110),
            decode(patches) * min(0.68 * peak, 165),
            (0.11 + 0.86 * HUES) * 0.77 * peak,
        ]
    )
    return np.vstack([gray_test, colors @ SRGB2020.T])


def verify_chart(white, source=1600):
    """PQ source values. A 203-nit input maps to the desired desktop white."""
    ramp = sorted(
        set(
            [0.0, 1.1, 3.8, 9.0, 18.0, 35.0, 68.0, 105.0, 157.0, 203.0]
            + [float(p) for p in [265, 340, 410, 500, 650, 800, 1000, 1200, 1400] if p < source]
            + [float(source)]
        )
    )
    colors = evaluation(345)[15:] * 203 / white
    return np.vstack([gray(ramp), colors])


def feedback_chart(source):
    ramp = gray([203, source, 940, 610, 460, 325, 248, 189, 124, 82, 54, 30, 15, 7, 4.6, 2.6, 1.6, 0.8])
    v = np.vstack(
        [
            HUES * 176,
            (0.04 + 0.91 * HUES) * 275,
            HUES * 65,
            (0.25 + 0.74 * HUES) * 420,
            [[46, 118, 160], [280, 115, 60], [144, 78, 153], [180, 155, 88]],
        ]
    )
    return np.vstack([ramp, v @ SRGB2020.T, gray([203])])


def shadow_chart():
    return gray(
        [
            100,
            5,
            4.1,
            3.45,
            2.65,
            2.28,
            2,
            1.74,
            1.54,
            1.35,
            1.18,
            1.08,
            0.95,
            0.85,
            0.75,
            0.67,
            0.6,
            0.53,
            0.46,
            0.39,
            0.31,
            0.22,
            0.14,
            100,
        ]
    )
