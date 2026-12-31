"""Change only the selected output. Snapshot state before any mode switch."""

import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

import host_integration as host

DATA = Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local/share")) / "kde-hdr-calibration"
RUNS = DATA / "runs"
CONFIG = host.KWIN_CONFIG


def run(*args):
    cmd = host.command(*args)
    env = dict(os.environ, LC_ALL="C.UTF-8")
    for key in ("QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH", "QML2_IMPORT_PATH"):
        env.pop(key, None)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=14)
    except FileNotFoundError as exc:
        raise RuntimeError(f"{args[0]} is missing. Check the KDE calibration requirements.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{args[0]} stopped responding.") from exc
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout or "Failed to run " + cmd[0]).strip()[-600:])
    return p.stdout


def save(file, data):
    tmp = Path(file).with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, allow_nan=False))
    tmp.replace(file)


def output_info():
    return [
        o for o in json.loads(run("kscreen-doctor", "-j"))["outputs"] if o["connected"] and o["enabled"]
    ]


def connector(name):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
        raise ValueError("Invalid output")
    entries = [
        p
        for p in Path("/sys/class/drm").glob("card*-" + name)
        if (p / "status").read_text().strip() == "connected"
    ]
    if len(entries) != 1:
        raise RuntimeError("Cannot identify a unique connected " + name)
    return entries[0]


def setup(name, path=CONFIG):
    edid = (connector(name) / "edid").read_bytes()
    fingerprint = hashlib.md5(edid, usedforsecurity=False).hexdigest()
    # KWin replaces this file atomically. Open the current host file on each read.
    raw = run("cat", CONFIG) if host.IN_FLATPAK and Path(path) == CONFIG else Path(path).read_text()
    rows = next(row["data"] for row in json.loads(raw) if row["name"] == "outputs")
    cfg = next(
        (r for r in rows if r.get("edidHash") == fingerprint and r.get("connectorName") == name), None
    )
    if not cfg:
        raise RuntimeError("No saved Plasma settings match the current display")
    return {
        k: cfg.get(k)
        for k in (
            "connectorName",
            "edidHash",
            "edidIdentifier",
            "colorPowerTradeoff",
            "hdrIccProfilePath",
            "hdrColorProfileSource",
            "wideColorGamut",
            "highDynamicRange",
            "brightness",
            "sdrBrightness",
            "iccProfilePath",
            "colorProfileSource",
        )
    }


def ddc_bus(name):
    drm = connector(name)
    for entry in run("ddcutil", "detect", "--terse").split("\n\n"):
        if re.search(r"DRM connector:\s+" + re.escape(drm.name) + r"\s", entry):
            if not re.search(r"^Display \d+", entry.strip()):
                continue
            bus = re.search(r"/dev/i2c-(\d+)", entry)
            if bus:
                return bus[1]
    raise RuntimeError("Could not confirm the DDC/CI bus for " + name)


def ddc_read(bus):
    info = run("ddcutil", "--terse", "--bus", bus, "getvcp", "10", "12")
    values = re.findall(r"VCP (10|12) C (\d+) (\d+)", info)
    if len(values) != 2 or any(int(top) != 100 for _, _, top in values):
        raise RuntimeError("Expected brightness and contrast controls with a 0–100 range")
    return {k: int(v) for k, v, _ in values}


def control(bus, feature, value):
    if feature not in ("10", "12") or not 0 <= value <= 100:
        raise ValueError("Unsupported display control")
    run("ddcutil", "--bus", bus, "setvcp", feature, value)
    time.sleep(0.45)


def check_night_light():
    active = run(
        "busctl",
        "--user",
        "get-property",
        "org.kde.KWin.NightLight",
        "/org/kde/KWin/NightLight",
        "org.kde.KWin.NightLight",
        "running",
    )
    if active.strip() == "b true":
        raise RuntimeError("Night Light is active. Pause it before calibration.")


def settings(name, *fields):
    run("kscreen-doctor", *(f"output.{name}.{field}" for field in fields))


def snapshot(name, with_ddc):
    o = next((x for x in output_info() if x["name"] == name), None)
    if o is None:
        raise RuntimeError(f"{name} is inactive")
    cfg = setup(name)
    cfg.update(highDynamicRange=o["hdr"], wideColorGamut=o["wcg"], brightness=o["brightness"])
    if with_ddc:
        cfg["ddc"] = ddc_read(ddc_bus(name))
    return cfg


def assert_display(snapshot):
    name = snapshot["connectorName"]
    if setup(name)["edidHash"] != snapshot["edidHash"]:
        raise RuntimeError("A different monitor is connected. Refusing to change its settings.")
    return name


def confirmed(name, profile=None):
    out = next((entry for entry in output_info() if entry["name"] == name), None)
    if not out or not out["hdr"] or not out["wcg"]:
        raise RuntimeError("HDR and wide gamut must both be active on " + name)
    cfg = setup(name)
    if cfg["colorPowerTradeoff"] != "PreferAccuracy":
        raise RuntimeError("KWin is not using Prefer accuracy")
    if profile:
        if cfg["hdrColorProfileSource"] != "ICC" or cfg["hdrIccProfilePath"] != str(profile):
            raise RuntimeError("KWin did not select the requested HDR profile")
    elif cfg["hdrColorProfileSource"] != "EDID":
        raise RuntimeError("HDR EDID mode did not engage")
    return cfg


def hdr(name, profile=None):
    args = ["colorPowerTradeoff.preferAccuracy", "wcg.enable", "hdr.enable"]
    if profile:
        args += ["hdrIccProfile." + str(profile), "hdrColorProfileSource.ICC"]
    else:
        args += ["hdrColorProfileSource.EDID"]
    settings(name, *args)
    for _ in range(10):
        time.sleep(0.43)
        try:
            return confirmed(name, profile)
        except (RuntimeError, json.JSONDecodeError):
            pass
    return confirmed(name, profile)


def physical_hdr(before, profile, manage=True):
    name = assert_display(before)
    if manage:
        # On S3221QS, changing the backlight *after* the HDR handshake can cap
        # white at ~155 cd/m². Make both changes in SDR and let HDR start afresh.
        settings(name, "hdr.disable", "wcg.disable")
        time.sleep(3.7)
        bus = ddc_bus(name)
        control(bus, "12", 100)
        control(bus, "10", 100)
        time.sleep(1.0)
        check_controls(bus)
    hdr(name, profile)
    time.sleep(3.5)
    if manage:
        check_controls(ddc_bus(name))


def check_controls(bus):
    if ddc_read(bus) != {"10": 100, "12": 100}:
        raise RuntimeError("Monitor did not retain 100% brightness and contrast.")


def restore(before, keep_profile=None):
    name = assert_display(before)
    active = before["highDynamicRange"]
    managed = before.get("ddc")
    brightness = int(round(before["brightness"] * 100))
    if managed:
        settings(name, "hdr.disable", "wcg.disable", f"brightness.{brightness}")
        time.sleep(3.7)
        bus = ddc_bus(name)
        now = ddc_read(bus)
        for code in ["12", "10"]:
            if now[code] != managed[code]:
                control(bus, code, managed[code])
        if ddc_read(bus) != managed:
            raise RuntimeError("Unable to restore original DDC/CI controls")
    mode = lambda x: "enable" if x else "disable"
    profile = keep_profile or before.get("hdrIccProfilePath")
    source = "ICC" if keep_profile else (before.get("hdrColorProfileSource") or "EDID")
    fields = [
        f"brightness.{brightness}",
        "hdr." + mode(active),
        "wcg." + mode(before["wideColorGamut"]),
        "colorPowerTradeoff."
        + (
            "preferAccuracy"
            if keep_profile or before["colorPowerTradeoff"] == "PreferAccuracy"
            else "preferEfficiency"
        ),
    ]
    if profile:
        fields.append("hdrIccProfile." + str(profile))
    fields.append("hdrColorProfileSource." + source)
    settings(name, *fields)
    time.sleep(1.2)
    actual = snapshot(name, bool(managed))
    if actual["highDynamicRange"] != active or actual["wideColorGamut"] != before["wideColorGamut"]:
        raise RuntimeError("Check the restored HDR/WCG settings in System Settings")
    if managed and actual["ddc"] != managed:
        raise RuntimeError("Check the restored physical brightness and contrast")


def reference(name, peak=None):
    cfg = setup(name)
    # Plasma 6.8 uses ICC luminance as maximum reference, SDR brightness for EDID.
    top = peak if peak else cfg["sdrBrightness"]
    ref = 5.0 + (top - 5.0) * float(cfg["brightness"])
    if len(output_info()) == 1:
        # Validate against the protocol when the optional host diagnostic is available.
        try:
            info = run("wayland-info")
        except RuntimeError as exc:
            message = str(exc).lower()
            if any(part in message for part in ("not found", "no such file", "is missing")):
                return ref
            raise
        match = re.search(r"luminances \(cd/m²\): min [0-9.]+ max (\d+) reference (\d+)", info)
        if not match or (peak and abs(int(match[1]) - peak) > 1) or abs(int(match[2]) - ref) > 1.05:
            raise RuntimeError(
                "Unexpected compositor luminance range. Check the profile, brightness and HDR state."
            )
    return ref


def watch(before, profile, reference_nits, peak, manage):
    def check():
        name = assert_display(before)
        check_night_light()
        confirmed(name, profile)
        if abs(reference(name, peak) - reference_nits) > 0.02:
            raise RuntimeError("Brightness changed during the chart. Discarding mixed readings.")
        if manage:
            check_controls(ddc_bus(name))

    return check


def scene_level(name, level):
    if not 1 <= level <= 100:
        raise ValueError("Expected a brightness percent")
    settings(name, f"brightness.{level}")
    for _ in range(12):
        time.sleep(0.35)
        if abs(setup(name)["brightness"] - level / 100) < 0.0001:
            return
    raise RuntimeError("KDE did not set the expected HDR scene brightness.")


def select(before, profile, rendering, manage):
    name = assert_display(before)
    hdr(name, profile)
    scene_level(name, rendering.slider)
    time.sleep(1.2)
    check = watch(before, profile, rendering.reference, rendering.peak, manage)
    check()
    return check
