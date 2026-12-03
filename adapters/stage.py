"""The XY stage's adapter; calibration lives in `devices/stage/settings.py`.

The connection is "always-on" (build_controller/close_controller), not
per-session: positioning happens before Live view, and the poller needs no
session clock. Opening the port is safe; motion still needs a button press
(`SettingsPanel._call`). A session only adds recording the position.
"""
from __future__ import annotations

import math
import time
from typing import Any

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QWidget

from acqApp import config
from acqApp.adapters.base import ModuleAdapter
from acqApp.acq.devices import ModuleHost
from acqApp.devices.stage.acquisition import StagePollWorker
from acqApp.devices.stage.cam_axes import screen_angle, view_dir
from acqApp.devices.stage.control import MockStageController, StageController
from acqApp.devices.stage.panel import SettingsPanel as StageSettingsPanel
from acqApp.devices.stage.settings import load_settings as load_stage_settings
from acqApp.sidebar import MiniText


MOVE_GRACE_S = 0.1
# The camera the stage pairs with: axes measurement and FOV snapshots.
CAMERA_KEY = "voltage_cam"


def _cam_axes_or_none(raw) -> tuple[float, float, float, float] | None:
    """Saved `cam_axes`, or None if absent or not 4 finite numbers."""
    try:
        axes = tuple(float(v) for v in raw)
    except (TypeError, ValueError):
        return None
    ok = len(axes) == 4 and all(math.isfinite(v) for v in axes) \
        and axes[0] * axes[3] - axes[1] * axes[2] != 0
    return axes if ok else None


class StageModule(ModuleAdapter):
    key = "stage"
    tab_label = "Stage"
    own_dock = True
    _move_issued_at = float("-inf")

    # Only what the panel owns; calibration stays in the shared config
    # (nested StageAxis objects don't fit this flat JSON).
    _PANEL_KEYS = ("port", "poll_hz", "frame_rotation_deg", "drag_speed_um_s",
                   "cam_axes")
    # No widget: edited in acqapp_local.json, read at launch.
    _FILE_KEYS = ("port", "poll_hz")

    def __init__(self, win: ModuleHost) -> None:
        super().__init__(win)
        # Its own display timer: the window's only ticks during a session.
        self._disp_timer = QTimer()
        self._disp_timer.setInterval(33)
        self._disp_timer.timeout.connect(self.update_display)
        # Kept for the sidebar card: `get_latest()` consumes.
        self._pos: tuple[float, ...] | None = None
        self._offset_failed = False

    def mini_view(self) -> QWidget:
        return MiniText(self._mini_text)

    def _mini_text(self) -> tuple[str, str]:
        """Home set or not, and how jogs are turned to the camera: what the
        page's readout doesn't already say."""
        if self.panel is None:
            return "", ""
        s = self.panel.settings
        home = ("home set" if s.x.origin_set and s.y.origin_set
                else "home not set")
        axes = self.panel.cam_axes
        if axes is not None:
            turn = f"camera axes: +X {screen_angle(*view_dir(axes)[:2]):.0f}°"
        else:
            turn = f"rotation {s.frame_rotation_deg:g}°"
        return home, turn + ("" if self.controller is not None
                             else "  ·  not connected")

    def build_panel(self) -> QWidget:
        s = load_stage_settings()
        saved = config.load_settings(self.key)
        if isinstance(saved.get("port"), str) and saved["port"].strip():
            s.port = saved["port"]
        try:
            hz = float(saved.get("poll_hz"))
        except (TypeError, ValueError):
            pass
        else:
            if hz > 0:
                s.poll_hz = hz
        try:
            s.frame_rotation_deg = float(saved.get("frame_rotation_deg"))
        except (TypeError, ValueError):
            pass
        try:
            speed = float(saved.get("drag_speed_um_s"))
        except (TypeError, ValueError):
            pass
        else:
            if speed > 0:
                s.drag_speed_um_s = speed
        s.cam_axes = _cam_axes_or_none(saved.get("cam_axes"))
        self.panel = StageSettingsPanel(s)
        self.panel.settings_changed.connect(self._save)
        self.panel.save_fov_requested.connect(self.save_fov)
        self.panel.fov_preview_requested.connect(self.preview_fov)
        self.panel.home_shifted.connect(
            lambda dx, dy, dz, names: self.win.shift_routine_fov_steps(
                dx, dy, dz, names))
        # Its steps' targets would shift under it mid-run.
        self.panel.home_blocked = lambda: (
            "A routine is running: stop it before setting home or zero."
            if self.win.routine_running() else "")
        self.panel.set_camera_source(
            lambda: self.win.latest_frame(CAMERA_KEY),
            lambda: self.win.camera_binning(CAMERA_KEY) or 1)
        return self.panel

    def view_widget(self) -> QWidget:
        return self.panel.view

    def _save(self, s) -> None:
        config.save_settings(self.key,
                             {k: getattr(s, k) for k in self._PANEL_KEYS},
                             keep=self._FILE_KEYS)

    def probe_kwargs(self) -> dict[str, Any]:
        try:
            return {"stage_port": self.panel.settings.port}
        except Exception:
            return {}

    # ── connection ──
    def build_controller(self, emulate: bool) -> None:
        # Connected or not: it also keeps path 2's plane on the Z gauge.
        self._disp_timer.start()
        s = self._settings()
        ctrl = MockStageController(s) if emulate else StageController(s)
        try:
            ctrl.connect()
        except Exception as e:
            self.win.status(f"stage: could not connect on {s.port} ({e}); "
                            "the port is set in acqapp_local.json")
            return
        self.win.status(f"stage: connected ({ctrl.backend_kind})")
        self.controller = ctrl
        self._adopt(StagePollWorker(ctrl, s.poll_hz))
        # MAX_FAILS reads in a row end the poll: the shown position would go stale.
        self.worker.error.connect(self.panel.clear_position)
        self.worker.start()
        self.panel.bind_controller(ctrl)

    def close_controller(self) -> None:
        # Each step independent, so a dead port can't strand a half teardown.
        self._disp_timer.stop()
        self._pos = None
        if self.panel is not None:
            self.panel.bind_controller(None)
        if self.worker is not None:
            self.worker.stop()
            self.worker = None
        if self.controller is not None:
            try:
                self.controller.close()
            except Exception as e:
                print(f"[stage] close failed ({type(e).__name__}: {e})")
            self.controller = None

    def start(self) -> None:
        pass    # running since build_controller

    def stop(self) -> None:
        pass    # the connection outlives the session

    def update_display(self) -> None:
        # A timer slot: an escape would abort the app.
        try:
            self.panel.set_focus_offset(self.win.focus_offset())
        except Exception as e:      # noqa: BLE001
            if not self._offset_failed:     # once, not at 30 Hz
                self._offset_failed = True
                self.win.status(f"stage: path 2 focus: {type(e).__name__}: {e}")
        pos = self.worker.get_latest() if self.worker is not None else None
        if pos is not None:
            self._pos = pos
            self.panel.set_readout(pos[0], pos[1],
                                   pos[2] if len(pos) > 2 else None)

    def on_modules_changed(self) -> None:
        """The ETL came or went: its plane with it, without waiting a tick."""
        if self.panel is not None:
            self.panel.set_focus_offset(self.win.focus_offset())

    # ── saved FOVs ──
    def save_fov(self) -> None:
        """Save the panel's displayed position plus a camera snapshot. Reads
        only; never commands the stage or camera."""
        from PyQt6.QtWidgets import QInputDialog, QMessageBox

        from acqApp.devices.stage import fov_store
        from acqApp.routines import pairs

        if not self.panel.connected:
            QMessageBox.information(
                self.panel, "Stage not connected",
                "The stage isn't connected: check that it's powered on and "
                f"that \"port\" ({self.panel.settings.port}) under stage in "
                "acqapp_local.json is its serial port, then restart.")
            return
        if not self.panel.position_known:
            QMessageBox.information(
                self.panel, "Save FOV",
                "No position reading from the stage (yet, or its polling "
                "stopped), so there is nothing true to save.")
            return
        x_um, y_um, z_um = self.panel.current_position
        dmd = self.win.pattern_target()
        prompt = f"FOV name (saved as <name>{pairs.FOV_SUFFIX}):"
        if dmd is not None and self.win.latest_frame(CAMERA_KEY) is None:
            prompt += ("\n\nNo voltage-cam frame yet, so no snapshot and no "
                       "DMD ROIs: Cancel, start Live, then Save FOV again.")
        elif dmd is not None:
            prompt += (f"\nNext you draw its DMD ROIs; they take the same "
                       f"name (<name>{pairs.ROI_SUFFIX}).")
        base, ok = QInputDialog.getText(self.panel, "Save FOV", prompt)
        base = pairs.base_name(base)
        if not ok or not base:
            return
        name = pairs.fov_name(base)
        try:
            path = fov_store.save(
                name, x_um, y_um, z_um=z_um,
                camera_preset=self.win.camera_preset(CAMERA_KEY),
                png_bytes=self._snapshot_png())
        except OSError as e:            # a slot: escaping would abort the app
            QMessageBox.warning(self.panel, "Save FOV", f"Could not save: {e}")
            return
        self.panel.refresh_fovs()
        self.win.status(f'Saved FOV "{name}" at {x_um:.0f}, {y_um:.0f} µm '
                        f"({path.name})")
        if dmd is None:
            return
        if self.win.latest_frame(CAMERA_KEY) is None:
            self.win.status(f'Saved FOV "{name}" without DMD ROIs: no '
                            "voltage-cam frame yet (start Live first)")
            return
        roi_path = dmd.draw_paired_rois(pairs.roi_name(base))
        if roi_path is not None:
            self.win.status(f'Saved FOV "{name}" with its DMD ROI set '
                            f'"{pairs.roi_name(base)}"')
            self.win.add_routine_fov_step(path, roi_path)

    def preview_fov(self, fov):
        """Non-modal look at `fov`: its paired ROI set's saved image (the
        snapshot with the shapes), else the bare snapshot -> the dialog."""
        from PyQt6.QtCore import Qt

        from acqApp.devices.dmd import roi_store
        from acqApp.devices.stage.fov_preview import FovPreview
        from acqApp.routines import pairs

        z = f", z {fov.z_um:.0f}" if fov.z_um is not None else ""
        lines = [f"{fov.x_um:.0f}, {fov.y_um:.0f}{z} µm · saved "
                 f"{fov.saved_at.replace('T', ' ')}"]
        image = None
        roi = pairs.roi_for_fov(fov)
        if roi is None:
            lines.append("No DMD ROI set paired with it: the snapshot alone.")
        else:
            try:
                roi_name, rois = roi_store.load_named(roi)
                what = f'DMD ROI set "{roi_name}" ({len(rois)} ROIs)'
            except (OSError, ValueError):   # a slot: escaping would abort the app
                what = f"DMD ROI set {roi.name} (unreadable)"
            png = roi_store.image_for(roi)
            if png.is_file():
                image = png
                lines.append(f"{what}, as drawn on the snapshot.")
            else:
                lines.append(f"{what} was saved before ROI images were kept: "
                             "the snapshot alone, without its shapes.")
        dlg = FovPreview(fov.name, "\n".join(lines), image or fov.image_path,
                         parent=self.panel)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.show()
        return dlg

    def _snapshot_png(self) -> bytes | None:
        """The newest camera frame as the preview shows it (downsampled,
        1-99 % stretch), or None."""
        frame = self.win.latest_frame(CAMERA_KEY)
        if frame is None:
            return None
        import io

        import numpy as np
        from PIL import Image

        from acqApp.adapters.base import DISP_DS

        small = frame[::DISP_DS, ::DISP_DS]
        lo, hi = np.percentile(small, (1, 99))
        span = max(float(hi) - float(lo), 1.0)
        img8 = np.clip((small.astype(np.float32) - lo) / span * 255.0,
                       0, 255).astype(np.uint8)
        buf = io.BytesIO()
        Image.fromarray(img8).save(buf, format="PNG")    # 2-D uint8: "L"
        return buf.getvalue()

    # ── recording ──
    def attach_sink(self, rec) -> None:
        if self.worker is None:
            return

        def sink(pos: tuple[float, ...]) -> None:
            rec.put("stage_x_um", pos[0])
            rec.put("stage_y_um", pos[1])
            if len(pos) > 2:                 # only on a rig with Z
                rec.put("stage_z_um", pos[2])

        self.worker.set_sink(sink)

    def metadata(self) -> dict[str, Any]:
        s = self.panel.settings
        return {"stage_port": s.port, "stage_poll_hz": s.poll_hz,
                "stage_z_enabled": s.has_z}

    # ── what a routine may drive ──
    def stage_target(self):
        """None until connected, so a routine is refused up front."""
        return self if self.controller is not None else None

    def move_to(self, x_um: float | None, y_um: float | None,
               z_um: float | None = None) -> None:
        """MOTION, one axis at a time."""
        if self.controller is None:
            raise RuntimeError("stage not connected")
        for which, um in (("x", x_um), ("y", y_um), ("z", z_um)):
            if um is not None:
                self.controller.move_to_um(which, float(um))
        self._move_issued_at = time.monotonic()

    def is_moving(self) -> bool:
        """True for a short grace after a command: the status bit lags."""
        if self.controller is None:
            raise RuntimeError("stage not connected")
        if time.monotonic() - self._move_issued_at < MOVE_GRACE_S:
            return True
        return self.controller.is_moving()

    def stop_motion(self) -> None:
        """Guarded: called exactly when the link may already be dead."""
        if self.controller is not None:
            try:
                self.controller.stop_all()
            except Exception as e:      # noqa: BLE001
                print(f"[stage] stop_all failed ({type(e).__name__}: {e})")

    def _settings(self):
        """Live, so a recalibration reaches a routine; off disk before the
        panel exists."""
        return (self.panel.settings if self.panel is not None
                else load_stage_settings())

    def limits_um(self):
        s = self._settings()
        return (s.x.soft_limits_um(), s.y.soft_limits_um())

    def has_z(self) -> bool:
        return self._settings().has_z

    def z_limits_um(self):
        s = self._settings()
        return s.z.soft_limits_um() if s.has_z else None

    def active_fov_name(self) -> str:
        return self.panel.active_fov_name if self.panel is not None else ""

    def camera_axes(self):
        return self.panel.cam_axes if self.panel is not None else None
