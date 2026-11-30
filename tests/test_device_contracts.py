"""`acq/devices.py`'s protocols are honoured — there is no type checker here,
so an unasserted Protocol catches nothing.

  1. Conformance — every twin satisfies the protocol its adapter reads it
     through. Checked on the classes, never by constructing a real driver.
  2. Parity — real and mock expose the same public API, bar an allowlist
     (a property added to the real class and forgotten on the mock).
  3. The getattr/hasattr probes are gone from `adapters/`.
  4. The window surface — `MainWindow` provides all of `ModuleHost`, and no
     adapter reaches past it (which a Protocol cannot see).

Each layer carries a control that must FAIL.
"""
from __future__ import annotations

import sys

from _harness import Report, block_real_devices

block_real_devices()

from acqApp.acq.devices import (            # noqa: E402
    CameraWorker, ClockedWorker, DeviceWorker, ExposureControl,
    OutputController, ProjectorController, RawProjector, RecordingOutput,
)


def has_all(cls, proto) -> list[str]:
    """Members of `proto` that `cls` does not provide. On the CLASS: building
    an `OrcaFireWorker` or a `DmdController` opens hardware."""
    wanted = [m for m in getattr(proto, "__protocol_attrs__", None)
              or _members(proto)]
    return sorted(m for m in wanted if not hasattr(cls, m))


def _members(proto) -> set[str]:
    """Protocol members, walking the protocol's own bases (not object's)."""
    out: set[str] = set()
    for klass in proto.__mro__:
        if klass.__name__ in ("Protocol", "Generic", "object"):
            continue
        out |= {n for n in vars(klass) if not n.startswith("_")}
        out |= {n for n in getattr(klass, "__annotations__", {})
                if not n.startswith("_")}
    return out


def public(cls, base) -> set[str]:
    """What `cls` adds to `base`, publicly."""
    return ({n for n in dir(cls) if not n.startswith("_")}
            - {n for n in dir(base) if not n.startswith("_")})


def main() -> int:
    r = Report("contracts")

    from PyQt6.QtCore import QObject
    from acqApp.acq.worker import PullWorker
    from acqApp.devices.voltage_cam.acquisition import OrcaFireWorker, MockCameraWorker
    from acqApp.devices.wheel.acquisition import EncoderWorker, MockEncoderWorker
    from acqApp.devices.pupil_cam.acquisition import (PupilCameraWorker,
                                              MockPupilCameraWorker)
    from acqApp.devices.pupil_cam.control import LedController, MockLedController
    from acqApp.devices.pupil_cam.video import VideoFileCameraWorker
    from acqApp.devices.puffer.control import PufferController, MockPufferController
    from acqApp.devices.dmd.control import DmdController, MockDmdController
    from acqApp.devices.etl.control import EtlController, MockEtlController
    from acqApp.devices.stage.acquisition import StagePollWorker

    # ── 1. conformance ───────────────────────────────────────────────────────
    CONFORM = [
        (OrcaFireWorker,          CameraWorker),
        (MockCameraWorker,        CameraWorker),
        (EncoderWorker,           ClockedWorker),
        (MockEncoderWorker,       ClockedWorker),
        (PupilCameraWorker,       ExposureControl),
        (MockPupilCameraWorker,   ExposureControl),
        (VideoFileCameraWorker,   ExposureControl),
        (PupilCameraWorker,       DeviceWorker),
        (MockPupilCameraWorker,   DeviceWorker),
        (VideoFileCameraWorker,   DeviceWorker),
        (StagePollWorker,         DeviceWorker),
        (PufferController,        RecordingOutput),
        (MockPufferController,    RecordingOutput),
        (DmdController,           ProjectorController),
        (MockDmdController,       ProjectorController),
        # The reticle calibration: needs the frame not reshaped, nothing wider.
        (DmdController,           RawProjector),
        (MockDmdController,       RawProjector),
        (EtlController,           RecordingOutput),
        (MockEtlController,       RecordingOutput),
    ]
    for cls, proto in CONFORM:
        missing = has_all(cls, proto)
        r.check(not missing,
                f"{cls.__name__} satisfies {proto.__name__}"
                + (f" — MISSING {missing}" if missing else ""))

    # The LED's state is illumination, not an event; `detach_sink` asks this.
    for cls in (LedController, MockLedController):
        r.check(bool(has_all(cls, RecordingOutput)),
                f"{cls.__name__} is deliberately NOT a RecordingOutput "
                f"(no set_sink to detach)")
        r.check(bool(has_all(cls, OutputController)),
                "…nor an OutputController (it has no apply_settings)")

    # CONTROL: or `has_all` is vacuous and every check above passes for free.
    class AlmostAProjector:
        def apply_settings(self, s): ...
        def close(self): ...
        def set_sink(self, s): ...
        device_name = "fake"
        resolution = (1, 1)
        frame = None
        projecting = False
        # on_pixels deliberately absent

    missing = has_all(AlmostAProjector, ProjectorController)
    r.check(missing == ["on_pixels"],
            f"control: a projector missing only on_pixels is caught "
            f"(got {missing})")
    # Merged, a controller that projects only THROUGH build_frame could be
    # handed to the reticle calibration.
    r.check(has_all(AlmostAProjector, RawProjector) == ["project_frame", "stop"],
            f"control: RawProjector is a separate promise, not implied by "
            f"ProjectorController (missing "
            f"{has_all(AlmostAProjector, RawProjector)})")

    # ── 2. parity ────────────────────────────────────────────────────────────
    # (real, mock, base, deliberately real-only, deliberately mock-only)
    PAIRS = [
        (OrcaFireWorker, MockCameraWorker, PullWorker,
         # Qt signals and a query that only means something against a device.
         {"drops_update", "timing_update", "achievable_hz"}, set()),
        (EncoderWorker, MockEncoderWorker, PullWorker,
         set(), {"RATE"}),                      # mock's synthetic sample rate
        (PupilCameraWorker, MockPupilCameraWorker, PullWorker,
         set(), {"W", "H"}),                    # mock's synthetic frame size
        (PupilCameraWorker, VideoFileCameraWorker, PullWorker,
         set(), {"n_frames", "source_name"}),   # what clip, and how long
        (LedController, MockLedController, object, set(), set()),
        (PufferController, MockPufferController, QObject, set(), set()),
        (DmdController, MockDmdController, QObject, set(), set()),
        (EtlController, MockEtlController, object, set(), set()),
    ]
    for real, mock, base, ok_real, ok_mock in PAIRS:
        real_only = public(real, base) - public(mock, base) - ok_real
        mock_only = public(mock, base) - public(real, base) - ok_mock
        r.check(not real_only and not mock_only,
                f"{real.__name__} / {mock.__name__} expose the same API"
                + (f" — real-only {sorted(real_only)}" if real_only else "")
                + (f" — mock-only {sorted(mock_only)}" if mock_only else ""))

    # The drift this exists to catch: `skipped_frames` was real-only, read
    # through a getattr default, so a lossy real run and a mock both filed 0.
    drifted = public(OrcaFireWorker, PullWorker) - (
        public(MockCameraWorker, PullWorker) | {"drops_update", "timing_update",
                                                "achievable_hz"})
    r.check(not drifted, f"control target: skipped_frames is now on both "
                         f"(residual drift {sorted(drifted)})")
    r.check("skipped_frames" in public(MockCameraWorker, PullWorker),
            "the mock camera declares skipped_frames, so cam_dropped_frames "
            "is read rather than defaulted")

    # ── 3. the probes are actually gone from the adapters ────────────────────
    # Comments are stripped: the replacement code names the old probes, and a
    # raw-text search read that as the thing it warns about. The whole package
    # is scanned — pinned to one file, it went vacuous when that file moved.
    import io
    import tokenize
    from pathlib import Path

    def strip(raw: str, *kinds: int) -> str:
        return tokenize.untokenize(
            tok for tok in tokenize.generate_tokens(io.StringIO(raw).readline)
            if tok.type not in kinds)

    pkg = Path(__file__).resolve().parents[1] / "adapters"
    sources = sorted(pkg.glob("*.py"))
    raw = "\n".join(p.read_text(encoding="utf-8") for p in sources)
    # Per file: `untokenize` works from token positions.
    text = "\n".join(strip(p.read_text(encoding="utf-8"), tokenize.COMMENT)
                     for p in sources)
    r.check(len(sources) >= 8 and "device_name" in text
            and len(text) > len(raw) / 2,
            f"control: the comment-stripped source is still real code "
            f"({len(sources)} files)")
    for needle, why in (
        ('getattr(c, "device_name"', "the DMD device name"),
        ('getattr(c, "on_pixels"', "the DMD's on-pixel count"),
        ('getattr(self.worker, "timestamp_source"', "a worker's timebase"),
        ('getattr(self.worker, "skipped_frames"', "camera-side frame drops"),
        ('hasattr(self.worker, "set_exposure")', "pupil exposure"),
    ):
        r.check(needle not in text,
                f"the adapters no longer guess {why} with a default")

    # ── 4. the window surface stays narrow (A4) ──────────────────────────────
    # Both halves: conformance alone misses an adapter reaching into
    # `win._save_panel`; the scan alone misses the window dropping a service.
    import re
    from acqApp.acq.devices import ModuleHost

    # Safe: pylablib is stubbed, so main.py's DCAM pre-init finds no camera.
    from acqApp.main import MainWindow

    missing = has_all(MainWindow, ModuleHost)
    r.check(not missing,
            "MainWindow provides the whole ModuleHost surface"
            + (f" — MISSING {missing}" if missing else ""))

    declared = _members(ModuleHost)
    # Strings go too (the package docstring says "every `self.win.X`"); section
    # 3 keeps them, since its needles contain string literals.
    used = set(re.findall(
        r"self\.win\.(\w+)",
        "\n".join(strip(p.read_text(encoding="utf-8"),
                        tokenize.COMMENT, tokenize.STRING) for p in sources)))
    extra = sorted(used - declared)
    r.check(not extra,
            "every self.win.X in adapters/ is declared on ModuleHost"
            + (f" — undeclared {extra}" if extra else ""))

    # CONTROL 1: a regex that matched nothing would pass the above forever.
    r.check(len(used) >= 7 and "status" in used,
            f"control: the scan found the adapters' calls ({len(used)} distinct)")

    # CONTROL 2: an adapter helping itself to a private widget is rejected.
    rogue = set(re.findall(r"self\.win\.(\w+)",
                           "self.win._save_panel.setEnabled(False)")) - declared
    r.check(rogue == {"_save_panel"},
            f"control: a reach past the surface is caught (got {sorted(rogue)})")

    # CONTROL 3: conformance must fail on an incomplete host.
    class AlmostAHost:
        sync = None
        cam_handle = None
        def camera_handle(self, index): return None
        def status(self, m): ...
        def set_expected_rate(self, mbps, writer_mbps=0.0, source=""): ...
        def on_worker_error(self, m): ...
        def module_keys(self): return []
        def latest_frame(self, key): return None
        def latest_frame_preset(self, key): return None
        def set_live(self, on): return False
        def set_recording(self, on): return False
        def is_recording(self): return False
        def ensure_mouse_id(self, then="try again"): return True
        def camera_preset(self, key): return None
        def camera_overlay_color(self, key): return None
        def set_view_shown(self, key, shown): ...
        def set_camera_preset(self, key, preset): return None
        def camera_binning(self, key): return None
        def set_camera_binning(self, key, n): return None
        def set_camera_trigger(self, key, on): return None
        def routine_arming_trigger(self, on): ...
        def set_camera_burst(self, key, n): return None
        def add_routine_fov_step(self, fov, roi): return None
        def routine_running(self): return False
        def shift_routine_fov_steps(self, dx, dy, dz, names): return None
        def camera_burst_frames(self, key): return None
        def rearm_camera_trigger(self, key): return None
        def arm_camera_with_next_file(self, key): return None
        def seal_camera_file(self, key): return None
        def camera_trigger_gate(self, key): return None
        def set_modules(self, keys): return [], []
        def stage_target(self): return None
        def pattern_target(self): return None
        def led_target(self): return None
        def puffer_target(self): return None
        def frame_rate_hz(self): return None
        def focus_offset(self): return None
        def active_fov_name(self): return ""
        def roll_recording(self): return False
        def set_routine_save_context(self, fov, trial, coords=None): ...
        def recording_path(self): return None
        def routine_folder(self): return None
        def dcimg_enabled(self): return False
        def dcimg_target(self, stream): return None
        def dcimg_frames(self, stream): return None
        def camera_ready(self, stream): return True
        # signal_sources deliberately absent

    r.check(has_all(AlmostAHost, ModuleHost) == ["signal_sources"],
            f"control: a host missing only signal_sources is caught "
            f"(got {has_all(AlmostAHost, ModuleHost)})")

    return r.finish()


if __name__ == "__main__":
    sys.exit(main())
