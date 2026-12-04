"""Stage model and controller: persisted calibration, the Z axis.

  acqApp\\.venv\\Scripts\\python.exe acqApp\\tests\\test_stage.py [-q] [--part NAME]
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np

from _harness import Report, run_parts
from acqApp.devices.stage import settings as S
from acqApp.devices.stage.control import (StageController,
                                          StageControllerError,
                                          MockStageController, _pick_axis)


# ═══ state (was test_stage_state.py) ════════════════════════════════════

UPDATES = {1: {"true_center": 12345, "soft_min": -1000, "soft_max": 1000},
           2: {"true_center": 6789}}


def redirect_config(tmp: Path, name: str) -> Path:
    """Point config_path() at a temp file — never the operator's calibration."""
    path = tmp / name
    S._SHARED_CONFIG = path
    S._LOCAL_CONFIG = path
    return path


def check_guards(r: Report) -> None:
    """#6 — motion on a disconnected controller is a stage error, not a crash."""
    ctl = StageController(S.StageSettings())          # never connect()ed
    for label, call in (
        ("move_to_um", lambda: ctl.move_to_um("x", 100.0)),
        ("jog_um",     lambda: ctl.jog_um("x", 10.0)),
        ("read_xy_um", lambda: ctl.read_xy_um()),
        # "not connected" is checked before "no Z stage".
        ("read_z_um",  lambda: ctl.read_z_um()),
    ):
        try:
            call()
        except StageControllerError:
            r.check(True, f"{label}() while disconnected raises StageControllerError")
        except Exception as e:                        # noqa: BLE001 - report it
            r.check(False, f"{label}() raised {type(e).__name__}: {e}")
        else:
            r.check(False, f"{label}() while disconnected did not raise")

    # Teardown paths call these.
    try:
        ctl.stop("x")
        ctl.stop_all()
        r.check(True, "stop()/stop_all() while disconnected are no-ops")
    except Exception as e:                            # noqa: BLE001
        r.check(False, f"stop() while disconnected raised {type(e).__name__}: {e}")


def check_persist_missing(r: Report, tmp: Path) -> None:
    """#7 — no config file yet: create one instead of raising."""
    path = redirect_config(tmp, "missing.json")
    r.check(not path.exists(), "config file absent to begin with")
    try:
        S.save_axis_updates(UPDATES)
    except Exception as e:                            # noqa: BLE001
        r.check(False, f"save_axis_updates raised {type(e).__name__}: {e}")
        return
    r.check(path.is_file(), "a config file was created")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    by_index = {a["index"]: a for a in cfg["axes"]}
    r.check(by_index[1]["true_center"] == 12345 and by_index[2]["true_center"] == 6789,
            "both axes' calibration survived to disk")


def check_persist_merges(r: Report, tmp: Path) -> None:
    """An existing config keeps its other keys, and is backed up first."""
    path = redirect_config(tmp, "existing.json")
    original = {"port": "COM54", "margin_um": 50,
                "axes": [{"index": 1, "counts_per_um": 20.0, "slope": 1.5},
                         {"index": 2, "counts_per_um": 20.0}]}
    path.write_text(json.dumps(original), encoding="utf-8")

    S.save_axis_updates({1: {"true_center": 999}})
    cfg = json.loads(path.read_text(encoding="utf-8"))
    ax1 = {a["index"]: a for a in cfg["axes"]}[1]
    r.check(cfg.get("port") == "COM54", "unrelated top-level keys untouched")
    r.check(ax1.get("counts_per_um") == 20.0 and ax1.get("slope") == 1.5,
            "unrelated axis keys untouched")
    r.check(ax1.get("true_center") == 999, "the update landed")

    bak = path.with_suffix(path.suffix + ".bak")
    r.check(bak.is_file() and json.loads(bak.read_text(encoding="utf-8")) == original,
            "previous contents kept as .bak (one step undoable)")


def check_persist_corrupt(r: Report, tmp: Path) -> None:
    """A truncated config must not swallow a just-measured calibration."""
    path = redirect_config(tmp, "corrupt.json")
    # Killed mid-write.
    path.write_text('{"axes": [{"index": 1,', encoding="utf-8")

    try:
        S.save_axis_updates({1: {"true_center": 42}})
    except Exception as e:                            # noqa: BLE001
        r.check(False, f"save over a corrupt config raised {type(e).__name__}: {e}")
        return
    cfg = json.loads(path.read_text(encoding="utf-8"))
    r.check({a["index"]: a for a in cfg["axes"]}[1]["true_center"] == 42,
            "calibration written over a corrupt config")
    bad = path.with_suffix(path.suffix + ".corrupt")
    r.check(bad.is_file() and bad.read_text(encoding="utf-8").startswith('{"axes"'),
            "the corrupt original is preserved in .corrupt, not discarded")


def check_load_corrupt_uses_backup(r: Report, tmp: Path) -> None:
    """A broken file used to load as defaults: no origin, no soft limits,
    silently. Now its .bak is used, and saving builds on that, keeping it."""
    path = redirect_config(tmp, "broken.json")
    bak = path.with_suffix(path.suffix + ".bak")
    good = {"port": "COM7", "axes": [
        {"index": 0, "counts_per_um": 20.0, "true_center": 100,
         "soft_min": -1000, "soft_max": 1000},
        {"index": 1, "counts_per_um": 20.0}]}
    bak.write_text(json.dumps(good), encoding="utf-8")
    path.write_text('{"port": "COM7", "axes": [{"ind', encoding="utf-8")
    s = S.load_settings()
    r.check(s.port == "COM7" and s.x.soft_min == -1000 and s.x.origin_set
            and "backup" in s.load_problem,
            f"a broken file loads its .bak, and says so ({s.load_problem!r})")
    S.save_axis_updates({1: {"true_center": 5}})
    cfg = json.loads(path.read_text(encoding="utf-8"))
    r.check(cfg.get("port") == "COM7"
            and {a["index"]: a for a in cfg["axes"]}[0].get("soft_max") == 1000
            and json.loads(bak.read_text(encoding="utf-8")) == good,
            "saving over it builds on the backup and leaves the backup intact")

    path.write_text("{", encoding="utf-8")
    bak.unlink()
    s = S.load_settings()
    r.check(s.x.soft_min is None and "NO SOFT LIMITS" in s.load_problem,
            "no usable backup either: defaults, with a loud warning")
    path.unlink()
    r.check(S.load_settings().load_problem == "",
            "a missing file (never calibrated) is not a problem")


def check_mcm301_open_releases_handle(r: Report) -> None:
    """An Open() whose IsOpen() then says closed must Close() its handle, not
    drop it (no DLL, no port: a fake library)."""
    from acqApp.devices.stage import mcm301_driver as M

    class FakeLib:
        closed: list[int] = []
        def Open(self, *_a): return 7
        def IsOpen(self, *_a): return 0
        def Close(self, hdl): FakeLib.closed.append(hdl); return 0

    saved = M._load_lib, M.list_devices
    M._load_lib = lambda: FakeLib()
    M.list_devices = lambda: [("101", "COM10")]
    try:
        dev = M.MCM301("COM10")
        try:
            dev.open()
            r.check(False, "open() accepted a handle IsOpen() calls closed")
        except M.MCM301Error:
            r.check(FakeLib.closed == [7] and not dev.is_open,
                    f"the refused handle was closed ({FakeLib.closed})")
    finally:
        M._load_lib, M.list_devices = saved


def check_drivers_stop_every_axis(r: Report) -> None:
    """STOP ALL is pressed exactly when the link is failing: one axis's
    failed stop must not leave the others moving (no port, no DLL)."""
    from acqApp.devices.stage import driver as D
    from acqApp.devices.stage import mcm301_driver as M

    for label, dev in (("MCM6101", D.MCM6101("COM_NONE")),
                       ("MCM301", M.MCM301("COM_NONE"))):
        sent: list[int] = []

        def stop(axis, profiled=True, _sent=sent):
            _sent.append(axis)
            if axis == 0:
                raise OSError("write timeout")
        dev.stop = stop
        try:
            dev.stop_all([0, 1, 2])
            r.check(False, f"{label}: a failed stop was swallowed")
        except OSError:
            r.check(sent == [0, 1, 2],
                    f"{label}: axes 1 and 2 still got their stop after axis "
                    f"0's failed, and the failure is raised ({sent})")


def check_stop_all_ends_frame_run(r: Report) -> None:
    """Esc (STOP ALL) during Re-establish frame: the run used to keep waiting
    for the limit (up to 150 s), then send its probe moves anyway. No port:
    the driver's status and sends are faked."""
    import struct
    import threading
    import time
    from acqApp.devices.stage import driver as D

    for phase in ("seek", "probe"):
        dev = D.MCM6101("COM_NONE")
        state = {"moving": phase == "seek"}
        sends: list[tuple[int, int | None]] = []

        def get_status(axis, wait=0.4, _s=state):
            bits = D.STATUS_MOVING_REV if _s["moving"] else D.STATUS_REV_HWLIMIT
            return D.AxisStatus(axis, 0, 0, bits)

        def send(cmd, axis, data=None, _s=state, _sends=sends, **_k):
            target = struct.unpack("<Hi", data)[1] if data else None
            _sends.append((cmd, target))
            if cmd == D.MGMSG_MOT_MOVE_ABSOLUTE and target == 20000:
                _s["moving"] = True                 # the first probe runs on
        dev.get_status, dev._send = get_status, send

        s = S.StageSettings(x=S.StageAxis(0, "X", 2.0), y=S.StageAxis(1, "Y", 2.0))
        ctrl = StageController(s)
        ctrl._dev, ctrl.backend_kind = dev, "mcm6101"
        dev.stop_all([0, 1])                        # an earlier, unrelated STOP ALL
        out: list[BaseException] = []

        def run(_out=out):
            try:
                ctrl.establish_frame()
            except BaseException as e:              # noqa: BLE001 - checked below
                _out.append(e)
        t = threading.Thread(target=run, daemon=True)
        t.start()
        time.sleep(1.2)
        r.check(t.is_alive(), f"{phase}: fixture — the run is under way, "
                              f"an earlier STOP ALL forgotten")
        stop_at = len(sends)
        ctrl.stop_all()
        t.join(2.0)
        moves_after = [x for x in sends[stop_at:]
                       if x[0] == D.MGMSG_MOT_MOVE_ABSOLUTE]
        r.check(not t.is_alive() and out and "STOP ALL" in str(out[0])
                and not moves_after,
                f"{phase}: STOP ALL ends the frame run with no further move "
                f"({'running' if t.is_alive() else out[:1]}, {moves_after})")

    # Between axes: X done, STOP ALL, then the controller calls Y's run.
    dev = D.MCM6101("COM_NONE")
    sends = []
    dev._send = lambda cmd, axis, data=None, **_k: sends.append(cmd)
    dev.begin_frame_run()
    dev.stop_all([0, 1])
    try:
        dev.establish_frame(1, 100000)
        raised = ""
    except D.MCM6101Error as e:
        raised = str(e)
    r.check("STOP ALL" in raised and D.MGMSG_MOT_MOVE_ABSOLUTE not in sends,
            f"a STOP ALL between axes stops the next axis before it moves "
            f"({raised or 'no raise'}, {sends})")


def check_mcm6101_open_releases_port(r: Report) -> None:
    """A port that opens but then fails its setup is closed, not held: the
    caller never gets the driver back to close() it."""
    from acqApp.devices.stage import driver as D

    class FakeSerial:
        opened: list["FakeSerial"] = []

        def __init__(self, *_a, **_k):
            self.is_open = True
            FakeSerial.opened.append(self)

        @property
        def dtr(self):
            return False

        @dtr.setter
        def dtr(self, _v):
            raise OSError("device not functioning")

        def close(self):
            self.is_open = False

    saved = D.serial.Serial
    D.serial.Serial = FakeSerial
    try:
        dev = D.MCM6101("COM_NONE")
        try:
            dev.open()
            r.check(False, "open() hid a failed port setup")
        except OSError:
            r.check(len(FakeSerial.opened) == 1
                    and not FakeSerial.opened[0].is_open and not dev.is_open,
                    "a failed DTR/RTS setup closes the port it opened")
    finally:
        D.serial.Serial = saved


def _part_state() -> int:
    r = Report("stage-state")
    tmp = Path(tempfile.mkdtemp(prefix="acqapp_stage_"))
    real = S.config_path()
    before = real.stat().st_mtime_ns if real.is_file() else None
    try:
        check_guards(r)
        check_drivers_stop_every_axis(r)
        check_stop_all_ends_frame_run(r)
        check_mcm6101_open_releases_port(r)
        check_mcm301_open_releases_handle(r)
        check_persist_missing(r, tmp)
        check_persist_merges(r, tmp)
        check_persist_corrupt(r, tmp)
        check_load_corrupt_uses_backup(r, tmp)
        after = real.stat().st_mtime_ns if real.is_file() else None
        r.check(after == before,
                f"the operator's real calibration ({real.name}) was not written")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return r.finish()


# ═══ z (was test_stage_z.py) ════════════════════════════════════════════

CFG_NO_Z = {
    "port": "COM10", "controller": "auto",
    "axes": [{"index": 4, "name": "X", "active": True, "counts_per_um": 2.0},
             {"index": 5, "name": "Y", "active": True, "counts_per_um": 2.0}],
    "xy_pad": {"x_axis": 4, "y_axis": 5},
}
CFG_Z_PRESENT_INACTIVE = {
    **CFG_NO_Z,
    "axes": CFG_NO_Z["axes"] + [
        {"index": 6, "name": "Z / Focus", "active": False,
         "counts_per_um": 4.7254}],
    "xy_pad": {"x_axis": 4, "y_axis": 5, "z_axis": 6},
}
CFG_Z_ACTIVE = {
    **CFG_NO_Z,
    "axes": CFG_NO_Z["axes"] + [
        {"index": 6, "name": "Z / Focus", "active": True,
         "counts_per_um": 4.7254, "step_um": 20}],
    "xy_pad": {"x_axis": 4, "y_axis": 5, "z_axis": 6},
}


def _load(tmp: Path, cfg: dict) -> S.StageSettings:
    (tmp / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    return S.load_settings()


def check_gating(r: Report, tmp: Path) -> None:
    s = _load(tmp, CFG_NO_Z)
    r.check(s.z is None and s.has_z is False,
            "no z_axis pointer at all -> no Z")

    s = _load(tmp, CFG_Z_PRESENT_INACTIVE)
    r.check(s.z is None and s.has_z is False,
            "z_axis named but active:false -> still no Z (today's real "
            "stage_config, pre-2026-09-13, must not regress)")

    s = _load(tmp, CFG_Z_ACTIVE)
    r.check(s.has_z is True and s.z is not None and s.z.index == 6,
            "z_axis named AND active -> Z built from that axis's own config")
    r.check(s.z.step_um == 20.0, "Z's own fields (step_um) come through")
    r.check(s.x.index == 4 and s.y.index == 5,
            "enabling Z leaves X/Y exactly as before")


def check_pick_axis_refuses(r: Report) -> None:
    s = S.StageSettings()   # defaults: no z
    r.check(s.has_z is False, "default StageSettings has no Z")
    try:
        _pick_axis(s, "z")
        r.check(False, "_pick_axis('z') on a no-Z rig should raise")
    except StageControllerError:
        r.check(True, "_pick_axis('z') on a no-Z rig raises cleanly")


def check_mock_controller(r: Report) -> None:
    s = S.StageSettings(z=S.StageAxis(6, "Z", 4.7254))
    c = MockStageController(s)
    c.connect()
    r.check(c.has_z is True, "controller.has_z reflects settings.has_z")

    c.jog_um("z", 50.0)
    z = c.read_z_um()
    r.check(z == 50.0, f"Z jog moves Z (got {z})")
    x, y = c.read_xy_um()
    r.check((x, y) == (0.0, 0.0), "…and leaves X/Y untouched")

    # frame_rotation_deg is an X/Y camera-alignment setting; Z must ignore it.
    s2 = S.StageSettings(z=S.StageAxis(6, "Z", 4.7254), frame_rotation_deg=45.0)
    c2 = MockStageController(s2)
    c2.connect()
    c2.jog_um("z", 50.0)
    zz = c2.read_z_um()
    xx, yy = c2.read_xy_um()
    r.check(zz == 50.0 and (xx, yy) == (0.0, 0.0),
            "a 45° frame_rotation_deg does not deflect a Z jog into X/Y")

    c2.stop_all()
    r.check(c2._target["z"] == c2._pos["z"],
            "stop_all() also freezes Z's target, not just X/Y's")

    # Dropping Z from the target made every later Z read a KeyError.
    for ax in (s.x, s.y):
        ax.slope, ax.offset, ax.origin_set = 1.0, 0.0, True
    c.go_to_center()
    r.check(c._target["z"] == 50.0 and c.read_z_um() == 50.0,
            "go_to_center moves X/Y only; Z keeps its target")


def check_no_z_controller_refuses(r: Report) -> None:
    """Most rigs have no Z: every Z entry point refuses cleanly."""
    s = S.StageSettings()
    c = MockStageController(s)
    c.connect()
    try:
        c.read_z_um()
        r.check(False, "read_z_um() on a no-Z mock should raise")
    except StageControllerError:
        r.check(True, "read_z_um() on a no-Z mock raises StageControllerError")
    try:
        c.jog_um("z", 10.0)
        r.check(False, "jog_um('z', ...) on a no-Z mock should raise")
    except (StageControllerError, KeyError):
        r.check(True, "jog_um('z', ...) on a no-Z mock raises, doesn't crash "
                "silently into a None axis")


def check_real_controller_shape(r: Report) -> None:
    """Construction and has_z only; connect() would need a real port."""
    s = S.StageSettings(z=S.StageAxis(6, "Z", 4.7254))
    c = StageController(s)
    r.check(c.has_z is True, "StageController.has_z reflects settings.has_z")
    s2 = S.StageSettings()
    r.check(StageController(s2).has_z is False,
            "…and is False with no Z axis configured")


def check_poll_worker_publishes_z(r: Report) -> None:
    from acqApp.devices.stage.acquisition import StagePollWorker

    s = S.StageSettings(z=S.StageAxis(6, "Z", 4.7254))
    c = MockStageController(s)
    c.connect()
    c.jog_um("z", 12.0)
    w = StagePollWorker(c, poll_hz=4.0)
    r.check(w._has_z is True, "worker snapshots has_z at construction")

    # One iteration of the worker's _run read, without a QThread (no Qt app).
    xy = c.read_xy_um()
    pos = (*xy, c.read_z_um()) if w._has_z else xy
    r.check(len(pos) == 3, "a has_z worker's published sample carries Z, too")
    r.check(pos[2] == 12.0, "…and it's the real Z reading, not a placeholder")

    s2 = S.StageSettings()
    c2 = MockStageController(s2)
    c2.connect()
    w2 = StagePollWorker(c2, poll_hz=4.0)
    xy2 = c2.read_xy_um()
    pos2 = (*xy2, c2.read_z_um()) if w2._has_z else xy2
    r.check(len(pos2) == 2,
            "a no-Z worker's sample stays a 2-tuple (callers index [0]/[1])")


def _calibrated_axis(**over) -> S.StageAxis:
    """A Z axis as "Set Z = 0" + Calibrate… leaves it (the bare StageAxis
    used above was never calibrated)."""
    kw = dict(ref_counts=1000.0, origin_set=True, slope=17.78, offset=0.0,
              soft_min=-9000, soft_max=11000)
    kw.update(over)
    return S.StageAxis(6, "Z", 4.7254, **kw)


def check_axis_frame_stale(r: Report) -> None:
    """A hard-limit hit re-references the command origin, silently
    invalidating `slope`/`offset`; `frame_stale` is how the app notices."""
    z = _calibrated_axis()
    r.check(z.has_frame, "fixture: a calibrated axis has a frame")

    z.frame_stale = True
    r.check(not z.has_frame,
            "frame_stale alone drops has_frame, even with slope/offset/"
            "origin_set all otherwise intact")

    # Only a remeasured command map ("slope") clears it; "Set Z = 0" must not
    # un-flag a still-broken one.
    z.apply_updates({"true_center": 2000, "soft_min": -8000, "soft_max": 12000})
    r.check(z.frame_stale,
            "a center_updates()-shaped update (no 'slope' key) leaves "
            "frame_stale untouched")
    z.apply_updates({"slope": 17.9, "offset": 5.0})
    r.check(not z.frame_stale,
            "only a fresh slope/offset measurement (establish_frame's own "
            "update shape) clears it")
    r.check(z.has_frame, "…restoring has_frame")


def check_clamp_counts_refuses_when_uncalibrated(r: Report) -> None:
    """clamp_counts() never passes an unbounded target through — except on a
    never-calibrated axis, which must be jogged to declare its first zero."""
    fresh = S.StageAxis(6, "Z", 4.7254)      # never touched — origin_set=False
    r.check(fresh.clamp_counts(999_999) == 999_999,
            "a never-calibrated axis's clamp is a no-op (bootstrap jog)")

    # Calibrated but no soft limits: only a hand-edited config does this.
    tampered = S.StageAxis(6, "Z", 4.7254, ref_counts=1000.0, origin_set=True)
    try:
        tampered.clamp_counts(999_999)
        r.check(False, "a claimed-calibrated axis with no soft limits should "
                "refuse to clamp, not pass the target through unbounded")
    except ValueError:
        r.check(True, "…and it does")

    real = _calibrated_axis()
    r.check(real.clamp_counts(999_999) == real.soft_max
            and real.clamp_counts(-999_999) == real.soft_min,
            "a properly calibrated axis clamps normally either direction")


def check_mock_refuses_uncalibrated_and_stale(r: Report) -> None:
    """The mock mirrors StageController's guards: goto_fov and a routine's
    Move step rely on `move_to_um` as their only calibration check."""
    s = S.StageSettings(z=_calibrated_axis())
    c = MockStageController(s)
    c.connect()

    # X is uncalibrated.
    try:
        c.move_to_um("x", 100.0)
        r.check(False, "move_to_um on an uncalibrated axis should refuse")
    except StageControllerError:
        r.check(True, "…and it does (mirrors StageController.move_to_um)")

    # Calibrated Z, but a hard limit was observed since: everything refuses.
    s.z.frame_stale = True
    for label, call in (
            ("move_to_um", lambda: c.move_to_um("z", 100.0)),
            ("jog_um",     lambda: c.jog_um("z", 10.0)),
    ):
        try:
            call()
            r.check(False, f"{label}('z', ...) after a hard-limit hit "
                    f"should refuse")
        except StageControllerError:
            r.check(True, f"{label}('z', ...) refuses while frame_stale")

    s.z.apply_updates({"slope": 17.9, "offset": 1.0})
    c.move_to_um("z", 100.0)
    r.check(c._target["z"] == 100.0,
            "…and moves normally again once frame_stale clears")


class _FakeDevNoReframe:
    """MCM301-like: no `establish_frame` at all — `supports_reframe` is
    `hasattr(dev, 'establish_frame')`, so it must be absent, not None."""

    def __init__(self) -> None:
        self.statuses: dict[int, object] = {}
        self.moves: list[tuple[int, int]] = []

    def get_status(self, axis: int):
        return self.statuses[axis]

    def move_to_readout(self, axis: int, target_readout: int) -> None:
        self.moves.append((axis, target_readout))


class _FakeDev(_FakeDevNoReframe):
    """MCM6101-like: `establish_frame` exists, so `supports_reframe`."""

    def establish_frame(self, axis: int, span: int) -> dict:
        raise NotImplementedError("not exercised by these checks")


def check_real_controller_detects_hard_limit(r: Report) -> None:
    """A hard-limit hit used to be invisible: the poll kept only `.position`,
    the label said "Frame OK", and the next move went through a command map
    the hit had invalidated."""
    from acqApp.devices.stage.driver import AxisStatus, STATUS_REV_HWLIMIT

    z = _calibrated_axis()
    s = S.StageSettings(z=z)
    ctrl = StageController(s)
    ctrl._dev = _FakeDev()
    ctrl.backend_kind = "mcm6101"
    r.check(ctrl.supports_reframe,
            "fixture: this fake reports drift-prone, like the real MCM6101")

    ctrl._dev.statuses[6] = AxisStatus(6, 1500, 1500, 0)   # no limit bit
    ctrl.read_z_um()
    r.check(not z.frame_stale,
            "control: an ordinary read with no limit bit changes nothing")

    ctrl._dev.statuses[6] = AxisStatus(6, 1500, 1500, STATUS_REV_HWLIMIT)
    ctrl.read_z_um()
    r.check(z.frame_stale and not z.has_frame,
            "a hard-limit status bit latches frame_stale on the very next "
            "read — the same read path the 4 Hz poll worker already uses")

    # Sticky: the origin re-referenced the instant the switch was touched.
    ctrl._dev.statuses[6] = AxisStatus(6, 1490, 1490, 0)
    ctrl.read_z_um()
    r.check(z.frame_stale, "backing off the limit does not clear frame_stale")

    for label, call in (
            ("move_to_um", lambda: ctrl.move_to_um("z", 100.0)),
            ("jog_um",     lambda: ctrl.jog_um("z", 10.0)),
    ):
        try:
            call()
            r.check(False, f"{label} after an undetected-until-now limit "
                    f"hit should refuse")
        except StageControllerError:
            r.check(True, f"{label} refuses — the exact failure mode "
                    f"reported: a move that looked ordinary in the UI, "
                    f"computed through a now-wrong command map")
    r.check(ctrl._dev.moves == [],
            "…and in neither case did a command actually reach the device")

    # establish_frame()'s update shape (fresh slope/offset) clears the flag.
    z.apply_updates({"slope": 17.9, "offset": 2.0})
    ctrl.move_to_um("z", 100.0)
    r.check(len(ctrl._dev.moves) == 1,
            "re-establishing the frame restores absolute motion")


def check_limit_bit_ignored_on_non_drifting_backend(r: Report) -> None:
    """The MCM301's readout never drifts on a limit hit: no false alarm."""
    from acqApp.devices.stage.driver import AxisStatus, STATUS_FWD_HWLIMIT

    z = _calibrated_axis()
    s = S.StageSettings(z=z)
    ctrl = StageController(s)
    ctrl._dev = _FakeDevNoReframe()
    ctrl.backend_kind = "mcm301"
    r.check(not ctrl.supports_reframe,
            "fixture: this fake reports non-drifting, like the MCM301")

    ctrl._dev.statuses[6] = AxisStatus(6, 1500, 1500, STATUS_FWD_HWLIMIT)
    ctrl.read_z_um()
    r.check(not z.frame_stale,
            "a limit bit on a non-drifting backend is not mistaken for "
            "stale calibration")
    r.check(z.has_frame, "…and absolute go-to stays available")


def check_failed_save_keeps_live_frame(r: Report, tmp: Path) -> None:
    """Set home / Z = 0 applied the new origin live, then the save raised:
    the panel skipped the FOV shift, so Go to FOV landed off by the old
    position. A failed save must now change nothing."""
    from acqApp.devices.stage.driver import AxisStatus

    blocked = tmp / "blocked"
    blocked.mkdir()                     # a directory: the save's replace fails
    real = S.config_path
    S.config_path = lambda: blocked
    try:
        z = _calibrated_axis()
        s = S.StageSettings(z=z)
        ctrl = StageController(s)
        ctrl._dev = _FakeDev()
        for ax in (s.x, s.y, z):
            ctrl._dev.statuses[ax.index] = AxisStatus(ax.index, 1234, 1234, 0)
        before = [(a.ref_counts, a.soft_min, a.soft_max) for a in (s.x, s.y, z)]
        for label, call in (("set_center_here", ctrl.set_center_here),
                            ("set_z_zero_here", ctrl.set_z_zero_here)):
            try:
                call()
                r.check(False, f"fixture: {label}'s save should fail here")
            except OSError:
                pass
        after = [(a.ref_counts, a.soft_min, a.soft_max) for a in (s.x, s.y, z)]
        r.check(after == before,
                "a failed save leaves the live origins and soft limits as "
                "they were, in step with the un-shifted FOVs")
    finally:
        S.config_path = real


def check_poll_survives_blips(r: Report) -> None:
    """One failed read used to end the poll: the readout froze until the
    session restarted. A short run of failures is now ridden out."""
    from acqApp.devices.stage.acquisition import StagePollWorker

    class Flaky:
        has_z = False

        def __init__(self, script):
            self.script, self.n = list(script), 0

        def read_xy_um(self):
            self.n += 1
            ok = self.script.pop(0) if self.script else False
            if not ok:
                raise RuntimeError("no reply")
            return (1.0, 2.0)

    c = Flaky([False, False, True])
    w = StagePollWorker(c, poll_hz=500.0)
    errors: list[str] = []
    w.error.connect(errors.append)
    w._run()                            # inline: ends once the reads give up
    r.check(c.n == 3 + StagePollWorker.MAX_FAILS and len(errors) == 1,
            f"two failed reads then a good one: polling goes on; it stops "
            f"only after {StagePollWorker.MAX_FAILS} in a row ({c.n} reads, "
            f"{errors})")


def _part_z() -> int:
    r = Report("stage-z")
    real_config_path = S.config_path
    tmp = Path(tempfile.mkdtemp(prefix="acqapp_stagez_"))
    S.config_path = lambda: tmp / "config.json"
    try:
        check_gating(r, tmp)
        check_pick_axis_refuses(r)
        check_mock_controller(r)
        check_no_z_controller_refuses(r)
        check_real_controller_shape(r)
        check_poll_worker_publishes_z(r)
        check_axis_frame_stale(r)
        check_clamp_counts_refuses_when_uncalibrated(r)
        check_mock_refuses_uncalibrated_and_stale(r)
        check_real_controller_detects_hard_limit(r)
        check_limit_bit_ignored_on_non_drifting_backend(r)
        check_failed_save_keeps_live_frame(r, tmp)
        check_poll_survives_blips(r)
    finally:
        S.config_path = real_config_path
        shutil.rmtree(tmp, ignore_errors=True)
    return r.finish()


# ═══ cam-axes: stage <-> camera alignment ═══════════════════════════════

def _texture(n: int, seed: int = 1) -> np.ndarray:
    """Smooth random blobs: a stand-in for a textured sample."""
    rng = np.random.default_rng(seed)
    f = np.fft.fft2(rng.random((n, n)))
    k = np.fft.fftfreq(n)
    f *= np.exp(-(k[:, None] ** 2 + k[None, :] ** 2) / (2 * 0.03 ** 2))
    t = np.fft.ifft2(f).real
    return ((t - t.min()) / np.ptp(t) * 3000 + 200).astype(np.float32)


def _view(tex: np.ndarray, h: int, w: int, dx: float, dy: float) -> np.ndarray:
    """An h×w frame whose content has moved by (dx, dy) px."""
    y0, x0 = (tex.shape[0] - h) // 2, (tex.shape[1] - w) // 2
    oy, ox = y0 - int(round(dy)), x0 - int(round(dx))
    return tex[oy:oy + h, ox:ox + w].copy()


def check_image_shift(r: Report) -> None:
    from acqApp.devices.stage.cam_axes import MIN_PEAK, image_shift
    tex = _texture(1400)
    rng = np.random.default_rng(2)
    fixed = rng.normal(0, 40, (512, 512)).astype(np.float32)   # sensor pattern
    a = _view(tex, 512, 512, 0, 0) + fixed
    b = _view(tex, 512, 512, 37, -21) + fixed
    dx, dy, peak = image_shift(a, b)
    r.check(abs(dx - 37) < 0.6 and abs(dy + 21) < 0.6 and peak > MIN_PEAK,
            f"the content shift is found despite a fixed sensor pattern "
            f"(got {dx:.2f}, {dy:.2f}, peak {peak:.2f})")

    a = _view(tex, 1024, 1200, 0, 0)
    b = _view(tex, 1024, 1200, -90, 64)
    dx, dy, peak = image_shift(a, b)
    r.check(abs(dx + 90) < 2.5 and abs(dy - 64) < 2.5 and peak > MIN_PEAK,
            f"a big frame (block-averaged) still lands within a couple px "
            f"(got {dx:.1f}, {dy:.1f}, peak {peak:.1f})")

    noise = rng.normal(0, 1, (2, 512, 512)).astype(np.float32)
    _, _, peak = image_shift(noise[0], noise[1])
    r.check(peak < MIN_PEAK,
            f"two unrelated frames score under MIN_PEAK ({peak:.1f})")
    still = _view(tex, 512, 512, 0, 0)
    _, _, peak = image_shift(still + noise[0] * 30, still + noise[1] * 30)
    r.check(peak < MIN_PEAK,
            f"a picture that did not move scores under MIN_PEAK, not a "
            f"shift beside the masked zero lag ({peak:.1f})")


def _rot_axes(deg: float, px_per_um: float, mirror: bool):
    """CamAxes for a stage turned `deg` on screen (+Y 90° CCW of +X, or CW
    when mirrored), image y down."""
    a = np.radians(deg)
    x = (np.cos(a), -np.sin(a))
    b = a + (np.pi / 2 if not mirror else -np.pi / 2)
    y = (np.cos(b), -np.sin(b))
    return tuple(float(v) * px_per_um for v in (*x, *y))


def check_camera_jog(r: Report) -> None:
    from acqApp.devices.stage.cam_axes import camera_jog, describe, implausible
    for mirror in (False, True):
        axes = _rot_axes(30.0, 1.6, mirror)
        ax, ay, bx, by = axes
        for which, want in (("x", (-1, 0)), ("y", (0, 1))):
            sx, sy = camera_jog(which, 10.0, 0.0, axes)
            ix, iy = ax * sx + bx * sy, ay * sx + by * sy
            n = np.hypot(ix, iy)
            r.check(abs(np.hypot(sx, sy) - 10.0) < 1e-9
                    and abs(ix / n - want[0]) < 1e-9
                    and abs(iy / n - want[1]) < 1e-9,
                    f"jog {which}+ ({'mirrored' if mirror else 'plain'}) "
                    f"moves the view {'right' if which == 'x' else 'up'} "
                    f"by 10 µm of travel (image {ix:.2f}, {iy:.2f})")
    r.check(camera_jog("x", 5.0, 0.0, None) == (5.0, 0.0)
            and camera_jog("y", -5.0, 0.0, None) == (0.0, -5.0),
            "unmeasured, rotation 0: the stage's own axes, exactly")
    dx, dy = camera_jog("x", 10.0, 90.0, None)
    r.check(abs(dx) < 1e-9 and abs(dy - 10.0) < 1e-9,
            f"unmeasured: the manual rotation still applies ({dx:.3f}, {dy:.3f})")
    r.check(implausible(_rot_axes(30.0, 1.6, True)) == "",
            "a turned, mirrored stage is plausible")
    r.check(implausible((1.6, 0.0, 1.0, 0.2)) != "",
            "near-parallel X and Y are refused")
    r.check(implausible((1.6, 0.0, 0.0, 0.8)) != "",
            "X and Y at different scales are refused")
    r.check("+X -150°" in describe(_rot_axes(30.0, 2.0, False))
            and "0.5 µm/px" in describe(_rot_axes(30.0, 2.0, False)),
            f"describe names the angle and scale "
            f"({describe(_rot_axes(30.0, 2.0, False))})")


class _FakeRig:
    """A stage that arrives at once, seen by a camera through `axes`."""

    def __init__(self, axes, binning: int = 1):
        self.axes, self.binning = axes, binning
        self.pos = [120.0, -40.0]
        self.calls: list[tuple] = []
        self.tex = _texture(1400, seed=3)

    def jog_um(self, which, d):
        self.calls.append(("jog_um", which, d))
        self.pos["xy".index(which)] += d

    def is_moving(self):
        return False

    def read_xy_um(self):
        return tuple(self.pos)

    def stop_all(self):
        self.calls.append(("stop_all",))

    def grab(self):
        ax, ay, bx, by = self.axes
        x, y = self.pos
        return _view(self.tex, 600, 700, (ax * x + bx * y) / self.binning,
                     (ay * x + by * y) / self.binning)


def _run(rig: _FakeRig, step: float = 40.0):
    from acqApp.devices.stage.axes_measure import AxesMeasurement
    out: dict = {}
    m = AxesMeasurement(rig, rig.grab, step, rig.binning)
    m._GRACE_S = 0.0
    m.finished.connect(lambda a: out.setdefault("axes", a))
    m.failed.connect(lambda s: out.setdefault("failed", s))
    m.start()
    return m, out


def check_measurement(r: Report) -> None:
    true = _rot_axes(-20.0, 1.3, mirror=True)
    rig = _FakeRig(true, binning=2)
    start = tuple(rig.pos)
    m, out = _run(rig)
    for _ in range(60):
        if not m.running:
            break
        m._tick()
    got = out.get("axes")
    err = (max(abs(g - t) for g, t in zip(got, true)) / 1.3) if got else None
    r.check(got is not None and err < 0.03,
            f"measures a turned, mirrored, binned camera to <3 % "
            f"({out.get('failed') or err})")
    r.check(tuple(rig.pos) == start, "the stage ends where it started")
    r.check([c[1:] for c in rig.calls if c[0] == "jog_um"]
            == [("x", 40.0), ("x", -40.0), ("y", 40.0), ("y", -40.0)],
            f"one step each way, X then Y ({rig.calls})")

    class Blank(_FakeRig):          # only shot noise, fresh every frame
        rng = np.random.default_rng(4)

        def grab(self):
            return (500 + self.rng.normal(0, 5, (600, 700))).astype(np.float32)
    flat = Blank(true)
    m, out = _run(flat)
    for _ in range(60):
        if not m.running:
            break
        m._tick()
    r.check("axes" not in out and "No clear image shift" in out.get("failed", ""),
            f"an untextured field fails, not a made-up answer ({out})")


def check_measurement_cancel(r: Report) -> None:
    rig = _FakeRig(_rot_axes(0.0, 1.0, False))
    m, out = _run(rig)
    for _ in range(4):
        m._tick()
    n_jogs = sum(c[0] == "jog_um" for c in rig.calls)
    m.cancel()
    r.check(not m.running and "Cancelled" in out.get("failed", "")
            and ("stop_all",) in rig.calls,
            f"cancel (Esc) stops the stage and reports ({out})")
    r.check(sum(c[0] == "jog_um" for c in rig.calls) == n_jogs
            and "from where it started" in out.get("failed", ""),
            "…and moves nothing more: it only says where the stage is")

    class Dead(_FakeRig):
        def is_moving(self):
            raise RuntimeError("serial link gone")
    dead = Dead(rig.axes)
    m, out = _run(dead)
    try:
        m._tick()
        r.check(True, "a dead link does not escape the timer slot")
    except Exception as e:                           # noqa: BLE001
        r.check(False, f"{type(e).__name__} escaped: {e}")
    r.check("serial link gone" in out.get("failed", "") and not m.running,
            f"…it fails the run with the cause ({out})")


def check_mock_jog_xy(r: Report) -> None:
    c = MockStageController(S.StageSettings())
    c.connect()
    c.jog_xy_um(30.0, -20.0)
    c.read_xy_um()          # arrive: a jog is relative to where it is now
    c.jog_um("y", 5.0)
    pos = c.read_xy_um()
    r.check(pos == (30.0, -15.0),
            f"jog_xy_um and a raw jog_um land in the stage's own axes ({pos})")


def _part_cam_axes() -> int:
    from _harness import qt_app
    r = Report("stage-cam-axes")
    app = qt_app()  # noqa: F841 — QTimer needs it
    check_image_shift(r)
    check_camera_jog(r)
    check_measurement(r)
    check_measurement_cancel(r)
    check_mock_jog_xy(r)
    check_mini_readout_view_axes(r)
    return r.finish()


def check_mini_readout_view_axes(r: Report) -> None:
    """(de) sweep fix: the sidebar's "+X n°" is where the VIEW heads, as the
    Measure… readout says, not the way the picture slides (it said 180° off)."""
    from types import SimpleNamespace

    from acqApp.adapters.stage import StageModule
    from acqApp.devices.stage.cam_axes import describe

    m = StageModule.__new__(StageModule)
    m.controller = object()
    axes = (2.0, 0.0, 0.0, 2.0)          # stage +X slides the picture right
    m.panel = SimpleNamespace(settings=S.StageSettings(), cam_axes=axes)
    _home, turn = m._mini_text()
    r.check("+X 180°" in turn and "+X 180°" in describe(axes),
            f"the sidebar gives the view's direction, as Measure… does "
            f"({turn!r} vs {describe(axes)!r})")


# ═══ window: the map's view around home (0,0); motion stays free ═════════

def _homed_axis(index: int, name: str) -> S.StageAxis:
    """X or Y as "Set home here" leaves it: origin at 5000 counts, ±½ inch."""
    ax = S.StageAxis(index, name, 2.0, slope=1.0, offset=0.0)
    ax.apply_updates(ax.center_updates(5000))
    return ax


def _narrow(ax: S.StageAxis, um: float) -> None:
    """Soft limits at ±`um` of home, as a hand-edited config might have."""
    ax.soft_min, ax.soft_max = sorted((ax.um_to_counts(-um),
                                       ax.um_to_counts(um)))


def check_window_limits(r: Report) -> None:
    """The window is the map's view around home, never a limit on motion."""
    ax = _homed_axis(4, "X")
    full = ax.soft_limits_um()
    r.check(full[1] > 12000,
            f"home set: motion keeps the ±½-inch soft limits ({full})")
    r.check(ax.window_limits_um() == (-3500.0, 3500.0),
            "…and the window range is ±3.5 mm of home, for the map")
    r.check(ax.clamp_counts(ax.um_to_counts(1000.0)) == ax.um_to_counts(1000.0),
            "a 1000 µm target is not clamped to the window")
    bare = S.StageAxis(4, "X", 2.0)
    r.check(bare.window_limits_um() is None,
            "no home yet: no window (nothing to centre it on)")


def check_window_jog_never_jumps(r: Report) -> None:
    s = S.StageSettings()
    c = MockStageController(s)
    c.connect()
    c.set_center_here()
    for _ in range(8):
        c.jog_um("x", 500.0)
        c.read_xy_um(), c.read_xy_um()       # the mock eases 300 µm per read
    r.check(c.read_xy_um()[0] == 4000.0,
            f"jogs go past the ±3.5 mm window ({c.read_xy_um()[0]})")
    _narrow(s.x, 350.0)
    _narrow(s.y, 350.0)
    for label, call in (("jog", lambda: c.jog_um("x", -50.0)),
                        ("diagonal", lambda: c.jog_xy_um(0.0, 10.0) or
                         c.jog_xy_um(-50.0, 10.0))):
        before = dict(c._target)
        try:
            call()
            r.check(False, f"outside the soft limits, a 50 µm {label} must "
                           f"refuse rather than jump 250 µm to their edge")
        except StageControllerError as e:
            r.check("outside its soft limits" in str(e),
                    f"outside the soft limits, a {label} that would jump to "
                    f"the edge refuses ({e})")
        if label == "diagonal":
            r.check(c._target["x"] == before["x"],
                    "…and the diagonal moved neither axis (Y alone was fine)")

    from acqApp.devices.stage.driver import AxisStatus
    rs = S.StageSettings(x=_homed_axis(4, "X"), y=_homed_axis(5, "Y"))
    _narrow(rs.x, 350.0)
    _narrow(rs.y, 350.0)
    ctrl = StageController(rs)
    ctrl._dev = _FakeDev()
    ctrl._dev.statuses[4] = AxisStatus(4, 5000 + 2000, 0, 0)   # +1000 µm
    ctrl._dev.statuses[5] = AxisStatus(5, 5000, 0, 0)
    try:
        ctrl.jog_xy_um(-50.0, 20.0)
        r.check(False, "real controller: the jump must refuse")
    except StageControllerError:
        r.check(ctrl._dev.moves == [],
                "real controller: refused before EITHER axis was commanded")
    ctrl.jog_xy_um(0.0, 20.0)
    r.check(ctrl._dev.moves == [(5, 5040)],
            f"…an ordinary jog inside the limits goes through ({ctrl._dev.moves})")


def _part_window() -> int:
    r = Report("stage-window")
    check_window_limits(r)
    check_window_jog_never_jumps(r)
    return r.finish()


PARTS = {
    "state": _part_state,
    "z": _part_z,
    "cam-axes": _part_cam_axes,
    "window": _part_window,
}


if __name__ == "__main__":
    sys.exit(run_parts(PARTS))
