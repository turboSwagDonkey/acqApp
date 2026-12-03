"""The DMD projector's adapter: an output that also answers to the trigger bus."""
from __future__ import annotations

import json
import math
import time
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QSignalBlocker, QTimer
from PyQt6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from acqApp import config, style
from acqApp.acq.devices import ProjectorController
from acqApp.devices.dmd import alp
from acqApp.devices.dmd.control import (MODE_PATTERN, MODE_ROI, DmdController,
                                        DmdSettings, MockDmdController)
from acqApp.devices.dmd.panel import SettingsPanel as DmdPanel
from acqApp.adapters.base import ModuleAdapter
from acqApp.widgets import HoldToCheck

# The standalone dmdGUI_project app's alignment keys -> DmdSettings attribute.
_SHARED_ALIGNMENT = (("defaultScale", "scale_pct"), ("defaultRot", "rotation_deg"))
_LIGHT_OFF, _LIGHT_ON = "DMD OFF", "● DMD ON"       # the card's light switch


def _shared_alignment() -> dict[str, float]:
    """DmdSettings attribute -> the standalone app's value. Another program's
    file: a value that isn't a finite number is skipped, not raised."""
    shared = alp.sibling_config()
    out: dict[str, float] = {}
    for shared_key, attr in _SHARED_ALIGNMENT:
        try:
            val = float(shared[shared_key])
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(val):
            out[attr] = val
    return out


class DmdModule(ModuleAdapter):
    key = "dmd"                 # also its stream, settings section, metadata prefix
    tab_label = "DMD"
    own_dock = True
    camera_key = "voltage_cam"  # the camera it is calibrated on and draws ROIs over
    shares_standalone = True    # re-adopts the dmdGUI_project app's alignment

    controller: ProjectorController | None

    # Live update coalesces a drag's burst of changes into one re-upload.
    _LIVE_DEBOUNCE_MS = 150

    def __init__(self, win) -> None:
        super().__init__(win)
        self._real = False              # the ALP really opened (not a fallback)
        self._live_timer = QTimer()
        self._live_timer.setSingleShot(True)
        self._live_timer.setInterval(self._LIVE_DEBOUNCE_MS)
        self._live_timer.timeout.connect(lambda: self._guard("display", self.display))
        # One timer, restarted per trigger: an earlier trigger's stop must not
        # cut a later stimulus short.
        self._stop_timer = QTimer()
        self._stop_timer.setSingleShot(True)
        self._stop_timer.timeout.connect(lambda: self._guard("stop", self.stop_display))
        self._light_btn: QPushButton | None = None     # on the card
        self._bar_btn: QPushButton | None = None       # beside Record
        self._underlay_t = 0.0

    def _guard(self, what: str, fn, *args, dark: bool = True) -> None:
        """Run a slot's work. A raise would abort the app (no excepthook) with
        the DMD perhaps lit, so it is reported, and with `dark` the light is
        forced off: after a failed display or stop its state is unknown."""
        try:
            fn(*args)
        except Exception as e:                      # noqa: BLE001
            msg = f"{what} failed ({type(e).__name__}: {e})"
            print(f"[DMD] {msg}")
            self.win.status(f"DMD {msg}" + (" — light forced off" if dark else ""))
            if dark:
                self._go_dark()

    def _go_dark(self) -> None:
        c = self.controller
        if c is not None:
            try:
                c.stop()
            except Exception as e:                  # noqa: BLE001
                print(f"[DMD] could not stop after a failure: {e}")
        self._stop_timer.stop()
        self._live_timer.stop()
        self._show_light(bool(c is not None and c.projecting))

    # ── the light switch: on the card and beside Record, kept in step ──
    def _make_switch(self, size_qss: str, hold: bool = False) -> QPushButton:
        if hold:
            b = HoldToCheck(accent=style.HEX["dmd"])
            b.released_early.connect(
                lambda: self.win.status("DMD: hold the button to turn it on"))
        else:
            b = QPushButton()
            b.setCheckable(True)
        b.setStyleSheet(style.toggle_btn("dmd") + size_qss)
        b.setToolTip(
            "THIS PROJECTS LIGHT.\nTurns the DMD on or off using the "
            "display selected on the DMD tab (Image, ROIs or All on). "
            "With nothing selected it projects all-on."
            + ("\nHold to turn on (it fills as you hold); one click turns "
               "it off." if hold else ""))
        b.toggled.connect(lambda on: self._guard("switch", self._on_light_button, on))
        return b

    def status_widget(self) -> QPushButton:
        if self._bar_btn is None:
            # Record's size and weight, so the two read as one pair; a hold
            # to turn on, since it sits one slip from Record.
            self._bar_btn = self._make_switch(
                "QPushButton{font-weight:bold;font-size:11pt;padding:6px 22px;"
                "border-width:2px;border-radius:5px}"
                "QPushButton:checked{border-width:2px}", hold=True)
            self._show_light(self.controller is not None
                             and self.controller.projecting)
        return self._bar_btn

    def mini_view(self) -> QWidget:
        """Built fresh per card, so the switch is too; the newest is the one
        `_show_light` keeps in step."""
        b = self._make_switch("QPushButton{font-weight:bold;padding:1px 8px}")
        self._light_btn = b
        self._show_light(self.controller is not None
                         and self.controller.projecting)

        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addStretch(1)
        lay.addWidget(b)
        return box

    def view_widget(self) -> QWidget:
        return self.panel.view

    _UNDERLAY_S = 0.25          # camera frames under the preview, ≤ 4 a second

    def update_display(self) -> None:
        """Runs only while Live view or Record is on: the camera's newest
        frame goes under the preview's pattern."""
        if self.panel is None:
            return
        now = time.monotonic()
        if now - self._underlay_t < self._UNDERLAY_S:
            return
        self._underlay_t = now
        self.panel.set_camera_frame(self._live_frame())

    def stop(self) -> None:
        super().stop()
        if self.panel is not None:
            self.panel.set_camera_frame(None)   # the camera is idle again

    def _show_light(self, lit: bool) -> None:
        """Make both switches say what the projector is doing; never re-triggers it."""
        if self.panel is not None:
            self.panel.set_lit(lit)
        for b in (self._light_btn, self._bar_btn):
            if b is None:
                continue
            with QSignalBlocker(b):
                b.setChecked(lit)
            b.setText(_LIGHT_ON if lit else _LIGHT_OFF)
            b.setEnabled(self.controller is not None)

    def _display_problem(self) -> str:
        """Why the SELECTED display can't be shown ('' = it can). It is never
        swapped for all-on: a stale file or a missing calibration is a fault to
        report, not a licence to light the whole field."""
        s = self.panel.settings
        if s.display_mode == MODE_PATTERN and s.pattern_path is not None \
                and not Path(s.pattern_path).is_file():
            return f"DMD not lit: pattern file {Path(s.pattern_path).name} is missing"
        if s.display_mode == MODE_ROI and s.rois and not s.calib_path:
            return "DMD not lit: ROIs need a calibration (run Calibrate… first)"
        return ""

    def _nothing_selected(self) -> bool:
        s = self.panel.settings
        return ((s.display_mode == MODE_PATTERN and s.pattern_path is None)
                or (s.display_mode == MODE_ROI and not s.rois))

    def _on_light_button(self, on: bool) -> None:
        if not on:
            self.stop_display()
            self.win.status("DMD off")
            return
        why = self._display_problem()
        if why:
            self._show_light(False)
            self.win.status(why)
            return
        fallback = self._nothing_selected()
        if fallback:
            self.panel.set_all_on()     # the tab shows what is lit
        self.display()
        if not self.controller.projecting:
            self.win.status("DMD not lit: the selection built no frame "
                            "(the console says why)")
            return
        name = {"pattern": "the pattern", "roi": "the ROIs",
                "all_on": "all-on"}[self.panel.mode]
        self.win.status(f"DMD on: {name}"
                        + (" (nothing was selected)" if fallback else ""))

    def build_panel(self) -> QWidget:
        self.panel = DmdPanel(self._settings())
        # Via the adapter: the controller is rebuilt on every Emulate toggle.
        g = self._guard
        self.panel.load_requested.connect(lambda p: g("load", self.load, p))
        self.panel.settings_changed.connect(
            lambda s: g("settings save", self._save, s, dark=False))
        self.panel.rois_edit_requested.connect(lambda: g("ROI editor", self.edit_rois))
        self.panel.calibrate_requested.connect(lambda: g("calibration", self.calibrate))
        self.panel.live_toggled.connect(self._on_live_toggled)
        return self.panel

    def _on_live_toggled(self, on: bool) -> None:
        # Or a change just before unchecking still projects 150 ms later.
        if not on:
            self._live_timer.stop()

    # ── the camera↔DMD registration ──
    def calibrate(self) -> None:
        """Align to the reticle on the live voltage camera, then save."""
        from PyQt6.QtWidgets import QMessageBox

        from acqApp.devices.voltage_cam.presets import DEFAULT_PRESET

        if self.controller is None:
            return
        if self.camera_key not in self.win.module_keys():
            QMessageBox.information(
                self.panel, "No voltage camera",
                "Calibration aligns the DMD on the voltage camera's live "
                "image, and that module isn't loaded.\n\n"
                "Restart and tick Voltage camera in the startup picker.")
            return

        # Everything downstream speaks unbinned full-sensor px, so measure at
        # full frame 1x1: a crop shifts the origin, binning scales the pixels.
        prev_preset = self.win.camera_preset(self.camera_key)
        prev_binning = self.win.camera_binning(self.camera_key)
        cropped = prev_preset is not None and prev_preset != DEFAULT_PRESET
        binned = prev_binning is not None and prev_binning != 1
        needs_switch = cropped or binned
        was_live = None
        if needs_switch:
            what = " and ".join(
                (["cropped to a smaller capture area"] if cropped else [])
                + ([f"binned {prev_binning}x{prev_binning}"] if binned else []))
            if self.win.is_recording():
                QMessageBox.warning(
                    self.panel, "Recording in progress",
                    f"The voltage camera is {what}, and calibration needs "
                    "full frame at 1x1 — but a recording is running, and "
                    "changing either needs a restart.\n\nStop recording "
                    "first, then calibrate.")
                return
            QMessageBox.information(
                self.panel, "Switching to full frame",
                f"The voltage camera is {what}. Calibration only means what "
                "it says in the pixels it was measured in, so this switches "
                "to full frame at 1x1 for the run and puts the camera back "
                "the way it was afterwards.")
            # Structural settings: stop live so the dialog restarts it with them.
            was_live = self.win.set_live(False)
            if cropped:
                self.win.set_camera_preset(self.camera_key, DEFAULT_PRESET)
            if binned:
                self.win.set_camera_binning(self.camera_key, 1)

        try:
            calib = self._align_reticle()
            # Before the rebuild below: saving over the active file must show.
            if calib is not None:
                self._save_calibration(calib)
        finally:
            # The dialog drives the controller directly; the card must follow.
            self._show_light(self.controller.projecting)
            if needs_switch:
                self.win.set_live(False)
                if cropped:
                    self.win.set_camera_preset(self.camera_key, prev_preset)
                if binned:
                    self.win.set_camera_binning(self.camera_key, prev_binning)
                self.win.set_live(was_live)
            # The card shows the held frame: rebuild it over the last reticle.
            self.controller.apply_settings(self.panel.settings)

    def _align_reticle(self):
        """`ReticleAlignDialog` on a fresh full-frame image -> its
        calibration, or None. Opens dark, lit only from its Light on; ends
        dark."""
        from PyQt6.QtCore import QEventLoop
        from PyQt6.QtWidgets import QApplication, QDialog

        from acqApp.devices.dmd.reticle_align import ReticleAlignDialog, fresh_frame

        if not self._real:
            self.win.status("DMD emulated: the reticle won't light anything")
        source = lambda: self.win.latest_frame(self.camera_key)    # noqa: E731
        was_live = self.win.set_live(True)
        try:
            # A just-started camera has to build its worker first: a long wait,
            # with no dialog up yet to stop a second click re-entering this.
            frame = fresh_frame(source, pump=lambda: QApplication.processEvents(
                QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents))
            seed, _ = self._calibration()
            dlg = ReticleAlignDialog(
                self.controller.project_frame, self.controller.resolution,
                frame, live_source=source, seed=seed,
                stop=self.controller.stop, parent=self.panel)
            accepted = dlg.exec() == QDialog.DialogCode.Accepted
            return dlg.calibration if accepted else None
        finally:
            self.controller.stop()
            self.win.set_live(was_live)

    def _save_calibration(self, calib) -> None:
        from datetime import datetime

        from PyQt6.QtWidgets import QFileDialog, QMessageBox

        here = self.panel.calib_path
        name = f"{self.key}_calib_{datetime.now():%Y%m%d_%H%M%S}.json"
        start = str(Path(here).parent / name) if here else name
        # A cancel or a failed save asks again: the alignment exists only here.
        while True:
            path, _ = QFileDialog.getSaveFileName(
                self.panel, "Save DMD calibration", start, "Calibration (*.json)")
            if not path:
                yes = QMessageBox.StandardButton.Yes
                if QMessageBox.question(
                        self.panel, "DMD calibration",
                        "Discard this alignment? It is lost unless saved.",
                        yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No) == yes:
                    self.win.status("DMD calibration not saved")
                    return
                continue
            try:
                calib.save(path)
                break
            except OSError as e:
                QMessageBox.warning(self.panel, "DMD calibration",
                                    f"Could not save: {e}\n\nPick another place.")
                start = path
        self.panel.set_calib_path(path)
        self.win.status(f"DMD calibration saved and loaded: {Path(path).name}")

    # ── photostimulation ROIs ──
    def _frame_geometry(self, frame, preset_key: str | None = None
                        ) -> tuple[tuple[float, float], float]:
        """-> (offset, scale) mapping `frame`'s px onto full-sensor px, from
        the preset it was CAPTURED under (the combo may already name the next
        one; a saved snapshot names its own): its (hpos, vpos) and binning."""
        from acqApp.devices.voltage_cam.presets import PRESETS

        preset = PRESETS.get(preset_key
                             or self.win.latest_frame_preset(self.camera_key))
        if preset is None:
            return (0.0, 0.0), 1.0
        return (preset.hpos, preset.vpos), preset.hsize / frame.shape[1]

    def _live_frame(self):
        """The camera's newest frame as a `roi_live.LiveFrame`, or None."""
        f = self.win.latest_frame(self.camera_key)
        return None if f is None else (f, *self._frame_geometry(f))

    def _editor(self, frame, preset_key: str | None = None):
        """A `RoiEditor` showing `frame`, mapped onto the calibration (which
        is in full-sensor px)."""
        from acqApp.devices.dmd.roi_panel import RoiEditor
        from acqApp.devices.voltage_cam.presets import SENSOR_H, SENSOR_W

        calib, why = self._calibration()
        if why:
            self.win.status(why)
        offset, scale = self._frame_geometry(frame, preset_key)
        ed = RoiEditor(calib, offset=offset, sensor=(SENSOR_W, SENSOR_H),
                       scale=scale)
        ed.set_image(frame)
        return ed

    def edit_rois(self) -> None:
        """`RoiEditor` on the camera's newest frame (taken full-field), live
        view under it. Starts Live view; light only from its Illuminate
        toggle, which starts on if the DMD was already lighting ROIs. On
        close the DMD goes back to what it showed, with any saved edits."""
        from PyQt6.QtWidgets import QMessageBox

        from acqApp.devices.dmd.pair_dialog import RoiLightDialog
        from acqApp.devices.dmd.roi import RoiSet

        frame = self.win.latest_frame(self.camera_key)
        if frame is None:
            QMessageBox.information(
                self.panel, "No camera frame",
                "The ROI editor draws on a voltage-camera frame, and none has "
                "arrived yet.\n\nLoad the voltage camera and press Live view "
                "(or Record), then try again.\n\nTo see the projected field in "
                "the snapshot, put the DMD in all-on and switch it on first.")
            return

        ed = self._editor(frame)
        if self.panel.rois:
            ed.load(RoiSet.from_list(list(self.panel.rois)))
        was_lit = bool(self.controller is not None and self.controller.projecting)
        saved: list = []
        dlg = RoiLightDialog(
            ed, title="Photostimulation ROIs",
            message="Draw where the DMD should light up on the snapshot (top); "
                    "the live camera below shows them over what it captures "
                    "now. With Illuminate on, every edit is projected at once.",
            live_source=self._live_frame, illuminate=self._light_rois,
            save=lambda rois: saved.append(rois.to_list()),
            set_live=self.win.set_live,
            lit=was_lit and self.panel.mode == MODE_ROI, keep_lit=was_lit,
            allow_empty=True, parent=self.panel)
        try:
            dlg.exec()
        finally:
            if saved:
                self.panel.set_rois(tuple(saved[0]))
                self.win.status(f"{len(saved[0])} photostimulation ROI(s) saved")
            # Still lit = it was lit and Illuminate stayed on: swap in the
            # saved edits, no dark gap. Switched off in the dialog: stays dark.
            if self.controller is not None and self.controller.projecting:
                self.display()
            elif self.controller is not None:
                self.controller.apply_settings(self.panel.settings)

    def _light_rois(self, rois) -> None:
        """Project `rois` without adopting them (Save does); None stops."""
        if rois is None:
            self.stop_display()
            return
        if self.controller is None:
            return
        self.controller.apply_settings(replace(
            self.panel.settings, display_mode=MODE_ROI, all_on=False,
            rois=tuple(rois.to_list())))
        self.controller.display()
        self._show_light(self.controller.projecting)

    def draw_paired_rois(self, name: str):
        """`PairRoiDialog` on the camera's newest frame (the FOV just saved)
        -> the saved ROI set's path, or None. Light only from its Illuminate
        button, and off again when it closes."""
        from acqApp.devices.dmd import roi_store
        from acqApp.devices.dmd.pair_dialog import PairRoiDialog

        frame = self.win.latest_frame(self.camera_key)
        if frame is None or self.panel is None:
            return None

        def illuminate(rois) -> None:
            if rois is None:
                self.stop_display()
            else:
                self.panel.set_roi_pattern(name, rois.to_list())
                self.display()

        dlg = PairRoiDialog(
            self._editor(frame), name, live_source=self._live_frame,
            illuminate=illuminate, set_live=self.win.set_live,
            parent=self.panel)
        dlg.exec()
        if dlg.path is not None:        # the panel shows what was saved
            self.panel.set_roi_pattern(name, roi_store.load(dlg.path).to_list())
        return dlg.path

    def draw_rois_on_snapshot(self, name: str, image_path, preset_key,
                              parent=None):
        """`PairRoiDialog` on a saved FOV's snapshot, the stage elsewhere: no
        live view and no light. -> the saved ROI set's path, or None."""
        import numpy as np
        from PIL import Image

        from acqApp.devices.dmd.pair_dialog import PairRoiDialog

        if self.panel is None or not image_path:
            return None
        try:
            frame = np.asarray(Image.open(image_path).convert("L"))
        except OSError:
            return None
        dlg = PairRoiDialog(self._editor(frame, preset_key), name,
                            live_source=None, illuminate=None,
                            parent=parent or self.panel)
        dlg.exec()
        return dlg.path

    def _calibration(self):
        """-> (calib | None, complaint). Missing is allowed but never silent."""
        path = self.panel.calib_path if self.panel is not None else ""
        if not path:
            return None, ""
        try:
            from acqApp.devices.dmd.calibration import DmdCalibration
            return DmdCalibration.load(path), ""
        except Exception as e:      # noqa: BLE001 — missing, corrupt, or stale
            return None, (f"DMD calibration {Path(path).name} could not be "
                          f"read ({type(e).__name__}) — ROIs can be drawn but "
                          f"not projected")

    def _settings(self) -> DmdSettings:
        """Saved settings; scale/rotation re-adopted from the standalone app
        if it re-aligned since our last save (`_shared_*` = what we saw)."""
        s = config.load_dataclass(DmdSettings, self.key)
        saved = config.load_settings(self.key)
        for attr, val in self._shared().items():
            if attr not in saved or saved.get(f"_shared_{attr}") != val:
                setattr(s, attr, val)
        # A launch starts with no ROIs; the calibration and pattern stay.
        if config.first_load(self.key):
            s.rois = ()
        return s

    def _save(self, s) -> None:
        d = asdict(s)
        d["pattern_path"] = str(s.pattern_path) if s.pattern_path else None
        d["rois"] = list(s.rois or ())
        for attr, val in self._shared().items():
            d[f"_shared_{attr}"] = val
        config.save_settings(self.key, d)
        if self.panel is not None and self.panel.live:
            self._live_timer.start()

    def _shared(self) -> dict[str, float]:
        return _shared_alignment() if self.shares_standalone else {}

    def build_controller(self, emulate: bool) -> None:
        s = self.panel.settings if self.panel is not None else DmdSettings()
        real = False
        if not emulate:
            try:
                # Two ALPs: without a serial, each path takes whichever is free.
                self.controller = DmdController(
                    s, serial=config.rig_device_id(self.key))
                real = True
            except Exception as e:      # noqa: BLE001 — any ALP/driver failure
                # Usually the standalone app still holds the ALP.
                print(f"[main] DMD unavailable ({type(e).__name__}: {e}) — "
                      f"using mock. If the standalone DMD app is open, close "
                      f"it and toggle Emulate off again.")
        if not real:
            self.controller = MockDmdController(s)
        self._real = real
        if self.panel is not None:
            self.panel.set_device(self.controller.device_name,
                                  self.controller.resolution, real)
        # Or Display projects the new controller's default, not the named file.
        path = s.pattern_path
        if path is not None and Path(path).is_file():
            self.controller.load_pattern(Path(path))
        self._show_light(False)         # a new controller starts dark

    def load(self, path) -> None:
        if self.controller is not None:
            self.controller.load_pattern(path)

    def display(self) -> None:
        if self.controller is not None:
            self.controller.apply_settings(self.panel.settings)
            self.controller.display()
            self._show_light(self.controller.projecting)

    def stop_display(self) -> None:
        # A pending Live update would re-light it 150 ms after this "off".
        self._live_timer.stop()
        if self.controller is not None:
            self.controller.stop()
            self._show_light(self.controller.projecting)    # a failed blank stays lit

    def on_trigger(self, name: str, duration: float) -> None:
        """The ALP holds until Stop, so a timed stimulus is display plus a
        single-shot stop; `duration <= 0` leaves it up."""
        if name != self.key:
            return
        self._guard("trigger", self._triggered, duration)

    def _triggered(self, duration: float) -> None:
        self.display()
        if duration > 0:
            self._stop_timer.start(int(duration * 1000))
        else:
            self._stop_timer.stop()

    # ── what a routine may drive ──
    def pattern_target(self):
        return self if self.controller is not None else None

    def set_pattern(self, path: str) -> None:
        """Load an image or a `.roi.json`. Uploads, projects nothing."""
        from acqApp.devices.dmd import roi_store

        p = Path(path)
        if roi_store.is_roi_file(p):
            name, rois = roi_store.load_named(p)
            self.panel.set_roi_pattern(name, rois.to_list())
            if self.controller is not None:
                self.controller.apply_settings(self.panel.settings)
        else:
            self.panel.set_pattern_path(p)
            self.load(p)

    def set_all_on(self) -> None:
        """Config only (projects at the next switch-on, or at once with Live
        update)."""
        if self.panel is not None:
            self.panel.set_all_on()

    def set_sub_sampling(self, n: int) -> None:
        """Config only; n = 1 is off."""
        if self.panel is not None:
            self.panel.set_sub_sampling(n)

    def set_light(self, on: bool) -> None:
        """THE call that emits light."""
        self.display() if on else self.stop_display()

    def attach_sink(self, rec) -> None:
        if self.controller is not None:
            self.controller.set_sink(lambda idx: rec.put(self.key, float(idx)))

    def metadata(self) -> dict[str, Any]:
        s = self.panel.settings
        c = self.controller
        w, h = c.resolution if c is not None else (0, 0)
        meta = {
            "dmd_device":      c.device_name if c is not None else "none",
            "dmd_width":       w,
            "dmd_height":      h,
            "dmd_pattern":     s.pattern_path.name if s.pattern_path else "",
            "dmd_scale_pct":   s.scale_pct,
            "dmd_rotation_deg": s.rotation_deg,
            "dmd_offset_x":    s.offset_x,
            "dmd_offset_y":    s.offset_y,
            "dmd_invert":      s.invert,
            # All-on ignores the pattern and geometry above.
            "dmd_all_on":      s.all_on,
            "dmd_fit":         s.fit,
            "dmd_sub_sampling": s.sub_sampling,
            # 0 = a Display that "worked" and projected nothing.
            "dmd_on_pixels":   c.on_pixels if c is not None else 0,
            "dmd_n_rois":      len(s.rois or ()),
            "dmd_rois":        json.dumps(list(s.rois or ())),
            "dmd_calibration": Path(s.calib_path).name if s.calib_path else "",
        }
        # dmd_x -> <key>_x, so two DMDs' keys don't collide.
        return {f"{self.key}{k[3:]}": v for k, v in meta.items()}


class Dmd2Module(DmdModule):
    """Path 2's DMD, paired with path 2's camera. No switch beside Record
    (one hold-to-light switch there is path 1's); routines drive path 1."""
    key = "dmd_2"
    tab_label = "DMD (path 2)"
    camera_key = "voltage_cam_2"
    shares_standalone = False   # the standalone app aligns path 1's DMD

    def status_widget(self):
        return None

    def pattern_target(self):
        return None
