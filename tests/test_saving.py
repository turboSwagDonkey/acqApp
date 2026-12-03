"""Saving: paths and naming, the session-folder writer (TIFF, AVI, CSV, JSON).

  acqApp\\.venv\\Scripts\\python.exe acqApp\\tests\\test_saving.py [-q] [--part NAME]
"""
from __future__ import annotations

import csv
import json
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import numpy as np
import tifffile
from _harness import Report, run_parts
from acqApp.acq.writer import (AviFileWriter, LongCsvWriter, SessionWriter,
                               TiffFileWriter)
from acqApp.saving import SaveConfig, benchmark_drive, sanitize


# ═══ paths (was test_save_paths.py) ═════════════════════════════════════

WHEN = datetime(2026, 8, 12, 14, 30, 5)


def check_stem(r: Report) -> None:
    """Token substitution and sanitisation of operator free text."""
    cfg = SaveConfig(mouse_id="m17")
    r.check(cfg.stem(WHEN) == "m17_20260812_143005",
            f"the default template: mouse ID, date, time "
            f"(got {cfg.stem(WHEN)!r})")
    custom = SaveConfig(mouse_id="m17", template="{date}_{mouse_id}")
    r.check(custom.stem(WHEN) == "20260812_m17",
            f"a custom template is followed (got {custom.stem(WHEN)!r})")
    tidy = SaveConfig(mouse_id="m17", template="{mouse_id}__{project}")
    r.check(tidy.stem(WHEN) == "m17_{project}",
            f"an unknown token is left as typed, doubled _ tidied "
            f"(got {tidy.stem(WHEN)!r})")
    r.check(SaveConfig().stem(WHEN) == "mouse_id_20260812_143005",
            f"no mouse ID still names the file (got {SaveConfig().stem(WHEN)!r})")

    # A separator would create a directory, or escape the save folder.
    bad = SaveConfig(mouse_id=r"m17/../x")
    r.check("/" not in bad.stem(WHEN) and "\\" not in bad.stem(WHEN),
            f"path separators sanitised out of the mouse ID "
            f"(got {bad.stem(WHEN)!r})")
    r.check(sanitize("") == "session" and sanitize("  ..  ") == "session",
            "empty/degenerate names fall back rather than producing ''")

    r.check(cfg.stem(WHEN) == cfg.stem(WHEN, fov=""),
            "no FOV is a no-op — today's plain stem, unchanged")
    r.check(cfg.stem(WHEN, fov="window1") == "m17_20260812_143005_window1",
            f"a FOV name is appended after the stem "
            f"(got {cfg.stem(WHEN, fov='window1')!r})")
    r.check("/" not in cfg.stem(WHEN, fov="a/b")
            and cfg.stem(WHEN, fov="a/b").endswith("_a_b"),
            f"the FOV name is sanitised too (got {cfg.stem(WHEN, fov='a/b')!r})")

    # FOV<name>_T<n>, but a FOV named "fov…" must not read "FOVfov1".
    for fov, want in (("1", "FOV1_T2"), ("fov1", "fov1_T2"),
                      ("FOV3", "FOV3_T2"), ("custom", "FOVcustom_T2")):
        got = cfg.resolve_routine_dir(fov, 2, WHEN).name
        r.check(got == want, f"routine stem for FOV {fov!r} (got {got!r})")

    p = SaveConfig(mouse_id="m17").routine_base(WHEN)
    r.check(p.name == "20260812" and p.parent.name == "m17"
            and p.parent.parent == SaveConfig(mouse_id="m17").resolved_folder(),
            f"a routine saves under <folder>/<mouse>/<date> (got {p})")


def check_unique(r: Report, tmp: Path) -> None:
    """resolve_dir(unique=True) must never name a folder that already exists."""
    cfg = SaveConfig(folder=str(tmp / "u"), mouse_id="m17")
    stem = cfg.stem(WHEN)
    first = cfg.resolve_dir(WHEN, unique=True)
    r.check(first.name == stem, "first recording keeps the stem")
    first.mkdir(parents=True)
    (first / "m17_data.csv").write_text("first recording")
    second = cfg.resolve_dir(WHEN, unique=True)
    r.check(second.name == f"{stem}_001" and not second.exists(),
            f"second resolves to a free folder ({second.name})")
    second.mkdir()
    third = cfg.resolve_dir(WHEN, unique=True)
    r.check(third.name == f"{stem}_002", f"numbering continues ({third.name})")
    r.check((first / "m17_data.csv").read_text() == "first recording",
            "the original was never touched")
    # The preview and the metadata rely on this staying deterministic.
    r.check(cfg.resolve_dir(WHEN) == first, "unique=False is unchanged")
    r.check(not any(hasattr(cfg, a) for a in
                    ("resolve", "orca_format", "project")),
            "no .h5 path, format or project: the camera owns its format")


def check_benchmark_drive(r: Report, tmp: Path) -> None:
    """The Save panel's drive scan trusts this for a real number."""
    mbps = benchmark_drive(str(tmp), 2 << 20)      # 2 MB — fast, not realistic
    r.check(mbps is not None and mbps > 0,
            f"a writable folder returns a positive rate (got {mbps!r})")

    leftover = list(tmp.glob(".acqapp_drive_speedtest*"))
    r.check(not leftover, f"the test file is cleaned up (found {leftover})")

    missing = benchmark_drive(str(tmp / "does_not_exist_at_all"), 2 << 20)
    r.check(missing is None,
            f"an unwritable/missing path returns None, not a crash (got {missing!r})")


def check_renumber(r: Report, tmp: Path) -> None:
    """Renumbering a closed trial in each save layout; an open file refuses
    and changes nothing."""
    from acqApp.saving.config import rename_trial

    # split folder
    base = tmp / "split"
    d = base / "FOV2_T19"
    d.mkdir(parents=True)
    for suffix in ("_voltage_cam.dcimg", "_data.csv", "_settings.json"):
        (d / f"FOV2_T19{suffix}").write_text("x")
    (d / "fov.json").write_text("{}")
    new = rename_trial(d, "FOV2_T20")
    names = sorted(p.name for p in new.iterdir())
    r.check(new == base / "FOV2_T20" and not d.exists(),
            f"split: the folder is renumbered ({new.name})")
    r.check(names == ["FOV2_T20_data.csv", "FOV2_T20_settings.json",
                      "FOV2_T20_voltage_cam.dcimg", "fov.json"],
            f"…and every file named after it ({names})")

    # .h5 in its own folder, target taken
    base = tmp / "sub"
    (base / "FOV2_T20").mkdir(parents=True)
    d = base / "FOV2_T19"
    d.mkdir()
    (d / "FOV2_T19.h5").write_text("x")
    new = rename_trial(d / "FOV2_T19.h5", "FOV2_T20")
    r.check(new == base / "FOV2_T20_001" / "FOV2_T20_001.h5" and new.exists(),
            f"subfolder .h5: a taken name gets the next free one ({new})")

    # flat .h5 with its sidecar; a neighbour sharing the prefix is untouched
    base = tmp / "flat"
    base.mkdir()
    (base / "FOV2_T19.h5").write_text("x")
    (base / "FOV2_T19.fov.json").write_text("{}")
    (base / "FOV2_T190.h5").write_text("x")
    new = rename_trial(base / "FOV2_T19.h5", "FOV2_T20")
    r.check(sorted(p.name for p in base.iterdir())
            == ["FOV2_T190.h5", "FOV2_T20.fov.json", "FOV2_T20.h5"],
            f"flat .h5: file and sidecar renumbered, T190 untouched "
            f"({sorted(p.name for p in base.iterdir())})")

    # an open file (the camera still holding its .dcimg)
    d = tmp / "busy" / "FOV2_T19"
    d.mkdir(parents=True)
    held = open(d / "FOV2_T19_voltage_cam.dcimg", "w")
    try:
        try:
            rename_trial(d, "FOV2_T20")
            refused = False
        except OSError:
            refused = True
        r.check(refused and d.exists() and not (d.parent / "FOV2_T20").exists(),
                "a folder with a file still open refuses, unchanged")
    finally:
        held.close()
    r.check(rename_trial(d, "FOV2_T20").exists(), "…and succeeds once it's closed")


def _part_paths() -> int:
    r = Report("save-paths")
    tmp = Path(tempfile.mkdtemp(prefix="acqapp_savepaths_"))
    try:
        check_stem(r)
        check_unique(r, tmp)
        check_benchmark_drive(r, tmp)
        check_renumber(r, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return r.finish()


# ═══ split (was test_split_writer.py) ═══════════════════════════════════

def check_tiff_roundtrip(r: Report, tmp: Path) -> None:
    frames = [np.full((16, 16), i, dtype=np.uint16) for i in range(4)]
    p = tmp / "cam.tiff"
    w = TiffFileWriter(p)
    for i, f in enumerate(frames):
        w.write(i * 0.1, f)
    w.close()

    data = tifffile.imread(p)
    r.check(data.shape == (4, 16, 16), f"all frames present ({data.shape})")
    ok = all(np.array_equal(data[i], frames[i]) for i in range(4))
    r.check(ok, "every frame reads back byte-identical")

    ts_path = tmp / "cam_timestamps.csv"
    with open(ts_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    r.check([row["frame"] for row in rows] == ["0", "1", "2", "3"],
            "one timestamp row per frame, in order")
    r.check(abs(float(rows[2]["timestamp"]) - 0.2) < 1e-9,
            "timestamps match what was written")


def check_csv_routine_step(r: Report, tmp: Path) -> None:
    """Every stream's row inside an open step is tagged; rows outside read ""
    (the control against tagging being always on)."""
    p = tmp / "data.csv"
    w = LongCsvWriter(p)
    w.write("wheel", 0.0, 1.5)                 # before any step: untagged
    w.write("routine", 1.0, 1.0)                # entering step 0 (encoded +1)
    w.write("wheel", 2.0, 1.6)
    w.write("puffer", 2.5, 0.1)
    w.write("routine", 3.0, -1.0)               # leaving step 0 (encoded -1)
    w.write("wheel", 4.0, 1.7)                  # after: untagged again
    w.close()

    with open(p, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    r.check([row["stream"] for row in rows]
            == ["wheel", "routine", "wheel", "puffer", "routine", "wheel"],
            "rows in write order, long format")
    r.check(rows[0]["routine_step"] == "",
            "a sample before any step is untagged")
    r.check(rows[2]["routine_step"] == "0" and rows[3]["routine_step"] == "0",
            "wheel and puffer rows inside the open step both get step 0")
    r.check(rows[4]["routine_step"] == "0",
            "the routine stream's own closing row is tagged too")
    r.check(rows[5]["routine_step"] == "",
            "a sample after the step closes goes back to untagged")


def check_split_writer_routes(r: Report, tmp: Path) -> None:
    """Image streams -> their own TIFF; scalars -> the one shared CSV;
    metadata (incl. a nested dict, like routine_protocol) -> JSON."""
    session = tmp / "sess_001"
    w = SessionWriter()
    meta = {"subject": "m1", "emulated": True,
            "routine_protocol": {"name": "r1", "steps": [{"label": "a"}]}}
    w.open(session, meta)

    frame = np.full((8, 8), 42, dtype=np.uint16)
    w.write("voltage_cam", 0.0, frame)
    w.write("wheel", 0.0, 1.5)
    w.write("puffer", 0.1, 0.05)
    w.update_metadata({"cam_dropped_frames": 0})
    w.close()

    tiff_path = session / "sess_001_voltage_cam.tiff"
    r.check(tiff_path.is_file(), "the image stream got its own TIFF")
    # tifffile squeezes a single page to 2-D; [0] would index the wrong axis.
    got = tifffile.imread(tiff_path).reshape(frame.shape)
    r.check(np.array_equal(got, frame), "…with the right frame data")

    csv_path = session / "sess_001_data.csv"
    with open(csv_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    r.check({row["stream"] for row in rows} == {"wheel", "puffer"},
            "scalar streams share the one CSV, not the TIFF")

    json_path = session / "sess_001_settings.json"
    with open(json_path, encoding="utf-8") as f:
        saved = json.load(f)
    r.check(saved.get("subject") == "m1" and saved.get("emulated") is True,
            "flat metadata round-trips with native JSON types")
    r.check(saved.get("routine_protocol") == meta["routine_protocol"],
            "nested metadata (the routine protocol) stays a real object, "
            "not a stringified blob")
    r.check(saved.get("cam_dropped_frames") == 0,
            "update_metadata() after close is reflected in the final JSON")


def check_avi_stream(r: Report, tmp: Path) -> None:
    """A stream asked for as AVI (the pupil camera) is one, readable by
    Pupil review's reader and by OpenCV; it rolls into parts before 2 GB."""
    import cv2
    from acqApp.devices.pupil_cam.avi import AviReader
    from acqApp.devices.pupil_cam.clip import open_clip
    session = tmp / "sess_avi"
    w = SessionWriter({"pupil_cam": "avi"})
    w.open(session, {})
    frames = [np.random.default_rng(i).integers(0, 255, (61, 97), dtype=np.uint8)
              for i in range(5)]
    for i, f in enumerate(frames):
        w.write("pupil_cam", i / 20.0, f)
        w.write("voltage_cam", i / 20.0, f.astype(np.uint16))
    w.close()
    avi = session / "sess_avi_pupil_cam.avi"
    r.check(avi.is_file() and (session / "sess_avi_voltage_cam.tiff").is_file(),
            "pupil -> .avi, the other image stream still -> .tiff")
    rd = AviReader(avi)
    r.check(len(rd) == 5 and abs(rd.hz - 20.0) < 0.1
            and all(np.array_equal(rd.luma(i), f) for i, f in enumerate(frames)),
            f"frames and rate round-trip exactly ({rd.describe()})")
    cap = cv2.VideoCapture(str(avi))
    ok, img = cap.read()
    r.check(ok and img.shape[:2] == (61, 97)
            and int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) == 5,
            "a standard player (OpenCV/ffmpeg) opens it")
    cap.release()
    with open(session / "sess_avi_pupil_cam_timestamps.csv", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    r.check([float(x["timestamp"]) for x in rows] == [i / 20.0 for i in range(5)],
            "per-frame timestamps beside it")

    old = AviFileWriter.SEGMENT_BYTES
    AviFileWriter.SEGMENT_BYTES = 20_000
    try:
        w = SessionWriter({"pupil_cam": "avi"})
        w.open(tmp / "sess_parts", {})
        for i, f in enumerate(frames):
            w.write("pupil_cam", i / 20.0, f)
        w.close()
    finally:
        AviFileWriter.SEGMENT_BYTES = old
    parts = sorted(p.name for p in (tmp / "sess_parts").glob("*.avi"))
    clip = open_clip(tmp / "sess_parts" / "sess_parts_pupil_cam.avi")
    r.check(len(parts) > 1 and len(clip) == 5
            and np.array_equal(clip.luma(4), frames[4]),
            f"a long recording rolls into parts that read as one clip ({parts})")


def check_refuses_existing_folder(r: Report, tmp: Path) -> None:
    """A session is animal time with no undo: never write into an old one."""
    session = tmp / "sess_002"
    session.mkdir()
    w = SessionWriter()
    try:
        w.open(session, {})
        r.check(False, "opening an existing session folder should raise")
    except FileExistsError:
        r.check(True, "opening an existing session folder raises")


def check_close_survives_a_failing_stream(r: Report, tmp: Path) -> None:
    """One stream failing to close (disk full) must not leave the others
    open and unfinalised."""
    w = SessionWriter()
    w.open(tmp / "sess_close", {})
    w.write("voltage_cam", 0.0, np.zeros((4, 4), np.uint16))
    w.write("wheel", 0.0, 1.0)
    bad = w._tiffs["voltage_cam"]
    real_close = bad.close

    def failing_close():
        real_close()
        raise OSError(28, "No space left on device")
    bad.close = failing_close
    try:
        w.close()
        raised = False
    except OSError:
        raised = True
    csv_file = tmp / "sess_close" / "sess_close_data.csv"
    r.check(raised, "the failure is still raised")
    r.check(w._csv is None and not w._tiffs and w._dir is None,
            "…after every stream was closed and the writer reset")
    r.check(csv_file.read_text(encoding="utf-8").count("\n") == 2,
            "the CSV beside the failing stream was flushed and closed")


def _part_split() -> int:
    r = Report("split-writer")
    tmp = Path(tempfile.mkdtemp(prefix="acqapp_splitwriter_"))
    try:
        check_tiff_roundtrip(r, tmp)
        check_csv_routine_step(r, tmp)
        check_split_writer_routes(r, tmp)
        check_avi_stream(r, tmp)
        check_refuses_existing_folder(r, tmp)
        check_close_survives_a_failing_stream(r, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return r.finish()


# ═══ bpod (saving/bpod_match.py) ════════════════════════════════════════

def _session(n: int, seed: int = 3) -> np.ndarray:
    """Bpod trigger times with this task's outcome-dependent trial lengths
    (hit 6.7-10.2, CR 7.1, FA 9.2-13.2, miss 14.1 s) plus overhead."""
    rng = np.random.default_rng(seed)
    kind = rng.choice(4, n)
    dur = np.where(kind == 0, rng.uniform(6.7, 10.2, n),
          np.where(kind == 1, 7.1,
          np.where(kind == 2, rng.uniform(9.2, 13.2, n), 14.1)))
    return 100.0 + np.concatenate([[0.0], np.cumsum(dur[:-1] + 0.3)])


def _bpod_fixture(root: Path, bpod: np.ndarray, cam: np.ndarray):
    """The routine numbered its edges T1..T<n>; Bpod's own numbering differs.
    -> (trial folder, edge log, Bpod session file)."""
    from scipy.io import savemat
    base = root / "m1" / "20260930"
    base.mkdir(parents=True)
    edges = base / "routine_edges_test.csv"
    lines = ["edge,session_s,wall_time,fov,trial,path"]
    for j, t in enumerate(cam):
        d = base / f"FOV2_T{j + 1}"
        d.mkdir()
        (d / f"FOV2_T{j + 1}_voltage_cam.dcimg").write_text(str(j))
        lines.append(f"{j + 1},{t:.4f},x,2,{j + 1},{d}")
    edges.write_text("\n".join(lines) + "\n", encoding="utf-8")
    trials = np.empty(len(bpod), dtype=object)
    for i in range(len(bpod)):
        trials[i] = {"States": {"CamTrigger": np.array([0.0002, 0.0102])}}
    mat = root / "session.mat"
    savemat(str(mat), {"SessionData": {"TrialStartTimestamp": bpod - 0.0002,
                                       "RawEvents": {"Trial": trials}}})
    return base, edges, mat


def check_bpod_match(r: Report, tmp: Path) -> None:
    from acqApp.saving import bpod_match as BM

    bpod = _session(40)
    missed = {0, 18}                           # Bpod trials 1 and 19
    kept = [i for i in range(40) if i not in missed]
    rng = np.random.default_rng(1)
    cam = (bpod[kept] - 97.0) * (1 + 40e-6) + rng.normal(0, 0.02, len(kept))
    m = BM.match(cam, bpod)
    r.check(not m.problem and len(m.pairs) == len(kept),
            f"every camera edge matches a Bpod trial ({len(m.pairs)}/"
            f"{len(kept)}, {m.problem!r})")
    r.check(all(m.pairs[j] == i for j, i in enumerate(kept)),
            "…the right one, although trial 1 itself was missed")
    r.check(abs(m.drift_ppm + 40) < 15,
            f"…with the clock drift recovered ({m.drift_ppm:+.0f} ppm)")

    steady = 100.0 + 7.0 * np.arange(20)
    m2 = BM.match(steady[1:] - 50.0, steady)
    r.check(bool(m2.problem),
            f"control: identical trial lengths with trial 1 missed can't be "
            f"aligned, and it refuses ({m2.problem!r})")
    m3 = BM.match(np.append(cam, cam[-1] + 3.0), bpod)
    r.check("match no Bpod" in m3.problem,
            f"an edge the stim rig never sent is refused ({m3.problem!r})")

    base, edges, mat = _bpod_fixture(tmp / "bpod", bpod, cam)
    got = BM.load_bpod_triggers(mat)
    r.check(np.allclose(got, bpod),
            "Bpod's session file reads back as trial start + CamTrigger onset")

    before = sorted(p.name for p in base.iterdir())
    r.check(BM.main([str(edges), str(mat)]) == 0
            and sorted(p.name for p in base.iterdir()) == before,
            "a dry run changes nothing")
    r.check(BM.main([str(edges), str(mat), "--apply"]) == 0,
            "--apply runs")
    names = {p.name for p in base.iterdir() if p.is_dir()}
    want = ({f"FOV2_T{i + 1}" for i in kept}
            | {"FOV2_T1_VOID", "FOV2_T19_VOID"})
    r.check(names == want, f"folders carry Bpod's trial numbers, missed ones "
                           f"VOID ({sorted(names - want)} / "
                           f"{sorted(want - names)})")
    inner = (base / "FOV2_T20" / "FOV2_T20_voltage_cam.dcimg")
    r.check(inner.exists() and inner.read_text() == "17",
            "…the data moved with its folder (Bpod 20 = the 18th edge)")
    r.check(json.loads((base / "FOV2_T19_VOID" / "void.json").read_text())
            ["bpod_trial"] == 19, "…and each VOID says which trial it was")
    with open(base / "renumber_log.csv", encoding="utf-8") as fh:
        log = list(csv.reader(fh))
    r.check(len(log) == 1 + 38 + 2,
            f"every change is logged for undoing ({len(log) - 1} rows)")


def check_bpod_revisited_state(r: Report, tmp: Path) -> None:
    """A CamTrigger state entered twice in a trial reads as a 2x2 array; its
    first entry is the onset, not an error."""
    from scipy.io import savemat
    from acqApp.saving import bpod_match as BM

    trials = np.empty(2, dtype=object)
    trials[0] = {"States": {"CamTrigger": np.array([[0.5, 0.6], [3.0, 3.1]])}}
    trials[1] = {"States": {"CamTrigger": np.array([0.25, 0.35])}}
    mat = tmp / "revisit.mat"
    savemat(str(mat), {"SessionData": {"TrialStartTimestamp":
                                       np.array([10.0, 20.0]),
                                       "RawEvents": {"Trial": trials}}})
    try:
        got = BM.load_bpod_triggers(mat)
    except Exception as e:                              # noqa: BLE001
        got = e
    r.check(isinstance(got, np.ndarray) and np.allclose(got, [10.5, 20.25]),
            f"a revisited CamTrigger state uses its first onset ({got!r})")


def check_bpod_rollback(r: Report, tmp: Path) -> None:
    """A file open part-way through Apply: the moved folders go back."""
    from acqApp.saving import bpod_match as BM

    bpod = _session(12)
    cam = bpod[1:] - 50.0                           # trial 1 missed
    base, edges, mat = _bpod_fixture(tmp / "rollback", bpod, cam)
    _lines, pl = BM.check(edges, mat)
    before = sorted(p.name for p in base.iterdir())
    held = open(base / "FOV2_T6" / "FOV2_T6_voltage_cam.dcimg")
    try:
        try:
            BM.apply(pl, base)
            err = ""
        except BM.ApplyError as e:
            err = str(e)
    finally:
        held.close()
    r.check("nothing was changed" in err and
            sorted(p.name for p in base.iterdir()) == before,
            f"an open file stops Apply with every folder put back ({err!r})")

    # A put-back that fails too: the message used to say nothing changed.
    real, calls = BM._rename, []

    def flaky(path, stem):
        calls.append(stem)
        if len(calls) == 1:
            return real(path, stem)
        raise PermissionError("held")
    BM._rename = flaky
    try:
        try:
            BM.apply(pl, base)
            err = ""
        except BM.ApplyError as e:
            err = str(e)
    finally:
        BM._rename = real
    r.check("could not put back" in err and "nothing was changed" not in err,
            f"a failed put-back names the folder left mid-rename ({err!r})")


def check_scan_idle_while_recording(r: Report, tmp: Path) -> None:
    """Scan drives writes 1 GiB per drive on the GUI thread, the recording's
    own included: not while a recording runs. Also: the FOV the stage is at
    names the file, with no box to tick; Advanced starts folded."""
    from acqApp.saving import SavePanel

    panel = SavePanel(SaveConfig(folder=str(tmp / "scan"), mouse_id="m1"))
    adv = panel._cmb_drive.parentWidget()
    r.check(adv.isCheckable() and not adv.isChecked()
            and adv.isAncestorOf(panel._ed_template)
            and adv.isAncestorOf(panel._btn_scan),
            "drive, scan and template live in Advanced, folded at start")
    adv.setChecked(True)
    r.check(not panel._lbl_scan.isVisibleTo(adv),
            "…and unfolding it doesn't show an empty scan line")
    r.check(panel._btn_scan.isEnabled(), "Scan drives is available when idle")
    panel.set_recording_active(True)
    r.check(not panel._btn_scan.isEnabled(), "...and off while recording")
    panel.set_recording_active(False)
    r.check(panel._btn_scan.isEnabled(), "...and back when it stops")

    panel.set_active_fov("FOV3")
    shown = panel._lbl_preview.text().replace("​", "")   # wrap points
    r.check(panel.resolve_dir().name.endswith("_FOV3")
            and shown.endswith("_FOV3"),
            f"at a saved FOV the next file ends in its name ({shown})")
    panel.set_active_fov("")
    r.check(not panel.resolve_dir().name.endswith("_FOV3"),
            "…and off it, it doesn't")


def check_bpod_dialog(r: Report, tmp: Path) -> None:
    """The Save tab's button: Check shows the plan and enables Apply; any
    edit disables it again; Apply is refused while recording."""
    from PyQt6.QtWidgets import QMessageBox

    from acqApp.saving import bpod_dialog as BD

    bpod = _session(12)
    cam = bpod[1:] - 50.0
    root = tmp / "dialog"
    cfg = SaveConfig(folder=str(root), mouse_id="m1")
    today = cfg.routine_base(datetime.now())
    base, edges, mat = _bpod_fixture(root, bpod, cam)
    if not today.exists():
        base.rename(today)
    edges = today / edges.name
    lines = edges.read_text(encoding="utf-8").replace(str(base), str(today))
    edges.write_text(lines, encoding="utf-8")
    r.check(BD.newest_edge_log(cfg) == edges,
            "the dialog finds today's edge log by itself")

    recording = {"on": True}
    saved = []
    dlg = BD.BpodMatchDialog(cfg, lambda: recording["on"],
                             lambda: saved.append(cfg.bpod_folder))
    r.check(dlg._ed_edges.text() == str(edges), "…and fills it in")
    dlg._ed_bpod.setText(str(mat))
    r.check(not dlg._btn_apply.isEnabled(), "Apply starts disabled")
    dlg._check()
    r.check(dlg._btn_apply.isEnabled() and "void    trial 1" in
            dlg._report.toPlainText(), "Check shows the plan, then allows Apply")
    dlg._spn_first.setValue(2)
    r.check(not dlg._btn_apply.isEnabled(), "any edit makes the plan stale")
    dlg._spn_first.setValue(1)
    dlg._check()

    warned, asked = [], []
    QMessageBox.warning = staticmethod(lambda *a, **k: warned.append(a))
    QMessageBox.question = staticmethod(
        lambda *a, **k: (asked.append(a), QMessageBox.StandardButton.Yes)[1])
    before = sorted(p.name for p in today.iterdir())
    dlg._apply()
    r.check(warned and not asked and
            sorted(p.name for p in today.iterdir()) == before,
            "Apply is refused while recording, and changes nothing")
    recording["on"] = False
    dlg._apply()
    names = {p.name for p in today.iterdir() if p.is_dir()}
    r.check(asked and "FOV2_T1_VOID" in names and "FOV2_T12" in names
            and "FOV2_T1" not in names,
            f"after confirming, folders take Bpod's numbers ({sorted(names)[:4]}…)")
    r.check("Done:" in dlg._report.toPlainText()
            and not dlg._btn_apply.isEnabled(),
            "…the report says so, and Apply needs a fresh Check")


def _part_bpod() -> int:
    from _harness import isolate_user_state, qt_app
    r = Report("bpod-match")
    isolate_user_state()
    app = qt_app()                               # noqa: F841 — held
    tmp = Path(tempfile.mkdtemp(prefix="acqapp_bpod_"))
    try:
        check_bpod_match(r, tmp)
        check_bpod_revisited_state(r, tmp)
        check_bpod_rollback(r, tmp)
        check_scan_idle_while_recording(r, tmp)
        check_bpod_dialog(r, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return r.finish()


# ═══ check_session: the after-session checker ════════════════════════════

FINAL = {"recorder_dropped_samples": 0, "recorder_late_samples": 0,
         "recorder_unstamped_samples": 0}


def _recording(root: Path, name: str, *, gap_at: float | None = None,
               wheel_until: float = 2.0, final: dict | None = None,
               cam_index_skip: bool = False) -> Path:
    """A recording written by the real SessionWriter: 1 kHz wheel, 10 Hz
    stage, a TIFF camera with its index stream."""
    path = root / name
    w = SessionWriter()
    w.open(path, {"modules": "stage,voltage_cam,wheel", "wheel_rate_hz": 1000.0})
    for i in range(int(wheel_until * 1000)):
        t = i / 1000
        if gap_at is not None and gap_at <= t < gap_at + 0.2:
            continue                                # 200 ms the wheel lost
        for s in ("wheel_voltage", "wheel_speed", "wheel_distance"):
            w.write(s, t, 0.1)
    for i in range(21):
        w.write("stage_x_um", i / 10, 1.0)
        w.write("stage_y_um", i / 10, 2.0)
    for i in range(20):
        k = i + (3 if cam_index_skip and i >= 10 else 0)
        w.write("voltage_cam", i / 10, np.zeros((4, 4), np.uint16))
        w.write("voltage_cam_index", i / 10, float(k))
    w.update_metadata(FINAL if final is None else final)
    w.close()
    return path


def check_session_checker(r: Report, tmp: Path) -> None:
    from acqApp.saving.check_session import check_recording, find_recordings, main

    clean = _recording(tmp / "day", "m1_clean")
    fx = check_recording(clean)
    r.check(fx.problems == [] and any("2.0 s" in n for n in fx.notes),
            f"control: a clean recording has no problems ({fx.problems}, "
            f"{fx.notes})")
    gap = check_recording(_recording(tmp / "day", "m1_gap", gap_at=1.0))
    r.check(any("wheel_voltage: 1 gap" in p for p in gap.problems),
            f"a 200 ms hole in the wheel is a gap ({gap.problems})")
    short = check_recording(_recording(tmp / "day", "m1_short", wheel_until=0.5))
    r.check(any("wheel_voltage ends 1.5 s before" in p for p in short.problems),
            f"a stream that stops early is out of step ({short.problems})")
    died = check_recording(_recording(tmp / "day", "m1_died", final={}))
    r.check(any("never closed cleanly" in p for p in died.problems),
            f"no final counts: it never closed cleanly ({died.problems})")
    drop = check_recording(_recording(tmp / "day", "m1_drop",
                                      cam_index_skip=True,
                                      final={**FINAL, "recorder_dropped_samples": 7}))
    r.check(any("3 frame(s) dropped" in p for p in drop.problems)
            and any("7 samples dropped" in p for p in drop.problems),
            f"camera index jumps and recorder drops are counted ({drop.problems})")
    pskip = check_recording(_recording(tmp / "day_pupil", "m1_pskip",
                                       final={**FINAL, "pupil_frames_skipped": 4}))
    r.check(any("pupil: 4 frame(s) skipped" in p for p in pskip.problems),
            f"pupil frames the camera skipped are a problem ({pskip.problems})")
    r.check(len(find_recordings(tmp / "day")) == 5
            and find_recordings(clean) == [clean],
            "a folder above recordings finds each; a recording finds itself")
    r.check(main([str(clean)]) == 0 and main([str(tmp / "day")]) == 1,
            "exit 0 when every recording is clean, 1 when any is not")


def _part_check_session() -> int:
    r = Report("check-session")
    tmp = Path(tempfile.mkdtemp(prefix="acqapp_check_"))
    try:
        check_session_checker(r, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return r.finish()


PARTS = {
    "paths": _part_paths,
    "split": _part_split,
    "bpod": _part_bpod,
    "check-session": _part_check_session,
}


if __name__ == "__main__":
    sys.exit(run_parts(PARTS))
