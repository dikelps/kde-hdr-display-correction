"""Calibration runner. Each launch has its own audit trail and restoration point."""

import argparse
import fcntl
import hashlib
import json
import select
import shutil
import signal
import sys
import time
import traceback
from datetime import datetime
from functools import partial
from pathlib import Path

import numpy as np

import display as d
from capture import capture, readings
from charts import characterize, feedback_chart, shadow_chart, verify_chart
from engine.radiometry import BT2020, pq
from feedback import refine
from icc import DRIVE, PROBE_SHAPER, grid, write_profile
from instrument import Meter, Screen, list_meters, sample_files
from model import PROBE_PEAK, SIDE, Panel, Rendering
from verification import assess

SOURCE_PEAK = 1600.0
DISPLAY_RGB = np.linalg.inv(BT2020)


def event(phase, **kwargs):
    print(json.dumps(dict(phase=phase, **kwargs)), flush=True)


def progress(phase, i, n, x, xyz):
    event(phase, index=i, count=n, patch=x.tolist(), reading=xyz.tolist())


def read(file):
    return json.loads(Path(file).read_text())


def folder_for(output):
    return d.DATA / ("selected-" + d.setup(output)["edidHash"] + ".json")


def selected(output):
    f = folder_for(output)
    return Path(read(f)["folder"]) if f.exists() else None


def select_result(output, folder):
    result = read(folder / "result.json")
    if result["edid"] != d.setup(output)["edidHash"]:
        raise ValueError("This calibration belongs to a different display.")
    d.save(folder_for(output), dict(folder=str(folder)))


def make_folder(name):
    folder = d.RUNS / (datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-" + name)
    folder.mkdir(parents=True)
    return folder


def parameters(folder, render, profile, ccss, desktop, measured):
    sdr = read(folder / "sdr.json")
    return dict(
        edid=sdr["edidHash"],
        output=sdr["connectorName"],
        profile=profile.name,
        checksum=hashlib.sha256(profile.read_bytes()).hexdigest(),
        side=SIDE,
        created=datetime.now().astimezone().isoformat(timespec="seconds"),
        paper=render.aim.white,
        source=render.aim.source_peak,
        desktop=float(np.mean(desktop[[0, -1], 1])),
        desktop_xy=(desktop[0, :2] / desktop[0].sum()).tolist(),
        slider=render.slider,
        scene_reference=render.reference,
        ddc=False,
        meter=str(ccss) if ccss else None,
        knee=float(render.aim.knee_light() + render.aim.floor),
        median=measured["median"],
        p95=measured["p95"],
        peak_Y=measured["peak_Y"],
        **render.model.stats(),
    )


def rebuild(folder):
    raw, xyz = readings(folder / "characterize.jsonl")
    if (folder / "shadows.jsonl").exists():
        extra, low = readings(folder / "shadows.jsonl")
        raw, xyz = np.vstack([raw, extra]), np.vstack([xyz, low])
    return Panel(raw * DRIVE / PROBE_PEAK, xyz)


def rendering(folder, result):
    model = rebuild(folder)
    if result.get("peak_limit") is not None:
        model.peak = min(model.peak, result["peak_limit"])
    return Rendering(model, result["paper"], result["source"])


def verified_profile(folder):
    result = read(folder / "result.json")
    profile = folder / result["profile"]
    if hashlib.sha256(profile.read_bytes()).hexdigest() != result["checksum"]:
        raise ValueError("Saved ICC changed since the last verification.")
    return result, profile


def check_quality(summary, desktop, render):
    white = desktop[[0, -1], 1].mean()
    if abs(white - render.aim.white) > 0.045 * render.aim.white:
        raise RuntimeError(f"Measured paper white {white:.1f} is outside tolerance")
    if np.linalg.norm(np.array(summary["white_xy"]) - [0.3127, 0.3290]) > 0.007:
        raise RuntimeError("Measured paper white is too far from D65")
    if (
        summary["median"] > 5.0
        or summary["p95"] > 16.0
        or abs(summary["peak_Y"] - render.peak) > 0.07 * render.peak
    ):
        raise RuntimeError("Measured errors are too high. Check the meter position and monitor settings.")


def validate(folder, r, check, capture_patches):
    gray = np.repeat(np.array([1.0, 0.5, 0.25, 0.75, 1.0])[:, None], 3, axis=1)
    desktop = capture_patches(
        folder / "desktop.jsonl", gray, 203, phase="Desktop", encoding="sdr", check=check,
    )
    chart = verify_chart(r.aim.white, r.aim.source_peak)
    actual = capture_patches(
        folder / "verification.jsonl", chart, 203, phase="Verification", check=check,
    )
    score = assess(chart, actual, r)
    d.save(folder / "metrics.json", dict(corrected=score))
    check_quality(score, desktop, r)
    return desktop, score


def sdr_config(before, previous):
    ref = before.copy()
    if before["highDynamicRange"] and previous:
        ref = read(previous / "sdr.json")
        ref["connectorName"] = before["connectorName"]
    ref["highDynamicRange"] = False
    ref["wideColorGamut"] = False
    ref.pop("ddc", None)
    return ref


def control_message(step):
    line = sys.stdin.readline()
    if not line:
        raise Cancelled("The calibration window closed")
    try:
        message = json.loads(line)
    except json.JSONDecodeError as exc:
        raise ValueError("Invalid reply from the calibration window") from exc
    if not isinstance(message, dict) or message.get("step") != step:
        raise ValueError("The calibration window replied to the wrong step")
    return message


def await_step(step, **values):
    event("Step", step=step, **values)
    return control_message(step)


def white_balance(xyz):
    x, y, z = xyz
    if y <= 0.01 or x + y + z <= 0.01:
        return dict(nits=0.0, rgb=None, xy=None)
    rgb = DISPLAY_RGB @ (xyz / y)
    return dict(nits=float(y), rgb=rgb.tolist(), xy=[float(x / (x + y + z)), float(y / (x + y + z))])


def adjust_white(args, reference, check):
    event("Step", step="adjust")
    signal = float(pq(PROBE_PEAK * 203 / reference))
    with Meter(args.correction, args.meter_port, args.meter_backend) as meter:
        with Screen(args.output) as screen:
            screen.put([signal] * 3)
            time.sleep(0.6)
            count = 0
            while True:
                if count % 6 == 0:
                    check()
                reading = white_balance(meter.read())
                event("Balance", **reading)
                count += 1
                if select.select([sys.stdin], [], [], 0.25)[0]:
                    control_message("adjust")
                    return reading["nits"]


def read_targets(default_white, observed_peak):
    values = await_step("targets", white=default_white, observed_peak=observed_peak)
    white = default_white if values.get("white") is None else float(values["white"])
    peak = None if values.get("peak") is None else int(values["peak"])
    validate_targets(white, peak)
    return white, peak


def validate_targets(white, peak):
    if white is not None and not 30 <= white <= 270:
        raise ValueError("Paper white must be between 30 and 270 nits.")
    if peak is not None and (not 70 <= peak <= 2000 or (white is not None and peak <= white)):
        raise ValueError("Choose a peak between 70 and 2,000 nits that is brighter than paper white.")


def equipment():
    displays = []
    for output in d.output_info():
        connector = output["name"]
        if connector.startswith("eDP"):
            continue
        config = d.setup(connector)
        current = selected(connector)
        displays.append(dict(
            connector=connector, name=config["displayName"], hdr=output["hdr"],
            saved=bool(current and (current / "result.json").is_file()),
        ))
    available, meters = list_meters()
    event(
        "Equipment", displays=displays, meters=meters, tools=available,
        corrections=[str(path) for path in sample_files()],
        recovery=(d.DATA / "recovery.json").exists(),
    )


def calibrate(args, before, folder):
    name = args.output
    d.check_night_light()
    capture_patches = partial(
        capture, name, correction=args.correction, meter_port=args.meter_port,
        meter_backend=args.meter_backend, progress=progress,
    )
    if before["highDynamicRange"] or before["wideColorGamut"]:
        event("Preparing SDR")
        d.restore(sdr_config(before, selected(name)))
        time.sleep(2)
    await_step("sdr")
    d.assert_display(before)
    sdr = d.snapshot(name)
    if sdr["highDynamicRange"] or sdr["wideColorGamut"]:
        raise RuntimeError("Switch the selected display to SDR before measuring paper white.")
    d.save(folder / "sdr.json", sdr)
    event("Measuring SDR white")
    refs = capture_patches(
        folder / "paper.jsonl", np.ones((3, 3)), 203, phase="SDR white", encoding="sdr",
    )
    white = float(np.median(refs[:, 1]))
    if not 30 <= white <= 270:
        raise RuntimeError(
            f"SDR white measured {white:.1f} nits. Adjust the monitor to a comfortable "
            "level between 30 and 270 nits and try again."
        )
    if np.ptp(refs[:, 1]) > 0.025 * white:
        raise RuntimeError("SDR white changed between readings. Check the meter and display settings.")
    await_step("hdr", white=white)
    event("Preparing HDR", white=white)
    probe = write_profile(
        folder / "probe.icc", "HDR measurement", PROBE_PEAK, grid(17), shaper=PROBE_SHAPER
    )
    d.physical_hdr(before, probe)
    ref = d.reference(name, PROBE_PEAK)
    check = d.watch(before, probe, ref, PROBE_PEAK)
    check()
    observed_peak = adjust_white(args, ref, check)
    white, peak = read_targets(white, observed_peak)
    check()
    raw = characterize() * PROBE_PEAK / DRIVE
    capture_patches(
        folder / "characterize.jsonl", raw, ref, phase="Characterize", check=check,
    )
    capture_patches(
        folder / "shadows.jsonl",
        shadow_chart() * PROBE_PEAK / DRIVE,
        ref,
        phase="Shadow detail",
        check=check,
    )
    event("Fitting the display")
    model = rebuild(folder)
    if peak is not None:
        model.peak = min(model.peak, peak)
    r = Rendering(model, white, SOURCE_PEAK)
    event("Building the 3D LUT", peak=r.peak)
    cube = r.cube()
    first = write_profile(folder / "trial.icc", "HDR feedback", r.peak, cube, model.native)
    check = d.select(before, first, r)
    fb = feedback_chart(r.aim.source_peak)
    obs = capture_patches(
        folder / "feedback.jsonl", fb, 203, phase="Feedback", check=check,
    )
    event("Refining the 3D LUT")
    cube = refine(r, cube, fb, obs)
    label = f"HDR D65 {white:.1f} / {r.peak} nits"
    profile = write_profile(folder / f"{name}-HDR-D65.icc", label, r.peak, cube, model.native)
    check = d.select(before, profile, r)
    desktop, score = validate(folder, r, check, capture_patches)
    result = parameters(folder, r, profile, args.correction, desktop, score)
    result.update(peak_limit=peak, meter_port=args.meter_port, meter_backend=args.meter_backend)
    await_step("review", white=result["desktop"], peak=result["peak_Y"], folder=str(folder))
    check()
    d.save(folder / "result.json", result)
    select_result(name, folder)


def existing(args, before, source):
    result, profile = verified_profile(source)
    if result["edid"] != before["edidHash"]:
        raise ValueError("Wrong display for this profile")
    if args.action == "sdr":
        event("Restoring SDR")
        sdr = read(source / "sdr.json")
        sdr["connectorName"] = args.output
        d.restore(sdr, profile)
    elif args.action == "restore":
        event("Restoring the previous setup")
        original = read(source / "before.json")
        original["connectorName"] = args.output
        d.restore(original)
    else:
        event("Applying calibrated HDR")
        r = rendering(source, result)
        managed = result.get("ddc", False)
        d.physical_hdr(before, profile, managed)
        d.select(before, profile, r, managed)
    if args.action in ("apply", "sdr"):
        select_result(args.output, source)


class Cancelled(Exception):
    pass


def cancel(*_):
    raise Cancelled("Operation cancelled")


def main():
    a = argparse.ArgumentParser(description="KDE HDR Calibration")
    a.add_argument("action", choices=["devices", "guide", "apply", "sdr", "restore", "recover"])
    a.add_argument("--output", help="KDE connector name shown by devices")
    a.add_argument("--run", help="Saved calibration directory")
    a.add_argument("--correction", help="Optional CCSS or CCMX meter correction")
    a.add_argument("--meter-port", type=int, help="Colorimeter port shown by devices")
    a.add_argument("--meter-backend", choices=["system", "displaycal"])
    args = a.parse_args()
    if args.action == "devices":
        equipment()
        return
    if args.correction == "none":
        args.correction = None
    if args.meter_port is not None and args.meter_port < 1:
        raise ValueError("Choose a meter port shown by devices.")
    d.DATA.mkdir(parents=True, exist_ok=True)
    with (d.DATA / "session.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another calibration is already running") from None
        run_operation(args)


def run_operation(args):
    pending = d.DATA / "recovery.json"
    if args.action == "recover":
        if pending.exists():
            d.restore(read(pending))
            pending.unlink()
        event("Done")
        return
    if pending.exists():
        raise RuntimeError("A previous operation stopped. Use Recover first.")
    if not args.output:
        outputs = [entry["name"] for entry in d.output_info() if not entry["name"].startswith("eDP")]
        if len(outputs) != 1:
            raise ValueError("Choose the display with --output. Use devices to list connectors.")
        args.output = outputs[0]
    guiding = args.action == "guide"
    if guiding:
        if args.correction:
            correction = Path(args.correction)
            if not correction.is_file() or correction.suffix.lower() not in (".ccss", ".ccmx"):
                raise ValueError("Select a readable CCSS or CCMX meter correction.")
        if args.meter_port is None or args.meter_backend is None:
            raise ValueError("Select a colorimeter before starting the guide.")
        before = d.snapshot(args.output)
        folder = make_folder(args.output)
        d.save(folder / "before.json", before)
        if args.correction:
            stored = folder / ("meter-correction" + correction.suffix.lower())
            shutil.copyfile(correction, stored)
            args.correction = str(stored)
    else:
        source = Path(args.run).resolve() if args.run else selected(args.output)
        if not source:
            raise ValueError("No calibration for this output yet.")
        managed = read(source / "result.json").get("ddc", False)
        before = d.snapshot(args.output, managed)
    event("Starting")
    d.save(pending, before)
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, cancel)
    try:
        if guiding:
            calibrate(args, before, folder)
        else:
            existing(args, before, source)
    except BaseException:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        event("Restoring the previous setup")
        d.restore(before)
        pending.unlink()
        raise
    pending.unlink()
    if guiding:
        event("Done", folder=str(folder))
    else:
        event("Done")


if __name__ == "__main__":
    try:
        main()
    except Cancelled:
        event("Cancelled")
        sys.exit(2)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        event("Error", message=str(e))
        sys.exit(1)
