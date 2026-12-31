"""A guided HDR calibration for an external display on KDE Plasma Wayland."""

import json
import re
import sys
from pathlib import Path

from PySide6.QtCore import QProcess, QRectF, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPalette
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QMainWindow, QProgressBar, QPushButton, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from display import DATA

ROOT = Path(__file__).resolve().parent
APP_ID = "io.github.dikelps.KdeHdrDisplayCorrection"
DISPLAYCAL_URL = "https://flathub.org/apps/net.displaycal.DisplayCAL"
STYLE = """
QWidget { background: white; color: #202631; font-size: 14px; }
QLabel#title { font-size: 25px; font-weight: 650; }
QLabel#muted, QLabel#step { color: #576375; }
QLabel#error { color: #a32432; }
QLabel#reading { font-size: 25px; font-weight: 650; }
QPushButton, QComboBox, QSpinBox, QDoubleSpinBox {
    min-height: 28px; padding: 4px 10px; border: 1px solid #aeb9c6; border-radius: 4px;
}
QPushButton:hover { background: #f0f4f8; }
QPushButton:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {
    color: #647180; background: #f1f3f5; border-color: #ccd3db;
}
QPushButton#primary { background: #235b91; color: white; border-color: #235b91; font-weight: 600; }
QPushButton#primary:hover { background: #1e4d7a; }
QPushButton#primary:disabled { background: #e2e7ec; color: #5c6876; border-color: #ccd3db; }
QPushButton:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus { border: 2px solid #235b91; }
QProgressBar { border: 0; background: #edf0f4; min-height: 8px; border-radius: 4px; }
QProgressBar::chunk { background: #235b91; border-radius: 4px; }
"""
STEPS = {
    "equipment": ("1 / 5", "Choose a display and meter"),
    "sdr": ("2 / 5", "Set your SDR white"),
    "hdr": ("3 / 5", "Switch to HDR"),
    "adjust": ("3 / 5", "Adjust your monitor"),
    "targets": ("4 / 5", "Set paper white and peak"),
    "running": ("5 / 5", "Measure and build the profile"),
    "review": ("5 / 5", "Review your calibration"),
    "done": ("", "HDR calibration applied"),
}


def label(text="", style=None):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    if style:
        widget.setObjectName(style)
    return widget


def button(text, action):
    widget = QPushButton(text)
    widget.clicked.connect(action)
    return widget


class BalanceBar(QWidget):
    def __init__(self, color):
        super().__init__()
        self.color = QColor(color)
        self.value = None
        self.setMinimumHeight(19)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(1, 3, self.width() - 2, self.height() - 6)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#ebeff3"))
        painter.drawRoundedRect(track, 3, 3)
        middle = track.center().x()
        if self.value is not None:
            deviation = max(-1.0, min(1.0, (self.value - 1.0) / 0.24))
            position = middle + deviation * track.width() / 2.0
            painter.setBrush(self.color)
            painter.drawRoundedRect(
                QRectF(min(middle, position), track.y(), abs(position - middle), track.height()), 2, 2,
            )
        painter.setBrush(QColor("#202631"))
        painter.drawRect(QRectF(middle - 1, 1, 2, self.height() - 2))


class Window(QMainWindow):
    def __init__(self, scan=True):
        super().__init__()
        self.setWindowTitle("KDE HDR Display Correction")
        self.setMinimumSize(595, 545)
        self.resize(730, 610)
        self.proc = None
        self.action = None
        self.page = ""
        self.failure = None
        self.cancelled = False
        self.close_after_stop = False
        self.had_equipment = False
        self.stdout = bytearray()
        self.stderr = bytearray()
        self.suggested_correction = None
        self.measured_white = 105.0

        base = QWidget()
        self.setCentralWidget(base)
        layout = QVBoxLayout(base)
        layout.setContentsMargins(30, 24, 30, 18)
        layout.setSpacing(12)
        self.step = label(style="step")
        self.heading = label(style="title")
        layout.addWidget(self.step)
        layout.addWidget(self.heading)

        self.pages = QStackedWidget()
        self.screens = {
            name: self.make_page(getattr(self, f"{name}_page"))
            for name in ("equipment", "sdr", "hdr", "adjust", "targets", "running", "review", "done")
        }
        layout.addWidget(self.pages, 1)

        self.status = label(style="muted")
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.stop = button("Cancel", self.stop_pressed)
        self.primary = button("", self.primary_pressed)
        self.primary.setObjectName("primary")
        actions.addWidget(self.stop)
        actions.addStretch()
        actions.addWidget(self.primary)
        layout.addLayout(actions)
        self.show_page("equipment")
        if scan:
            QTimer.singleShot(0, self.refresh)

    def make_page(self, populate):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(1, 4, 1, 4)
        layout.setSpacing(13)
        populate(layout)
        return self.pages.addWidget(page)

    def equipment_page(self, layout):
        layout.addWidget(label(
            "Calibrate an external HDR monitor on KDE Plasma Wayland. "
            "Put your colorimeter against the center of the screen with the diffuser swung away. "
            "The guide starts by measuring your usual SDR white.",
            "muted",
        ))
        form = QFormLayout()
        form.setVerticalSpacing(12)
        self.display = QComboBox()
        self.meter = QComboBox()
        self.correction = QComboBox()
        self.display.currentIndexChanged.connect(self.display_changed)
        self.meter.currentIndexChanged.connect(self.update_actions)
        self.correction.currentIndexChanged.connect(self.update_actions)
        form.addRow("Display", self.display)
        form.addRow("Colorimeter", self.meter)
        correction = QHBoxLayout()
        correction.addWidget(self.correction, 1)
        correction.addWidget(button("Browse…", self.browse))
        form.addRow("Meter correction", correction)
        layout.addLayout(form)
        tools = QHBoxLayout()
        self.rescan = button("Refresh devices", self.refresh)
        self.get_tools = button("Get DisplayCAL", self.open_displaycal)
        self.get_tools.hide()
        tools.addWidget(self.rescan)
        tools.addWidget(self.get_tools)
        tools.addStretch()
        layout.addLayout(tools)
        self.tools_hint = label(style="muted")
        layout.addWidget(self.tools_hint)
        layout.addStretch()
        self.recover = button("Recover previous settings", lambda: self.run_saved("recover"))
        self.recover.hide()
        layout.addWidget(self.recover, alignment=Qt.AlignmentFlag.AlignLeft)
        self.saved = QWidget()
        saved = QHBoxLayout(self.saved)
        saved.setContentsMargins(0, 0, 0, 0)
        for action, name in (("apply", "Use saved HDR"), ("sdr", "Return to SDR"), ("restore", "Restore original")):
            saved.addWidget(button(name, lambda _checked=False, run_action=action: self.run_saved(run_action)))
        saved.addStretch()
        self.saved.hide()
        layout.addWidget(self.saved)

    def sdr_page(self, layout):
        layout.addWidget(label(
            "Set the screen to your usual comfortable SDR brightness. "
            "Leave the meter at the center of the display, then measure white."
        ))
        layout.addStretch()

    def hdr_page(self, layout):
        self.sdr_summary = label(style="reading")
        layout.addWidget(self.sdr_summary)
        layout.addWidget(label(
            "The app will enable HDR on the selected display and check that KWin "
            "can load a measurement profile. The display may blank briefly."
        ))
        self.hdr_hint = label(
            "On the Dell S3221QS, set your desired HDR brightness and contrast in the monitor menu "
            "while it is still in SDR.",
            "muted",
        )
        self.hdr_hint.hide()
        layout.addWidget(self.hdr_hint)
        layout.addStretch()

    def adjust_page(self, layout):
        layout.addWidget(label(
            "Use the monitor’s own menu to set its preferred bright HDR mode. "
            "Keep KDE’s brightness slider fixed during HDR measurement. "
            "If RGB controls are available, adjust the white balance toward the center marks."
        ))
        layout.addWidget(label(
            "Keep the colorimeter on the white patch. Move this window if it overlaps the patch.",
            "muted",
        ))
        layout.addStretch()
        self.peak_now = label("Reading white…", "reading")
        layout.addWidget(self.peak_now)
        form = QFormLayout()
        self.bars = []
        for channel, color in (("Red", "#b1454f"), ("Green", "#37794e"), ("Blue", "#3c6fab")):
            row = QHBoxLayout()
            bar = BalanceBar(color)
            reading = label("—", "muted")
            reading.setMinimumWidth(64)
            row.addWidget(bar, 1)
            row.addWidget(reading)
            form.addRow(channel, row)
            self.bars.append((bar, reading))
        layout.addLayout(form)
        self.balance_status = label("Center marks show D65.", "muted")
        layout.addWidget(self.balance_status)

    def targets_page(self, layout):
        layout.addWidget(label(
            "Paper white controls ordinary screen brightness. The HDR peak sets the limit for highlights."
        ))
        form = QFormLayout()
        form.setVerticalSpacing(12)
        self.paper_auto = QCheckBox("Use measured SDR white")
        self.paper_auto.setChecked(True)
        self.paper = QDoubleSpinBox()
        self.paper.setRange(30, 270)
        self.paper.setDecimals(1)
        self.paper.setSuffix(" nits")
        self.paper.setEnabled(False)
        self.paper_auto.toggled.connect(self.paper.setDisabled)
        self.paper_auto.toggled.connect(self.update_actions)
        self.paper.valueChanged.connect(self.update_actions)
        form.addRow("Paper white", self.paper_auto)
        form.addRow("", self.paper)
        self.peak_auto = QCheckBox("Use measured HDR peak")
        self.peak_auto.setChecked(True)
        self.peak = QSpinBox()
        self.peak.setRange(70, 2000)
        self.peak.setValue(345)
        self.peak.setSuffix(" nits")
        self.peak.setEnabled(False)
        self.peak_auto.toggled.connect(self.peak.setDisabled)
        self.peak_auto.toggled.connect(self.update_actions)
        self.peak.valueChanged.connect(self.update_actions)
        form.addRow("HDR peak", self.peak_auto)
        form.addRow("", self.peak)
        layout.addLayout(form)
        self.target_note = label(style="muted")
        layout.addWidget(self.target_note)
        layout.addStretch()

    def running_page(self, layout):
        layout.addWidget(label(
            "Keep the meter in place until the final checks finish. "
            "Avoid changing the monitor settings during measurement.",
            "muted",
        ))
        self.progress_text = label()
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 0)
        layout.addWidget(self.progress_text)
        layout.addWidget(self.progress)
        layout.addStretch()

    def review_page(self, layout):
        self.result = label(style="reading")
        layout.addWidget(self.result)
        layout.addWidget(label(
            "KWin is previewing the measured profile. Keep it to make it your saved HDR calibration, "
            "or restore the previous settings."
        ))
        layout.addStretch()

    def done_page(self, layout):
        layout.addWidget(label(
            "KWin will keep using the profile when this window closes. "
            "Leave KDE’s brightness slider at the level set by the app to keep the calibrated paper white. "
            "Use saved HDR or Return to SDR from the setup screen whenever you need to switch."
        ))
        layout.addStretch()

    def show_page(self, page):
        self.page = page
        step, heading = STEPS[page]
        self.step.setText(step)
        self.step.setVisible(bool(step))
        self.heading.setText(heading)
        self.pages.setCurrentIndex(self.screens[page])
        self.set_status("")
        self.update_actions()

    def set_status(self, message, error=False):
        self.status.setObjectName("error" if error else "muted")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.status.setText(message)

    def display_changed(self, *_):
        chosen = self.display.currentData() or {}
        old = self.suggested_correction
        self.suggested_correction = chosen.get("correction")
        current = self.correction.currentData()
        if not current or current == old:
            index = self.correction.findData(self.suggested_correction)
            self.correction.setCurrentIndex(max(0, index))
        self.update_actions()

    def update_actions(self, *_):
        busy = self.proc is not None
        self.stop.setVisible(busy and self.action == "guide")
        self.stop.setText("Restore previous settings" if self.page == "review" else "Cancel")
        self.stop.setEnabled(not self.cancelled)
        self.primary.show()
        self.primary.setEnabled(not self.cancelled)
        if self.failure is not None:
            self.primary.setText("Back to setup" if self.page != "equipment" else "Refresh devices")
            self.primary.setEnabled(not busy)
            return
        if self.page == "equipment":
            for widget in (self.display, self.meter, self.correction, self.rescan):
                widget.setEnabled(not busy)
            recover = (DATA / "recovery.json").exists()
            self.recover.setVisible(recover)
            self.recover.setEnabled(not busy)
            self.saved.setVisible(bool((self.display.currentData() or {}).get("saved")) and not recover)
            self.saved.setEnabled(not busy)
            self.primary.setText("Check display")
            self.primary.setEnabled(
                not busy and not recover and bool(self.display.currentData()) and bool(self.meter.currentData())
            )
        elif self.page == "sdr":
            self.primary.setText("Measure SDR white")
        elif self.page == "hdr":
            self.primary.setText("Enable HDR")
        elif self.page == "adjust":
            self.primary.setText("Continue")
            self.primary.setEnabled(not self.cancelled and any(bar.value is not None for bar, _ in self.bars))
        elif self.page == "targets":
            self.primary.setText("Build profile")
            white = self.measured_white if self.paper_auto.isChecked() else self.paper.value()
            valid = self.peak_auto.isChecked() or self.peak.value() > white
            self.primary.setEnabled(not self.cancelled and valid)
            if not valid:
                self.set_status("Choose a peak brighter than paper white.", error=True)
            elif self.status.text() == "Choose a peak brighter than paper white.":
                self.set_status("")
        elif self.page == "running":
            self.primary.hide()
        elif self.page == "review":
            self.primary.setText("Keep profile")
        else:
            self.primary.setText("Back to setup")

    def primary_pressed(self):
        if self.failure is not None or self.page == "done":
            self.refresh()
        elif self.page == "equipment":
            display, meter = self.display.currentData(), self.meter.currentData()
            if display and meter:
                self.start(
                    "guide", "--output", display["connector"], "--meter-backend", meter["backend"],
                    "--meter-port", str(meter["port"]), "--correction", self.correction.currentData() or "none",
                )
        elif self.page in ("sdr", "hdr", "adjust", "targets", "review"):
            values = {}
            if self.page == "targets":
                values = dict(
                    white=None if self.paper_auto.isChecked() else self.paper.value(),
                    peak=None if self.peak_auto.isChecked() else self.peak.value(),
                )
            step = self.page
            self.show_page("running")
            self.progress.setRange(0, 0)
            self.progress_text.setText({
                "sdr": "Measuring SDR white", "hdr": "Checking HDR mode", "adjust": "Preparing targets",
                "targets": "Preparing measurement", "review": "Saving profile",
            }[step])
            self.proc.write((json.dumps(dict(step=step, **values)) + "\n").encode())

    def open_displaycal(self):
        QDesktopServices.openUrl(QUrl(DISPLAYCAL_URL))

    def browse(self):
        if self.proc is not None:
            return
        filename, _ = QFileDialog.getOpenFileName(
            self, "Choose meter correction", "", "Colorimeter corrections (*.ccss *.ccmx)"
        )
        if filename:
            i = self.correction.findData(filename)
            if i < 0:
                self.correction.addItem(Path(filename).stem, filename)
                i = self.correction.count() - 1
            self.correction.setCurrentIndex(i)

    def refresh(self):
        if self.proc is None:
            self.failure = None
            self.show_page("equipment")
            self.start("devices")

    def run_saved(self, action):
        display = self.display.currentData()
        if action == "recover":
            self.start(action)
        elif display:
            self.start(action, "--output", display["connector"])

    def start(self, action, *args):
        if self.proc is not None:
            return
        self.action = action
        self.failure = None
        self.cancelled = False
        self.stdout.clear()
        self.stderr.clear()
        self.proc = QProcess(self)
        self.proc.setWorkingDirectory(str(ROOT))
        self.proc.readyReadStandardOutput.connect(self.read_events)
        self.proc.readyReadStandardError.connect(self.read_errors)
        self.proc.finished.connect(self.finished)
        self.proc.errorOccurred.connect(self.process_error)
        self.set_status("Checking the display and meter…" if action == "devices" else "Checking display settings…")
        self.update_actions()
        self.proc.start(sys.executable, ["-u", str(ROOT / "workflow.py"), action, *args])

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.failure = self.proc.errorString()
            self.finished(1, QProcess.ExitStatus.CrashExit)

    def read_errors(self):
        if self.proc is not None:
            self.stderr.extend(bytes(self.proc.readAllStandardError()))
            if len(self.stderr) > 16000:
                del self.stderr[:-16000]

    def read_events(self):
        if self.proc is None:
            return
        self.stdout.extend(bytes(self.proc.readAllStandardOutput()))
        while b"\n" in self.stdout:
            line, _, rest = self.stdout.partition(b"\n")
            self.stdout[:] = rest
            try:
                message = json.loads(line)
            except ValueError:
                continue
            self.handle(message)

    def handle(self, message):
        phase = message["phase"]
        if phase == "Equipment":
            self.populate(message)
        elif phase == "Step":
            self.guide_step(message)
        elif phase == "Balance" and self.page == "adjust":
            self.show_balance(message)
        elif phase == "Error":
            self.failure = message.get("message") or "The calibration worker stopped."
        elif phase not in ("Starting", "Done", "Cancelled"):
            if self.page == "running":
                index, count = message.get("index"), message.get("count")
                self.progress_text.setText(f"{phase}  ·  {index} of {count}" if count else phase)
                self.progress.setRange(0, count or 0)
                if count:
                    self.progress.setValue(index)
            else:
                self.set_status(phase)

    def populate(self, message):
        old_connector = (self.display.currentData() or {}).get("connector")
        old_port = self.meter.currentData()
        old_correction = self.correction.currentData()
        for combo in (self.display, self.meter, self.correction):
            combo.blockSignals(True)
            combo.clear()
        for display in message["displays"]:
            self.display.addItem(f'{display["name"]}  ·  {display["connector"]}', display)
            if display["connector"] == old_connector:
                self.display.setCurrentIndex(self.display.count() - 1)
        for meter in message["meters"]:
            name = re.search(r"\(([^()]*)\)\s*$", meter["name"])
            self.meter.addItem(name[1] if name else meter["name"], meter)
            if meter == old_port:
                self.meter.setCurrentIndex(self.meter.count() - 1)
        self.correction.addItem("Use the meter’s default", None)
        for path in message["corrections"]:
            self.correction.addItem(Path(path).stem.replace("_", " "), path)
        if old_correction:
            i = self.correction.findData(old_correction)
            if i < 0 and Path(old_correction).is_file():
                self.correction.addItem(Path(old_correction).stem, old_correction)
                i = self.correction.count() - 1
            if i >= 0:
                self.correction.setCurrentIndex(i)
        for combo in (self.display, self.meter, self.correction):
            combo.blockSignals(False)
        self.display_changed()
        self.had_equipment = True
        self.get_tools.setVisible(not message["tools"])
        if not message["tools"]:
            self.tools_hint.setText(
                "Install the DisplayCAL Flatpak or a system copy of ArgyllCMS, then refresh devices."
            )
        elif not message["meters"]:
            self.tools_hint.setText("Connect a supported colorimeter and refresh devices.")
        elif not message["displays"]:
            self.tools_hint.setText("Connect an external display in a KDE Plasma Wayland session.")
        else:
            self.tools_hint.setText("Choose the spectral correction matching your monitor’s backlight, if available.")

    def guide_step(self, message):
        step = message["step"]
        if step == "hdr":
            self.sdr_summary.setText(f'SDR white measured at {message["white"]:.1f} nits')
            self.hdr_hint.setVisible(bool(message.get("dell_preset")))
        elif step == "adjust":
            self.peak_now.setText("Reading white…")
            self.balance_status.setText("Center marks show D65.")
            for bar, reading in self.bars:
                bar.value = None
                bar.update()
                reading.setText("—")
        elif step == "targets":
            self.measured_white = message["white"]
            self.paper.setValue(self.measured_white)
            self.paper_auto.setText(f"Use measured SDR white ({self.measured_white:.1f} nits)")
            observed = message["observed_peak"]
            self.peak.setValue(round(observed))
            self.target_note.setText(f"White patch measured {observed:.1f} nits before correction.")
        elif step == "review":
            self.result.setText(f'Paper white  {message["white"]:.1f} nits\nHDR peak  {message["peak"]:.1f} nits')
        self.show_page(step)

    def show_balance(self, message):
        self.peak_now.setText(f'{message["nits"]:.1f} nits')
        rgb = message["rgb"] or [None, None, None]
        for (bar, reading), value in zip(self.bars, rgb, strict=True):
            bar.value = value
            bar.update()
            reading.setText("—" if value is None else f"{value * 100:.0f}%")
        xy = message["xy"]
        if xy is None:
            note = "Check that the meter is against the white patch and its diffuser is open."
        elif ((xy[0] - .3127) ** 2 + (xy[1] - .3290) ** 2) ** .5 < .005:
            note = "White is close to D65."
        else:
            note = "Bring the bars closer to the center marks if the monitor allows adjustment."
        self.balance_status.setText(note)
        self.update_actions()

    def stop_pressed(self):
        if self.proc and not self.cancelled:
            self.cancelled = True
            self.proc.terminate()
            self.set_status("Restoring the previous KDE settings…")
            self.update_actions()

    def finished(self, code, _status):
        self.read_events()
        self.read_errors()
        action = self.action
        stopping = self.cancelled or code == 2
        error = self.failure
        self.proc.deleteLater()
        self.proc = None
        self.cancelled = False
        if error or (code != 0 and not stopping):
            detail = error or self.stderr.decode(errors="replace").strip().splitlines()[-1:] or ["Calibration stopped."]
            self.failure = detail if isinstance(detail, str) else detail[0]
            self.set_status(self.failure, error=True)
            self.update_actions()
            self.close_after_stop = False
            return
        if stopping:
            self.show_page("equipment")
            self.set_status("Calibration stopped. Previous KDE settings restored.")
        elif action == "guide":
            self.show_page("done")
        elif action != "devices":
            self.show_page("equipment")
            self.refresh()
        else:
            self.set_status("")
        self.update_actions()
        if self.close_after_stop:
            self.close()

    def closeEvent(self, event):
        if self.proc is not None:
            if self.action == "guide":
                self.close_after_stop = True
                self.stop_pressed()
                event.ignore()
            else:
                event.ignore()
                self.set_status("Wait for the current operation to finish.")
        else:
            event.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("KDE HDR Display Correction")
    app.setDesktopFileName(APP_ID)
    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor("white"))
    palette.setColor(QPalette.ColorRole.Base, QColor("white"))
    palette.setColor(QPalette.ColorRole.Text, QColor("#202631"))
    palette.setColor(QPalette.ColorRole.WindowText, QColor("#202631"))
    palette.setColor(QPalette.ColorRole.Highlight, QColor("#235b91"))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("white"))
    app.setPalette(palette)
    app.setStyleSheet(STYLE)
    win = Window()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
