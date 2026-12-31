"""Common, independent verification targets for the native and calibrated modes."""

import csv
import html
import json

import numpy as np

from display import save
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
        errors=delta.tolist(),
        expected=aim.tolist(),
        xyz=measured.tolist(),
        chart=chart.tolist(),
    )


def report(run, cal, base=None):
    series = [("Calibrated", cal)]
    if base:
        series.insert(0, ("KDE EDID", base))
    with (run / "verification.csv").open("w", newline="") as f:
        csvout = csv.writer(f)
        csvout.writerow(
            "mode R G B target_X target_Y target_Z measured_X measured_Y measured_Z dE_ITP".split()
        )
        for name, v in series:
            for c, z, m, e in zip(v["chart"], v["expected"], v["xyz"], v["errors"], strict=True):
                csvout.writerow([name, *c, *z, *m, e])
    save(run / "metrics.json", dict(corrected=cal, baseline=base))
    desktop = run / "desktop.jsonl"
    info = ""
    if desktop.exists():
        whites = [json.loads(line)[1][1] for line in desktop.read_text().splitlines()]
        info = f"Desktop white measured {(whites[0] + whites[-1]) / 2:.2f} cd/m². "
    rows = []
    for name, v in series:
        rows.append(
            f"<tr><th>{name}</th>"
            + "".join(
                f"<td>{v[k]:.2f}</td>"
                for k in ("median", "p95", "gray_median", "color_median", "peak_Y", "black_Y")
            )
            + "</tr>"
        )
    samples = []
    for i, (c, z, m, e) in enumerate(
        zip(cal["chart"], cal["expected"], cal["xyz"], cal["errors"], strict=True)
    ):
        xyz = np.array(m)
        x, y, _ = xyz / xyz.sum()
        rgb = " / ".join(f"{a:.2f}" for a in c)
        before = f"{base['errors'][i]:.2f}" if base else "—"
        samples.append(
            f"<tr><th>{i + 1}</th><td>{rgb}</td><td>{z[1]:.3f}</td><td>{m[1]:.3f}</td>"
            f"<td>{x:.4f}, {y:.4f}</td><td>{before}</td><td>{e:.2f}</td></tr>"
        )
    (
        run / "report.html"
    ).write_text(f"""<!doctype html><meta charset="utf-8"><title>HDR verification</title>
<style>body{{max-width:1040px;margin:48px auto;font:16px/1.5 system-ui;color:#edf2fa;background:#14181e;padding:0 24px}}
h1{{font-weight:550;font-size:38px}} h2{{font-size:20px;margin-top:38px}} p{{color:#b3c3d6}} small{{color:#59d5b2;font-weight:bold}}
table{{width:100%;font-variant-numeric:tabular-nums;border-collapse:collapse}}th,td{{text-align:right;padding:9px;border-bottom:1px solid #374050}}
th:first-child{{text-align:left}}td:last-child{{color:#7ce3c7}}@media print{{body,small,p,td:last-child{{color:black;background:white}}}}</style>
<small>HDR CALIBRATION &nbsp; / &nbsp; D65</small><h1>Display verification</h1><p>{html.escape(run.name)}</p>
<p>The {cal["count"]} test readings are separate from fitting. Paper white and peak are repeated checks. {"Both runs use the same PQ source levels. The two modes have different desktop white settings, so this comparison includes brightness and tone mapping." if base else ""} The target is the Mac D65 tone curve with a measured black floor. Color error is ΔE<sub>ITP</sub>. Lower is better.
The test colors use sRGB primaries in a BT.2020 container.</p>
<table><tr><th>Mode</th><th>Median</th><th>95th %</th><th>Gray median</th><th>Color median</th>
<th>Peak cd/m²</th><th>Black cd/m²</th></tr>{"".join(rows)}</table>
<h2>Highlight roll-off</h2>
<p>{info}Peak white measured {cal["peak_Y"]:.2f} cd/m².
The plot shows measured luminance against PQ source level, both in cd/m².</p>
{curve(cal, base)}
<h2>Individual readings</h2><p>Source red, green and blue PQ levels and luminance Y are in cd/m².
Chromaticity is CIE 1931 xy. The last two columns give the distance from target.</p>
<table><tr><th>#</th><th>BT.2020 source</th><th>Target Y</th><th>Measured Y</th>
<th>Measured xy</th><th>EDID</th><th>Corrected</th></tr>{"".join(samples)}</table>""")


def curve(cal, base):
    ids = [i for i, c in enumerate(cal["chart"]) if max(c) == min(c)]
    limit = max(cal["peak_Y"], cal["expected"][ids[-1]][1], base["peak_Y"] if base else 0) * 1.07
    xvals = [cal["chart"][i][0] for i in ids]

    def x(v):
        return 54 + 826 * v / xvals[-1]

    def y(v):
        return 254 - 230 * v / limit

    graph = [
        '<svg viewBox="0 0 924 300" role="img" aria-label="Gray luminance response" style="width:100%;font-size:14px;fill:currentColor">'
    ]
    for val in (0, cal["expected"][ids[xvals.index(203.0)]][1], cal["expected"][ids[-1]][1]):
        graph.append(
            f'<path stroke="#556370" d="M54 {y(val)}h826"/><text text-anchor="end" x="46" y="{y(val) + 5}">{val:.0f}</text>'
        )
    for val in (0, 203, 500, 800, 1200, xvals[-1]):
        if val != xvals[-1] and val > 0.92 * xvals[-1]:
            continue
        graph.append(f'<text text-anchor="middle" x="{x(val)}" y="280">{val:,.0f}</text>')
    series = [("Target", "#76acff", cal["expected"]), ("Measured", "#65e3bb", cal["xyz"])]
    if base:
        series.insert(0, ("KDE EDID", "#99a5b6", base["xyz"]))
    for j, (name, color, readings) in enumerate(series):
        graph.append(f'<text fill="{color}" x="{54 + 108 * j}" y="17">{name}</text>')
        points = [(x(v), y(readings[i][1])) for v, i in zip(xvals, ids, strict=True)]
        if name == "Measured":
            for (px, py), i in zip(points, ids, strict=True):
                graph.append(
                    f'<circle fill="{color}" cx="{px}" cy="{py}" r="4"><title>{cal["chart"][i][0]:g} PQ → {readings[i][1]:.3f} cd/m²</title></circle>'
                )
        else:
            line = " ".join(f"{a:.2f},{b:.2f}" for a, b in points)
            graph.append(f'<polyline stroke="{color}" points="{line}" fill="none" stroke-width="2.5"/>')
    return "".join(graph) + "</svg>"
