"""Unit tests and optional full replay of a saved run. No monitor access."""

import io
import json
import os
import sys
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import display
import workflow
from capture import readings
from charts import characterize, shadow_chart, verify_chart
from engine.radiometry import BT2020, D65, pq, unpq
from feedback import refine
from icc import ADAPT, DRIVE, PCS_TO_WORK, SHAPER, grid, profile_bytes, write_profile
from model import Panel, Rendering, evaluate_cube
from verification import assess


class CalibrationTests(unittest.TestCase):
    def test_guide_cancel_restores_display(self):
        before = dict(connectorName="DP-2", edidHash="test", highDynamicRange=False, wideColorGamut=False)
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(display, "snapshot", return_value=before),
            patch.object(display, "check_night_light"),
            patch.object(display, "restore") as restore,
            patch.object(workflow, "selected", return_value=None),
            patch.object(workflow, "event"),
            patch.object(workflow.signal, "signal"),
            patch.object(sys, "stdin", io.StringIO()),
            patch.object(sys, "argv", [
                "workflow", "guide", "--output", "DP-2",
                "--meter-port", "1", "--meter-backend", "displaycal",
            ]),
        ):
            data = Path(tmp)
            with patch.object(display, "DATA", data), patch.object(display, "RUNS", data / "runs"):
                with self.assertRaises(workflow.Cancelled):
                    workflow.main()
            restore.assert_called_once_with(before)
            self.assertFalse((data / "recovery.json").exists())

    @unittest.skipUnless(os.environ.get("HDR_REPLAY"), "Set HDR_REPLAY to a completed run")
    def test_guide_rebuilds_and_keeps_profile(self):
        source = Path(os.environ["HDR_REPLAY"])
        result = workflow.read(source / "result.json")
        before = workflow.read(source / "sdr.json")
        before["connectorName"] = "DP-2"
        before["highDynamicRange"] = False
        before["wideColorGamut"] = False
        before.pop("ddc", None)
        steps = ("sdr", "hdr", "adjust", "targets", "review")
        replies = "\n".join(json.dumps({"step": step}) for step in steps)
        events = []

        def mock_capture(_output, dest, patches, *_args, **_kwargs):
            if dest.name == "paper.jsonl":
                return np.repeat((result["paper"] * D65)[None, :], len(patches), axis=0)
            file = source / dest.name
            dest.write_bytes(file.read_bytes())
            x, y = readings(file)
            np.testing.assert_allclose(x, patches)
            return y

        def mock_adjust(_args, _ref, _check):
            workflow.await_step("adjust")
            return result["white_raw"]

        def record(phase, **fields):
            if phase == "Step":
                events.append(fields["step"])

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(display, "snapshot", return_value=before),
            patch.object(display, "setup", return_value=before),
            patch.object(display, "check_night_light"),
            patch.object(display, "restore"),
            patch.object(display, "physical_hdr"),
            patch.object(display, "reference", return_value=result["scene_reference"]),
            patch.object(display, "watch", return_value=lambda: None),
            patch.object(display, "select", return_value=lambda: None),
            patch.object(workflow, "capture", side_effect=mock_capture),
            patch.object(workflow, "adjust_white", side_effect=mock_adjust),
            patch.object(workflow, "event", side_effect=record),
            patch.object(workflow.signal, "signal"),
            patch.object(sys, "stdin", io.StringIO(replies)),
            patch.object(sys, "argv", [
                "workflow", "guide", "--output", "DP-2",
                "--meter-port", "1", "--meter-backend", "displaycal",
            ]),
        ):
            data = Path(tmp)
            with patch.object(display, "DATA", data), patch.object(display, "RUNS", data / "runs"):
                workflow.main()
                run = workflow.selected("DP-2")
                saved, profile = workflow.verified_profile(run)
            self.assertEqual(events, list(steps))
            self.assertAlmostEqual(saved["paper"], result["paper"])
            self.assertEqual(saved["peak"], result["peak"])
            self.assertEqual(saved["meter_port"], 1)
            self.assertEqual(saved["meter_backend"], "displaycal")
            self.assertTrue(profile.is_file())
            self.assertFalse((data / "recovery.json").exists())

    def test_pq_round_trip(self):
        levels = np.r_[0.0, np.geomspace(0.001, 10000.0, 500)]
        np.testing.assert_allclose(unpq(pq(levels)), levels, rtol=1.0e-9)

    def test_icc_layout(self):
        cube = grid(17)
        with tempfile.TemporaryDirectory() as temp:
            f = write_profile(Path(temp) / "test.icc", "Test", 345, cube)
            data = f.read_bytes()
        n = struct.unpack_from(">I", data, 128)[0]
        entries = [struct.unpack_from(">4sII", data, 132 + 12 * i) for i in range(n)]
        tags = {tag: data[pos : pos + size] for tag, pos, size in entries}
        self.assertEqual(tags[b"B2A1"], tags[b"B2A0"])
        self.assertNotIn(b"vcgt", tags)
        lut = tags[b"B2A1"]
        self.assertEqual(lut[:4], b"mft2")
        self.assertEqual(lut[10], 17)
        self.assertEqual(struct.unpack_from(">HH", lut, 48), (4096, 4096))
        matrix = np.frombuffer(lut[12:48], ">i4").reshape(3, 3) / 65536
        self.assertLess(abs(matrix - PCS_TO_WORK).max(), 8.0e-6)
        np.testing.assert_allclose(matrix @ ADAPT @ BT2020 * (32768 / 65535), np.eye(3), atol=7.0e-6)
        encoded = np.frombuffer(lut[52:], ">u2") / 65535.0
        shaper = encoded[:4096]
        np.testing.assert_allclose(shaper, SHAPER, atol=0.5 / 65535.0)
        self.assertTrue(np.all(shaper[1:] >= shaper[:-1]))
        np.testing.assert_allclose(
            encoded[4096 * 3 : -4096 * 3].reshape(cube.shape), cube, atol=0.5 / 65535.0
        )
        with self.assertRaises(ValueError):
            profile_bytes("bad", 305, cube * np.nan)

    def test_synthetic_d65(self):
        samples = np.vstack([characterize(), shadow_chart()])
        xyz = (np.minimum(345.0, samples) + 0.1) @ BT2020.T
        p = Panel(samples, xyz)
        np.testing.assert_allclose(p.A, np.eye(3), atol=0.002)
        r = Rendering(p, 109.07, 1600.0)
        self.assertGreaterEqual(r.max_input, 1600)
        n = np.repeat(np.array([[0.0, 203.0, 800.0, 1600.0]]).T, 3, axis=1)
        target = r.aim_xyz(n)
        np.testing.assert_allclose(target[1], 109.07 * D65, atol=0.02)
        self.assertAlmostEqual(target[-1, 1], r.peak, places=2)
        self.assertTrue(np.all(np.diff(target[:, 1]) > 0))
        out = evaluate_cube(r.cube(side=17), n, r.max_input)
        self.assertTrue(np.isfinite(out).all())
        self.assertTrue(np.min(out) >= 0)
        self.assertTrue(np.max(out) <= DRIVE)

    def test_reject_mixed_brightness(self):
        x = characterize()
        y = x @ BT2020.T + 0.1
        y[-1] *= 0.7
        with self.assertRaisesRegex(ValueError, "moved"):
            Panel(x, y)

    def test_wrong_display(self):
        with patch.object(display, "setup", return_value={"edidHash": "new"}):
            with self.assertRaisesRegex(RuntimeError, "different monitor"):
                display.assert_display(dict(connectorName="DP-2", edidHash="old"))

    def test_monitor_name_from_edid(self):
        edid = bytearray(128)
        edid[72:90] = b"\x00\x00\x00\xfc\x00Example HDR\n "
        self.assertEqual(display.monitor_name(edid), "Example HDR")
        self.assertEqual(display.monitor_name(bytes(128)), "")

    def test_hdr_control_order(self):
        calls = []
        with (
            patch.object(display, "assert_display", return_value="DP-2"),
            patch.object(display, "settings", side_effect=lambda *args: calls.append(args)),
            patch.object(display, "ddc_bus", return_value="11"),
            patch.object(display, "control", side_effect=lambda *args: calls.append(args)),
            patch.object(display, "check_controls"),
            patch.object(display, "hdr", side_effect=lambda *args: calls.append("HDR")),
            patch.object(display.time, "sleep"),
        ):
            display.physical_hdr({}, "profile", True)
        self.assertEqual(
            calls, [("DP-2", "hdr.disable", "wcg.disable"), ("11", "12", 100), ("11", "10", 100), "HDR"]
        )

    @unittest.skipUnless(os.getenv("HDR_REPLAY"), "Set HDR_REPLAY to a saved calibration directory")
    def test_replay(self):
        folder = Path(os.environ["HDR_REPLAY"])
        result, profile = workflow.verified_profile(folder)
        r = workflow.rendering(folder, result)
        cube = refine(r, r.cube(), *readings(folder / "feedback.jsonl"))
        data = profile_bytes("replay", r.peak, cube, r.model.native)

        def b2a1(blob):
            count = struct.unpack_from(">I", blob, 128)[0]
            for idx in range(count):
                tag, offset, size = struct.unpack_from(">4sII", blob, 132 + 12 * idx)
                if tag == b"B2A1":
                    return blob[offset : offset + size]
            raise AssertionError("No B2A1 table")

        self.assertEqual(b2a1(data), b2a1(profile.read_bytes()))
        chart, measured = readings(folder / "verification.jsonl")
        np.testing.assert_allclose(chart, verify_chart(result["paper"], result["source"]))
        checked = assess(chart, measured, r)
        self.assertAlmostEqual(checked["median"], result["median"], places=5)
        workflow.check_quality(checked, readings(folder / "desktop.jsonl")[1], r)
