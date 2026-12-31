"""Wayland patch presentation and an interactive ArgyllCMS spotread session."""

import contextlib
import os
import re
import select
import shutil
import subprocess
import time
from pathlib import Path

import numpy as np
import pexpect

import host_integration as host

ROOT = Path(__file__).resolve().parent
FLATPAK = "net.displaycal.DisplayCAL"
DISPLAYCAL_SAMPLES = Path.home() / ".var/app" / FLATPAK / "data/ArgyllCMS"
CCSS = DISPLAYCAL_SAMPLES / "PFS_Phosphor_Family_31Jan17.ccss"
PORT_LINE = re.compile(r"^\s*(\d+)\s*=\s*'(.+)'\s*$", re.MULTILINE)


def meter_command(backend, correction=None, *options):
    args = ["-X", str(correction)] if correction else []
    if backend == "system":
        return host.command("spotread", *args, *options)
    if backend == "displaycal":
        access = [f"--filesystem={correction}:ro"] if correction else []
        return host.command(
            "flatpak", "run", "--die-with-parent", *access, "--command=spotread", FLATPAK, *args, *options,
        )
    raise ValueError("Unknown meter backend")


def list_meters():
    installed = False
    for backend in ("system", "displaycal"):
        try:
            result = subprocess.run(
                meter_command(backend, None, "-?"),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                text=True, errors="replace", timeout=12,
                env=dict(os.environ, LC_ALL="C"),
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if "instrument port" not in result.stdout.lower():
            continue
        installed = True
        meters = [
            dict(port=int(port), name=label, backend=backend)
            for port, label in PORT_LINE.findall(result.stdout)
        ]
        if meters:
            return installed, meters
    return installed, []


def sample_files():
    return sorted(
        (
            path for path in DISPLAYCAL_SAMPLES.iterdir()
            if path.is_file() and path.suffix.lower() in (".ccss", ".ccmx")
        ),
        key=lambda path: path.name.casefold(),
    ) if DISPLAYCAL_SAMPLES.is_dir() else []


class Screen:
    def __init__(self, output, mode="pq", peak=300, size=480):
        self.command = [str(ROOT / "native/build/patch"), output, str(size), mode, str(peak)]

    def __enter__(self):
        self.p = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self.expect("READY")
            return self
        except BaseException:
            self.__exit__()
            raise

    def expect(self, status):
        if not select.select([self.p.stdout], [], [], 8)[0]:
            raise RuntimeError("No frame from the compositor. Is the display asleep or locked?")
        if self.p.stdout.readline().strip() != status:
            msg = self.p.stderr.read() if self.p.poll() is not None else ""
            raise RuntimeError("Patch renderer stopped. " + msg.strip())

    def put(self, rgb):
        rgb = np.asarray(rgb, float)
        if rgb.shape != (3,) or not np.all((rgb >= 0) & (rgb <= 1)):
            raise ValueError(f"Patch out of range {rgb}")
        self.p.stdin.write(" ".join(f"{x:.10f}" for x in rgb) + "\n")
        self.p.stdin.flush()
        self.expect("FRAME")

    def __exit__(self, *args):
        with contextlib.suppress(BrokenPipeError):
            self.p.stdin.close()
        try:
            self.p.wait(1)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
        self.p.stdout.close()
        self.p.stderr.close()


class Meter:
    def __init__(self, correction=None, port=None, backend=None):
        if backend is None:
            if not host.IN_FLATPAK and shutil.which("spotread"):
                backend = "system"
            else:
                available, meters = list_meters()
                if not meters:
                    if available:
                        raise RuntimeError("No colorimeter found. Connect it and refresh.")
                    raise RuntimeError("Install DisplayCAL or a system copy of ArgyllCMS.")
                backend = meters[0]["backend"]
        options = ["-e", "-yn"]
        if port is not None:
            options.extend(["-c", str(int(port))])
        if correction:
            correction = Path(correction).absolute()
            if not correction.is_file() or correction.suffix.lower() not in (".ccss", ".ccmx"):
                raise ValueError("Select a readable CCSS or CCMX meter correction.")
        self.cmd = meter_command(backend, correction, *options)

    def __enter__(self):
        self.p = pexpect.spawn(
            self.cmd[0], self.cmd[1:], echo=False, encoding="utf-8", codec_errors="replace",
            timeout=15, env=dict(os.environ, LC_ALL="C"),
        )
        self.p.delaybeforesend = 0.08
        try:
            self.expect("any other key to take a reading")
            return self
        except BaseException:
            self.__exit__()
            raise

    def expect(self, pattern):
        try:
            self.p.expect(pattern)
        except (pexpect.EOF, pexpect.TIMEOUT) as e:
            if "Claiming USB port" in self.p.before:
                raise RuntimeError("The colorimeter is busy. Close other meter sessions and retry.") from e
            raise RuntimeError(
                "spotread stopped responding. Check the meter and diffuser. "
                + self.p.before[-400:].strip()
            ) from e

    def read(self):
        # A single newline also reaches spotread through a line-buffered host PTY.
        self.p.send("\n")
        self.expect(r"Result is XYZ:\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)")
        xyz = np.array([float(s) for s in self.p.match.groups()])
        self.expect("any other key to take a reading")
        if not np.all(np.isfinite(xyz)) or xyz[1] < 0:
            raise ValueError(f"Bad XYZ reading {xyz}")
        return xyz

    def __exit__(self, *args):
        if self.p.isalive():
            with contextlib.suppress(Exception):
                self.p.send("q\n")
                self.p.expect(pexpect.EOF, timeout=2)
        self.p.close(force=True)


def measure(screen, meter, rgb, settle=0.35):
    screen.put(rgb)
    time.sleep(settle)
    return meter.read()
