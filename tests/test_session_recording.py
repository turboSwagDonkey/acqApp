"""The broad net: the real MainWindow, all modules, Emulate — Live view ->
Record -> puff -> DMD -> stop -> close, then the session folder must hold
every stream on one timebase (images as TIFF/AVI with timestamp CSVs, scalars
in the long CSV) with the settings JSON that makes it interpretable later.
"""
from __future__ import annotations

import re
import shutil
import sys

from _harness import (MemorySettings, Report, isolate_user_state, make_window,
                      pump, pump_until, qt_app, run_parts)

EXPECTED_STREAMS = [
    "voltage_cam", "voltage_cam_index", "pupil_cam",
    # Written even without EyeLoop (NaN rows): a gap must show in the file.
    "pupil_x", "pupil_y", "pupil_major", "pupil_minor", "pupil_angle",
    "wheel_voltage", "wheel_speed", "wheel_distance",
    "stage_x_um", "stage_y_um", "puffer", "dmd",
    # Path 2: its own camera stream, DMD frames and the ETL setpoint.
    "voltage_cam_2", "voltage_cam_2_index", "dmd_2", "etl_dpt",
]
PUPIL_FIT_STREAMS = ["pupil_x", "pupil_y", "pupil_major", "pupil_minor",
                     "pupil_angle"]

PUPIL_THRESHOLD = 57                    # not the default, so a stuck one shows

CONFIG_ATTRS = ["created", "emulated", "modules", "mouse_id", "cam_exposure_us",
                "wheel_rate_hz", "pupil_rate_hz", "stage_port", "dmd_device",
                "puffer_channel", "puffer_duration_s",
                "cam2_exposure_us", "dmd_2_device", "etl_dpt",
                # The threshold SETS the radius; without it no reproduction.
                "pupil_track_threshold", "pupil_track_model"]

# Written at close: what the run did, not how it was configured.
FINAL_ATTRS = ["cam_timestamp_source", "cam_dropped_frames",
               "cam2_timestamp_source", "cam2_dropped_frames",
               "wheel_timestamp_source", "wheel_rate_actual_hz",
               "recorder_dropped_samples", "recorder_late_samples",
               "recorder_unstamped_samples",
               # A fit slower than the camera drops frames; say by how much.
               "pupil_frames_tracked", "pupil_fits",
               # LatestImageOnly sheds frames when the grab loop falls behind.
               "pupil_frames_skipped"]

# Not the defaults, and not a line the puffer or either LED already claims.
TEST_CHANNEL = "Dev3/port0/line3"
TEST_DURATION = 0.250


def _part_session() -> int:
    r = Report("session")
    tmp = isolate_user_state()
    out = tmp / "recordings"

    # --mock before importing main: its module-level pre-init probes DCAM.
    sys.argv = ["main.py", "--mock"]
    app = qt_app()
    from acqApp import config

    enabled = set(config.MODULES)
    r.note(f"modules: {sorted(enabled)}")
    # The DO line has no widget: acqapp_local.json's, read at launch.
    config.save_settings("puffer", {"channel": TEST_CHANNEL})
    win = make_window(enabled)
    mod = {m.key: m for m in win._modules}

    win._save_panel._ed_folder.setText(str(out))
    win._save_panel._ed_mouse_id.setText("smoke")
    # TIFF: frames through acqApp, each stamped; DCIMG has only file times.
    for cam in ("voltage_cam", "voltage_cam_2"):
        fmt = mod[cam].panel._cmb_format
        fmt.setCurrentIndex(fmt.findData("tiff"))
    win._save_panel._on_edited()
    r.check(win._save_panel.writable_error() is None, "save target is writable")

    # Unisolated, this would repoint the operator's save folder at a temp dir.
    tmp_cfg = tmp / "acqapp_local.json"
    r.check(tmp_cfg.is_file() and "smoke" in tmp_cfg.read_text(encoding="utf-8"),
            "panel edits persisted to the isolated config, not the user's")

    # Control: pupil_cam's override off, before Live view, proves the checkbox
    # is not ignored.
    r.check(mod["pupil_cam"].panel.settings.led_follow_live,
            "pupil_cam's Follow Live view defaults on")
    mod["pupil_cam"].panel._chk_led_follow.setChecked(False)

    # ── Live view ────────────────────────────────────────────────────────────
    win._btn_run.setChecked(True)
    r.check(win._sync.running, "session clock running after Live view")
    pump(app, 1.0)
    for _ in range(5):
        win._display_tick()
        pump(app, 0.05)
    # ── LEDs: Follow Live view ────────────────────────────────────────────
    r.check(mod["voltage_cam"].panel.get_config().led_follow_live,
            "voltage_cam's Follow Live view defaults on")
    r.check(mod["voltage_cam"].controller.is_on,
            "primary LED followed Live view on")
    r.check(not mod["pupil_cam"].controller.is_on,
            "eye-tracking LED did NOT follow Live view (explicitly overridden off)")

    class _FailingLed:
        def set(self, on):
            raise OSError("DAQ gone")

    vc = mod["voltage_cam"]
    real_led, vc.controller = vc.controller, _FailingLed()
    vc._apply_led_follow(False)
    vc.controller = real_led
    r.check(vc.panel._chk_led.isChecked(),
            "a failed LED write leaves the switch showing the LED still on")

    # Without an eye region nothing is tracked (mock frame is 240x320). Before
    # Record, so the trace covers the file.
    pupil_panel = mod["pupil_cam"].panel
    pupil_panel.set_limit(60.0, 20.0, 260.0, 220.0)
    pupil_panel.tracking._chk_track.setChecked(True)
    pupil_panel.tracking._spn_thr.setValue(PUPIL_THRESHOLD)
    r.check(mod["pupil_cam"].panel.settings.track, "pupil tracking is on")

    r.check(mod["voltage_cam"]._img.image is not None,
            "voltage-cam frames reached the preview")
    r.check(mod["wheel"]._readout_text is not None, "wheel speed reached the readout")
    r.check(mod["pupil_cam"]._img.image is not None,
            "pupil frames reached the preview")

    # ── Puffer: the panel must actually drive the controller ─────────────────
    puffer = mod["puffer"].controller
    mod["puffer"].panel._spn_dur.setValue(TEST_DURATION)
    r.check(puffer.settings.channel == TEST_CHANNEL,
            "the config file's puffer channel reached the controller")
    r.check(config.load_settings("puffer").get("channel") == TEST_CHANNEL,
            "a duration edit left the file's channel alone")
    r.check(abs(puffer.settings.duration_s - TEST_DURATION) < 1e-9,
            "puffer duration edit reached the controller")
    fired: list[float] = []
    puffer.puff_fired.connect(lambda _t, d: fired.append(d))

    # ── Record ───────────────────────────────────────────────────────────────
    win._btn_rec.setChecked(True)
    r.check(win._recorder is not None, "recorder created")
    # Not re-resolved: the template is second-granular.
    path = win._rec_path
    if not r.check(path is not None, "window reported the recording path"):
        return r.finish()

    mod["puffer"].fire()                    # a "Test puff": no explicit duration
    r.check(fired == [TEST_DURATION],
            f"test puff used the panel duration (got {fired})")
    mod["dmd"].load(None)
    mod["dmd"].display()                    # exercise the DMD frame sink
    mod["dmd_2"].load(None)
    mod["dmd_2"].display()
    mod["etl"].set_dpt(1.25)                # a mid-recording setpoint change

    pump(app, 2.0)
    for _ in range(10):
        win._display_tick()
        pump(app, 0.03)
    drops = win._recorder.drop_count if win._recorder else -1

    # The size readout counts what the session folder holds; stat() on the
    # folder itself is 0 on NTFS. Under load the writer can still be < 1 MB.
    def readout():
        win._rec_size_t0 = 0.0
        win._refresh_rec_readout(win._sync.elapsed())
        return re.search(r"(\d+) MB|[\d.]+ GB", win._lbl_rec.text())

    pump_until(app, lambda: (lambda m: m is not None and (
        m.group(1) is None or int(m.group(1)) > 0))(readout()), 5.0)
    m = readout()
    r.check(m is not None and (m.group(1) is None or int(m.group(1)) > 0),
            f"the status bar shows the bytes on disk ({win._lbl_rec.text()!r})")

    win._btn_rec.setChecked(False)
    r.check(win._recorder is None, "recorder cleared after stop")
    r.check(win._last_rec == path and win._btn_open_last.isVisibleTo(win)
            and path.name in win.statusBar().currentMessage(),
            f"…the status names its folder, Open goes there "
            f"({win.statusBar().currentMessage()!r})")
    mod["dmd"].stop_display()
    mod["dmd_2"].stop_display()
    win._btn_run.setChecked(False)
    r.check(not win._sync.running, "session clock stopped")
    # The stage's poll worker lives with the connection, not the session, so
    # jogging works with no Live view running.
    r.check(all(m.worker is None for m in win._modules if m.key != "stage"),
            "every session-scoped worker is released")
    r.check(mod["stage"].worker is not None,
            "…but the stage's poll worker survives Live view stopping")
    r.check(not mod["voltage_cam"].controller.is_on,
            "primary LED followed Live view off again")

    win._folds["saving"].set_open(True)     # a fold remembers its state
    win.close()
    pump(app, 0.2)
    # Written, not just substituted: proves the substitute is on the real path.
    r.check("dockState" in MemorySettings.store,
            "dock layout written to the substituted QSettings, not the user's")
    import PyQt6.QtCore
    r.check(PyQt6.QtCore.QSettings is MemorySettings,
            "QSettings substitution is in place")
    # Each writing module binds its own QSettings; one bound before the patch
    # writes the operator's registry, invisibly to any check on `main`.
    import acqApp.main
    import acqApp.sidebar
    import acqApp.widgets
    for mod in (acqApp.main, acqApp.sidebar, acqApp.widgets):
        r.check(getattr(mod, "QSettings", MemorySettings) is MemorySettings,
                f"{mod.__name__} uses the substituted QSettings")
    r.check("fold/saving" in MemorySettings.store,
            "fold state written to the substitute too")

    # ── Verify the file ──────────────────────────────────────────────────────
    r.note(f"file: {path.name}  (drops while recording: {drops})")
    if not r.check(path.is_dir(), "the session folder was written"):
        return r.finish()

    import csv
    import json
    import numpy as np
    stem = path.name
    names = sorted(p.name for p in path.iterdir())
    r.note(f"files: {names}")

    def stamps(stream: str) -> np.ndarray:
        with open(path / f"{stem}_{stream}_timestamps.csv", encoding="utf-8") as f:
            return np.array([float(row["timestamp"]) for row in csv.DictReader(f)])

    with open(path / f"{stem}_data.csv", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    scalars: dict[str, list[float]] = {}
    for row in rows:
        scalars.setdefault(row["stream"], []).append(float(row["timestamp"]))

    images = {"voltage_cam": ".tiff", "voltage_cam_2": ".tiff", "pupil_cam": ".avi"}
    for name in EXPECTED_STREAMS:
        if name in images:
            f = path / f"{stem}_{name}{images[name]}"
            if not r.check(f.is_file(), f"image stream '{name}' -> {f.name}"):
                continue
            ts = stamps(name)
        else:
            if not r.check(name in scalars, f"stream '{name}' in the data CSV"):
                continue
            ts = np.array(scalars[name])
        ok = len(ts) > 0 and np.all(np.isfinite(ts)) and np.all(np.diff(ts) >= 0)
        r.check(ok, f"stream '{name}': n={len(ts)}, monotonic")

    # Path 2's ETL: the held setpoint opens the file, then the change made
    # while recording.
    etl = [float(row["value"]) for row in rows if row["stream"] == "etl_dpt"]
    r.check(len(etl) >= 2 and etl[-1] == 1.25,
            f"etl_dpt: held value at Record, then 1.25 (got {etl})")

    from acqApp.devices.pupil_cam.clip import open_clip
    clip = open_clip(path / f"{stem}_pupil_cam.avi")
    r.check(len(clip) == len(stamps("pupil_cam")),
            f"the pupil .avi has a frame per timestamp ({len(clip)})")

    with open(path / f"{stem}_settings.json", encoding="utf-8") as f:
        attrs = json.load(f)
    for key in CONFIG_ATTRS:
        r.check(key in attrs, f"metadata '{key}'")

    # Native JSON types: `emulated` must not read back as truthy "False".
    NUM   = (int, float)
    BOOL  = (bool,)
    for key, kind, label in (
        ("cam_exposure_us",          NUM,   "number"),
        ("cam_binning",              NUM,   "number"),
        ("wheel_rate_hz",            NUM,   "number"),
        ("wheel_volts_per_rev",      NUM,   "number"),
        ("recorder_dropped_samples", NUM,   "number"),
        ("dmd_invert",               BOOL,  "bool"),
        ("emulated",                 BOOL,  "bool"),
        ("cam_preset",               (str,), "string"),
    ):
        got = attrs.get(key)
        r.check(isinstance(got, kind),
                f"'{key}' reads back as a {label} "
                f"(got {type(got).__name__}: {got!r})")
    r.check(attrs.get("puffer_channel") == TEST_CHANNEL,
            f"puffer channel recorded (got {attrs.get('puffer_channel')!r})")
    for key in FINAL_ATTRS:
        r.check(key in attrs, f"close-time metadata '{key}'")
    # The placeholder written at open is overwritten at close.
    r.check(attrs.get("cam_timestamp_source") == "camera",
            f"cam_timestamp_source resolved "
            f"(got {attrs.get('cam_timestamp_source')!r})")
    # The mock encoder is sleep-paced; the file must not claim a clock.
    r.check(attrs.get("wheel_timestamp_source") == "software",
            f"the mock wheel admits a software timebase "
            f"(got {attrs.get('wheel_timestamp_source')!r})")

    # Acquisition instants, not the writer thread's arrival times.
    fts = stamps("voltage_cam")
    fdt = np.diff(fts)
    r.check(bool(np.all(fdt > 0)), "no two camera frames share a timestamp")
    r.info(f"camera frame interval: mean {fdt.mean()*1e3:.1f} ms "
           f"std {fdt.std()*1e3:.2f} ms")
    # One of each per tracked frame: a missing semi-axis is no ellipse.
    ns = {k: len(scalars.get(k, [])) for k in PUPIL_FIT_STREAMS}
    r.check(len(set(ns.values())) == 1 and min(ns.values()) > 0,
            f"the five pupil streams are the same length ({ns})")
    r.check(ns["pupil_x"] <= len(stamps("pupil_cam")),
            "…and never more samples than there were frames "
            f"({ns['pupil_x']} vs {len(stamps('pupil_cam'))})")
    r.check(attrs.get("pupil_track_threshold") == PUPIL_THRESHOLD,
            f"the threshold behind the trace is the one that was set "
            f"(got {attrs.get('pupil_track_threshold')})")
    r.check(attrs.get("pupil_fits") <= attrs.get("pupil_frames_tracked"),
            f"fits cannot exceed frames tracked "
            f"({attrs.get('pupil_fits')}/{attrs.get('pupil_frames_tracked')})")

    idx = np.array([float(row["value"]) for row in rows
                    if row["stream"] == "voltage_cam_index"])
    r.check(bool(np.all(np.diff(idx) == 1)),
            "voltage_cam_index is contiguous (no frames lost)")
    r.check(len(idx) == len(fts), "index stream aligns with the frame stream")

    shutil.rmtree(tmp, ignore_errors=True)
    return r.finish()


# ═══ the writer on its own ══════════════════════════════════════════════════

def check_settings_json_survives_bad_values(r: Report, tmp) -> None:
    """The settings JSON is rewritten on every update; a value that fails to
    serialize used to truncate it (opened "w" first), and then poisoned every
    later update, the final metadata too."""
    import json
    from acqApp.acq.writer import SessionWriter
    w = SessionWriter()
    d = tmp / "s_json"
    path = d / "s_json_settings.json"
    w.open(d, {"subject": "m1"})

    def load():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    try:
        w.update_metadata({"proto": {1: "a", "b": 2}})
        raised = False
    except Exception:                               # noqa: BLE001
        raised = True
    got = load()
    r.check(not raised and got is not None and got.get("proto") == {"1": "a", "b": 2},
            f"a dict with mixed int/str keys is filed, keys as text ({got})")

    loop: list = []
    loop.append(loop)
    try:
        w.update_metadata({"loop": loop})
    except Exception:                               # noqa: BLE001
        pass
    got = load()
    r.check(got is not None and got.get("subject") == "m1",
            f"a value that can't be written leaves the file whole ({got})")
    try:
        w.update_metadata({"final": 1})
        raised = False
    except Exception:                               # noqa: BLE001
        raised = True
    got = load() or {}
    r.check(not raised and got.get("final") == 1 and "loop" not in got,
            f"…and later updates still land ({got})")
    w.close()


def _part_writer() -> int:
    import tempfile
    from pathlib import Path
    r = Report("writer")
    tmp = Path(tempfile.mkdtemp(prefix="acqapp_writer_"))
    check_settings_json_survives_bad_values(r, tmp)
    shutil.rmtree(tmp, ignore_errors=True)
    return r.finish()


PARTS = {
    "session": _part_session,
    "writer": _part_writer,
}


if __name__ == "__main__":
    sys.exit(run_parts(PARTS))
