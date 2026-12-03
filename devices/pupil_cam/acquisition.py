"""Pupil-tracking camera — acquisition worker (Basler via pypylon).

A Basler acA1920-40umMED, USB3 Vision: it must be on a USB 3.0 port (pylon
has no reduced-speed fallback). A USB3 Micro-B socket also accepts a cable
carrying only USB2 pins.

Open the camera BEFORE importing PyQt6/pyqtgraph (Windows DLL-path
conflicts, as with DCAM in voltage_cam).
"""

from __future__ import annotations

import threading
import time

import numpy as np
from PyQt6.QtCore import pyqtSignal

from acqApp.acq.worker import PullWorker, paced


# GenICam node names differ across Basler families (USB ace: SFNC 2.0; GigE
# ace classic: the older *Abs ones). A missing node is never fatal: the camera
# still grabs on its defaults.

def _node(cam, *names):
    """First available node among `names`, or None."""
    from pypylon import genicam
    for name in names:
        try:
            n = getattr(cam, name)
            if genicam.IsAvailable(n.Node):
                return n
        except Exception:
            continue
    return None


def _set_clamped(cam, value: float, *names, label: str = "") -> float | None:
    """Set a numeric node, clamped to its own range. Returns the value set."""
    n = _node(cam, *names)
    if n is None:
        print(f"[pupil_cam] {label or names[0]}: node unavailable, left at default")
        return None
    try:
        lo, hi = n.GetMin(), n.GetMax()
        v = min(max(value, lo), hi)
        n.SetValue(v)
        if abs(v - value) > 1e-6:
            print(f"[pupil_cam] {label or names[0]}: {value:g} out of range "
                  f"[{lo:g}, {hi:g}] — clamped to {v:g}")
        return float(n.GetValue())
    except Exception as e:
        print(f"[pupil_cam] {label or names[0]}: could not set ({e})")
        return None


def _set_enum(cam, value: str, *names, label: str = "") -> bool:
    n = _node(cam, *names)
    if n is None:
        return False
    try:
        n.SetValue(value)
        return True
    except Exception as e:
        print(f"[pupil_cam] {label or names[0]} = {value!r} failed ({e})")
        return False


def open_camera(index: int = 0):
    """Open Basler camera `index` -> InstantCamera, or None. Never raises.
    Call BEFORE importing PyQt6/pyqtgraph."""
    try:
        from pypylon import pylon
        factory = pylon.TlFactory.GetInstance()
        devices = factory.EnumerateDevices()
        if not devices:
            print("[pupil_cam] no Basler cameras found")
            return None
        if index >= len(devices):
            print(f"[pupil_cam] camera index {index} out of range "
                  f"({len(devices)} found)")
            return None
        cam = pylon.InstantCamera(factory.CreateDevice(devices[index]))
        cam.Open()
        info = cam.GetDeviceInfo()
        print(f"[pupil_cam] opened {info.GetModelName()} "
              f"(SN {info.GetSerialNumber()}, {info.GetDeviceClass()})")
        return cam
    except Exception as e:
        msg = str(e)
        if "USB 2.0" in msg or "USB 3.0" in msg:
            print("[pupil_cam] camera is on a USB 2.0 port — it needs USB 3.0. "
                  "Plug it directly into a blue/SS port (not through a hub) "
                  "and use the Basler USB3 Micro-B cable.")
        print(f"[pupil_cam] camera open failed: {e}")
        return None


class PupilCameraWorker(PullWorker):
    """Grabs Mono8 frames from a Basler camera. A passed-in open camera is
    never closed here; `cam=None` makes the worker open and own one."""
    hz_update = pyqtSignal(int, float)   # (total_frames, Hz over recent window)

    _STOP_WAIT_MS = 5000
    _FPS_WINDOW_S = 1.0
    _GRAB_TIMEOUT_MS = 500      # short, so stop() stays responsive

    def __init__(self, cam=None, exposure_us: float = 8000.0, rate_hz: float = 20.0,
                 device_index: int = 0):
        super().__init__()
        self._cam          = cam
        self._device_index = device_index
        self._exposure_us  = exposure_us
        self._hz           = rate_hz
        self.exposure_min_us: float | None = None   # the camera's, once open
        self._exp_lock     = threading.Lock()
        self._pending_exp: float | None = None
        self._frame_shape: tuple[int, int] | None = None
        self._skipped = 0

    @property
    def skipped_frames(self) -> int:
        """Frames LatestImageOnly dropped (the loop fell behind); pylon's
        count, so 0 where the camera doesn't report it."""
        return self._skipped

    def set_exposure(self, us: float) -> None:
        """Queued for the grab thread; the camera is opened on the GUI one
        (docs/PUPIL_CAMERA_TRANSFER.md)."""
        self._exposure_us = us
        with self._exp_lock:
            self._pending_exp = us

    @property
    def frame_shape(self) -> tuple[int, int] | None:
        """(H, W) of the frames actually delivered, once the first has arrived."""
        return self._frame_shape

    def _configure(self, cam) -> None:
        """Free-running Mono8 at the requested exposure/rate."""
        # A Mono12 persisted in the camera would hand us uint16 and silently
        # break the tracker's threshold units and the 0-255 display levels.
        pf = _node(cam, "PixelFormat")
        if pf is not None:
            current = "?"
            try:
                current = pf.GetValue()
                if current != "Mono8":
                    pf.SetValue("Mono8")
                    print(f"[pupil_cam] pixel format: {current} → Mono8")
            except Exception as e:
                print(f"[pupil_cam] could not force Mono8 ({e}) — "
                      f"still {current!r}")

        # Auto-exposure would fight every set_exposure() call.
        _set_enum(cam, "Off", "ExposureAuto")
        _set_enum(cam, "Off", "GainAuto")
        _set_enum(cam, "Off", "TriggerMode")

        exp = _set_clamped(cam, self._exposure_us,
                           "ExposureTime", "ExposureTimeAbs", label="exposure")
        n = _node(cam, "ExposureTime", "ExposureTimeAbs")
        try:
            self.exposure_min_us = float(n.GetMin()) if n is not None else None
        except Exception:                   # noqa: BLE001 — a node that won't say
            self.exposure_min_us = None

        # Ignored unless the enable node is on.
        rate_on = _node(cam, "AcquisitionFrameRateEnable")
        if rate_on is not None:
            try:
                rate_on.SetValue(True)
            except Exception:
                pass
        rate = _set_clamped(cam, self._hz, "AcquisitionFrameRate",
                            "AcquisitionFrameRateAbs", label="frame rate")

        res = _node(cam, "ResultingFrameRate", "ResultingFrameRateAbs")
        actual = None
        try:
            actual = float(res.GetValue()) if res is not None else None
        except Exception:
            pass
        print(f"[pupil_cam] exposure={exp if exp is None else f'{exp:.0f}'} us, "
              f"requested {self._hz:g} Hz"
              + (f", set {rate:.2f}" if rate is not None else "")
              + (f", camera reports {actual:.2f} achievable" if actual else ""))
        if actual is not None and rate is not None and actual < rate - 0.5:
            print(f"[pupil_cam] frame rate limited to {actual:.2f} Hz — "
                  f"exposure or USB bandwidth is the ceiling")

    def _run(self) -> None:
        from pypylon import pylon

        own_cam = self._cam is None
        cam = open_camera(self._device_index) if own_cam else self._cam
        if cam is None:
            print("[pupil_cam] no camera — worker exiting")
            self.error.emit("no pupil camera opened — see the console, or use "
                            "Emulate")
            return

        try:
            self._configure(cam)
            cam.StartGrabbing(pylon.GrabStrategy_LatestImageOnly)

            n = 0
            failed = 0          # said once, then counted: it can repeat a lot
            win_n, win_t0 = 0, time.perf_counter()
            try:
                while not self._stop and cam.IsGrabbing():
                    with self._exp_lock:
                        pending, self._pending_exp = self._pending_exp, None
                    if pending is not None:
                        _set_clamped(cam, pending, "ExposureTime",
                                     "ExposureTimeAbs", label="exposure")

                    # Return, not Throw: a timeout must spin the loop so the
                    # stop flag is seen. It returns an empty result, whose
                    # GrabSucceeded() raises.
                    grab = cam.RetrieveResult(self._GRAB_TIMEOUT_MS,
                                              pylon.TimeoutHandling_Return)
                    if grab is None or not grab.IsValid():
                        continue
                    try:
                        if not grab.GrabSucceeded():
                            failed += 1
                            if failed == 1:
                                print(f"[pupil_cam] grab failed: "
                                      f"{grab.GetErrorDescription()} (more "
                                      f"are counted, reported at stop)")
                            continue
                        try:
                            self._skipped += int(grab.GetNumberOfSkippedImages())
                        except Exception:           # noqa: BLE001 — not reported
                            pass
                        frame = grab.Array.copy()   # buffer is reused
                        if self._frame_shape is None:
                            self._frame_shape = frame.shape
                            print(f"[pupil_cam] first frame: shape={frame.shape} "
                                  f"dtype={frame.dtype} "
                                  f"range=[{frame.min()}, {frame.max()}]")
                            if frame.dtype != np.uint8:
                                print(f"[pupil_cam] WARNING: expected uint8 "
                                      f"(Mono8), got {frame.dtype} — the "
                                      f"tracker's threshold assumes 0-255")
                        n += 1
                        win_n += 1
                        self._publish(frame)

                        now = time.perf_counter()
                        dt = now - win_t0
                        if dt >= self._FPS_WINDOW_S:
                            self.hz_update.emit(n, win_n / dt)
                            win_n, win_t0 = 0, now
                    finally:
                        grab.Release()
            finally:
                if failed > 1:
                    print(f"[pupil_cam] {failed} grabs failed of "
                          f"{failed + n}")
                if self._skipped:
                    print(f"[pupil_cam] {self._skipped} frames skipped (the "
                          f"grab loop fell behind) of {self._skipped + n}")
                try:
                    cam.StopGrabbing()
                except Exception:
                    pass
        finally:
            if own_cam:
                try:
                    cam.Close()
                except Exception:
                    pass


class MockPupilCameraWorker(PullWorker):
    """Grey frame, a dark disc of sinusoidally varying radius, and a bright
    dot standing in for the corneal glint (so glint removal is exercised)."""
    hz_update = pyqtSignal(int, float)
    H, W = 240, 320
    _STOP_WAIT_MS = 2000

    def __init__(self, rate_hz: float = 30.0):
        super().__init__()
        self._hz = max(1.0, rate_hz)

    def set_exposure(self, us: float) -> None:
        """No-op."""

    @property
    def skipped_frames(self) -> int:
        return 0

    @property
    def frame_shape(self) -> tuple[int, int]:
        return (self.H, self.W)

    def _run(self) -> None:
        t0 = time.perf_counter()
        period = 1.0 / self._hz
        cy, cx = self.H // 2, self.W // 2
        Y, X = np.ogrid[:self.H, :self.W]
        d2 = (X - cx) ** 2 + (Y - cy) ** 2

        for n in paced(period, t0, lambda: self._stop):
            if self._stop:
                break
            t = time.perf_counter() - t0
            r = 35 + 15 * np.sin(2 * np.pi * 0.1 * t)
            frame = np.full((self.H, self.W), 180, dtype=np.uint8)
            frame[d2 < r ** 2] = 20
            gr = max(2.0, 0.16 * r)     # glint, offset inside the pupil
            frame[((X - (cx + 0.35 * r)) ** 2
                   + (Y - (cy - 0.3 * r)) ** 2) < gr ** 2] = 245
            self._publish(frame)
            if n % max(1, int(self._hz)) == 0:
                self.hz_update.emit(n, n / (time.perf_counter() - t0))
