# STRUCTURE.md — what is where, and what may import what

[tests/test_structure.py](../tests/test_structure.py) enforces both blocks: the
`text` tree lists exactly the files on disk, and the `mermaid` arrows are
exactly the imports the AST finds. Update it in the same commit as any move,
rename or new file (grep for the line; one line per file).

## The dependency flow

One direction: window → adapters → instruments; nothing imports back. `acq/`
depends on nothing in the app.

```mermaid
flowchart TD
    main["main.py<br/><i>bootstrap · entry point</i>"]
    window["window/<br/><i>window · session · docks</i>"]
    adapters["adapters/<br/><i>one file per instrument</i>"]
    devices["devices/<br/><i>the six instruments</i>"]
    routines["routines/<br/><i>run a protocol step by step</i>"]
    saving["saving/<br/><i>where the file goes</i>"]
    acq["acq/<br/><i>clock · recorder · ring · writer · protocols</i>"]
    dialogs["dialogs.py<br/><i>module picker + device status</i>"]
    probe["probe.py<br/><i>is a device present?</i>"]
    config["config.py"]
    style["style.py"]
    console["console.py"]
    widgets["widgets.py<br/><i>shared panel widgets</i>"]
    sidebar["sidebar.py<br/><i>module cards · folds</i>"]
    run_pupil_review["run_pupil_review.py<br/><i>pupil review tool, alone</i>"]

    main --> window
    main --> dialogs
    main --> config
    main --> style
    main --> console
    main --> devices
    window --> adapters
    window --> saving
    window --> dialogs
    window --> acq
    window --> config
    window --> style
    window --> devices
    window --> widgets
    window --> sidebar
    adapters --> devices
    adapters --> routines
    adapters --> saving
    adapters --> acq
    adapters --> config
    adapters --> style
    devices --> acq
    devices --> console
    devices --> style
    devices --> widgets
    routines --> style
    routines --> devices
    routines --> widgets
    saving --> console
    dialogs --> config
    adapters --> widgets
    adapters --> console
    saving --> widgets
    saving --> style
    dialogs --> probe
    dialogs --> style
    widgets --> style
    adapters --> sidebar
    sidebar --> style
    sidebar --> widgets
    probe --> devices
    probe --> config
    devices --> named_store
    run_pupil_review --> console
    run_pupil_review --> devices
```

Edges that look wrong but are deliberate:
- `* → widgets`: the shared input helpers (`spin`, `compact`, `RangeBar`).
- `widgets → style`: `pill`/`PillGroup` take an accent key, not a colour.
- `probe → devices`, `probe → config`: the ALP path; the active rig's NI device
  (imported inside the function, so `probe.py` runs as a plain script).
- `routines → devices`: the step pickers open `roi_picker.py` / `fov_picker.py`;
  routines still drives no device itself.
- `main → devices`: the early camera open and the mirror check at launch.
- `window → devices`: drift, not design (preset/mode lookups bypass
  `adapters/`); flagged in REFERENCE.md §5b.

`adapters/wheel.py` is how an instrument plugs into this window; `devices/wheel/`
is the instrument (driver, worker, model, widgets) and knows nothing of the
window. In a device package `settings.py` is the model (no Qt), `panel.py` the
widgets, `acquisition.py`/`control.py`/`driver.py` the device.

## The tree

```text
acq/                    acquisition core — no Qt widgets, no vendor SDKs
  clock.py              SessionClock: the one timebase every stream shares
  devices.py            the Protocols: what an adapter may assume of a worker,
                        and (ModuleHost) what it may ask of the window
  recorder.py           fan-in from every worker thread; owns the ring buffers
  ring_buffer.py        bounded per-stream buffer; drops oldest, counts losses
  sync.py               SyncController: shared clock + tick + trigger bus
  worker.py             PullWorker: the QThread guard every device worker uses
  writer.py             SessionWriter: a folder per session (TIFF/AVI, CSV, JSON)
archive/                removed-but-kept code; nothing here is imported
  pupil_tracking/       the pupil tracker, retired 2026-08-24 (SESSIONLOG (ai))
    README.md           why it went, what was kept, how to restore it
    _mark_truth.py      script: mark the pupil edge by hand, then score against it
    _test_tracking.py   script: tracker vs synthetic ground truth
    fits.py             circle/ellipse fitting
    rays.py             radial edge search
    track_worker.py     the tracker's own thread
    tracking.py         the algorithm (IMAQ Find Circular Edge port)
    tests/
      test_pupil_fits.py
      test_pupil_tracking_thread.py
  hdf5/                 the one-.h5-per-session writer, retired 2026-10-01
    README.md           why it went, what still reads .h5, how to restore it
    hdf5_writer.py      HDF5Writer
    tests/
      test_hdf5_writer.py
  closed_loop/          fire an output from a live signal, retired 2026-10-01
    README.md           why it went, how to restore it
    adapter.py          was adapters/closed_loop.py
    panel.py
    settings.py         LoopRule / LoopSettings — no Qt
    worker.py
    tests/
      test_closed_loop.py
adapters/               one ModuleAdapter per subsystem — tab, plot, worker,
                        display tick, recording sink, metadata
  __init__.py           the registry (ADAPTERS) and the lifecycle table
  base.py               ModuleAdapter itself + the two shared widget builders
  dmd.py                DmdModule + Dmd2Module (path 2, paired to voltage_cam_2)
  etl.py
  lut.py                QuietLut: the camera views' LUT bar, quiet and steady;
                        Auto's level deadband
  mirror.py             no tab: the operator's Camera/PMT slide switch in the
                        status bar (acqApp can't read what ThorImage set)
  puffer.py
  pupil_cam.py
  routine_files.py      RoutineFiles: a routine's file rolls, edge log, *_BAD,
                        junk deletion (mixed into routines.py)
  routines.py           the ONLY routine code that touches a real device
  stage.py
  vis_stim.py
  voltage_cam.py        VoltageCamModule + VoltageCam2Module (path 2's Orca)
  wheel.py
devices/                one package per instrument
  dmd/
    _roi_editor.py      script: open roi_panel's editor alone, no rig, no light
    alp.py              all Vialux ALP knowledge, Qt-free; build_frame is the
                        one a mispositioned stimulus would come from
    calibration.py      DMD↔camera registration (no Qt): the transform, its
                        persistence, the reticle pose/shapes that set it and
                        the checkerboard Warp that bends it
    control.py          panel-facing controller + mock twin
    pair_dialog.py      ROI editor dialogs whose Illuminate re-projects every
                        edit: Edit ROIs…, and after Save FOV its <base>_roi
                        set; light off on close
    panel.py
    reticle_align.py    THE calibration, by eye: live camera + fixed reticle,
                        the DMD lights the same shape through a steered pose
                        (centre, angle, X/Y size), then an optional
                        checkerboard bent by dragging its corners
    roi.py              stimulation ROIs in camera px (no Qt); rect and circle
    roi_live.py         live camera under the ROI editor, ROIs past the capture
                        area outlined amber
    roi_panel.py        draw and edit ROIs over a snapshot
    roi_picker.py        dialog to choose a saved ROI set: session list + Browse
    roi_store.py         save/load named ROI sets; session/archive rotation (no Qt)
  etl/                  path 2's electrically tunable lens: path 2's focal-plane
                        offset from path 1's
    control.py          Optotune ECC-1C over USB serial (ASCII simple mode),
                        a focal-power setpoint (+ mock); each write is
                        recorded as etl_dpt
    panel.py            Offset (µm) and Setpoint (dpt), coupled, on one `strip`;
                        a `calibration` box (both lent to the Stage tab)
    settings.py         setpoint, the driver's input range (hand-edited) and
                        the linear µm/V calibration (no Qt)
  mirror/
    _probe_mirror_state.py  script: one-shot read of chip 7's GR/CAMERA
                        channels (axis 6 — chip N = axis N-1 on this rig)
                        via the real mirror-state protocol (REQ/GET_MIRROR_
                        STATE) — ThorImage holds the port while open, so
                        this can't watch it live, only a before/after read
                        across a ThorImage close/flip/close cycle
    _scan_chips.py      script: which axes 0-9 on the MCM6101 answer a
                        status request at all — axis 6 alone didn't
    _toggle_mirror_state.py  script: manual flip-and-restore of chip 7 —
                        confirms SET_MIRROR_STATE physically moves the
                        hardware (audible), always ends on the CAMERA/epi
                        default
    settings.py         MirrorSettings — no Qt
    startup.py          launch-time check: confirm chip 7's GR/CAMERA
                        channels are the CAMERA/epi default, silently
                        correct if not (no Qt, driver injectable)
  puffer/
    control.py
  pupil_cam/
    acquisition.py      Basler worker + mock twin
    autotune.py         Auto: suggest threshold/blur/reflection (+ eye region)
                        from a few frames; own segmentation, no EyeLoop, no Qt
    avi.py              uncompressed-AVI reader (no Qt); there is no decoder here
    clip.py             review's readers: AVI (incl. rolled parts), TIFF; finds a
                        session folder's pupil footage
    control.py          eye-tracking LED
    eyeloop_tracker.py  the ONLY file that touches EyeLoop (GPL-3.0, not vendored)
    panel.py
    review.py           offline review model: track a whole clip, hand edits kept
                        apart from auto fits, sidecar save/load (no Qt)
    review_app.py       the review window as its own program (QApplication + main)
    review_dialog.py    ReviewWidget: the clip review (Review mode of the Pupil tab,
                        or its own window via review_app); scrub, fix, apply
    review_layout.py    ReviewWidget's layout (_build), a mixin
    review_playback.py  ReviewWidget's frame display, overlay, playback, trace
    review_seed.py      ReviewWidget's Auto help: the user marks a few frames
    rim.py              is a fit a pupil? rim darker inside, disc dark; no Qt
    settings.py         camera, eye region, tracking + corneal-reflection knobs
    track_worker.py     tracking on its own thread; sole consumer of the frames
    tracking_panel.py   the tracking controls (region, fit, blinks, reflections),
                        one widget shared by panel.py and review_dialog.py
    tracking.py         settings + a frame in, a PupilFit out; no Qt, no EyeLoop
    video.py            third frame source: replay recorded footage
    whiskers.py         long straight bright ridges found and painted over; no Qt
  stage/
    acquisition.py      read-only position poller; never issues motion
    axes_measure.py     MOTION: nudge +X/+Y, correlate frames -> camera axes
    axes_overlay.py     +X/+Y arrows on a camera view (pyqtgraph)
    backend.py          which driver is plugged in; probes the port and picks
    calibration_dialog.py  MOTION: re-establish the X/Y frame and Z's zero
    cam_axes.py         stage <-> camera axes: image shift, camera-aligned
                        jogs (no Qt)
    control.py          StageController + mock; microns, soft-limit clamped
    driver.py           MCM6101 APT/serial driver; copy of stage_control's
    fov_library.py      Stage settings' "Saved FOVs" box: every saved FOV
                        (session + archive), snapshot preview, delete
    fov_picker.py       dialog to choose a saved FOV bookmark: session list +
                        Browse, thumbnails — devices/dmd/roi_picker.py's shape
    fov_preview.py      map right-click viewer: a saved FOV's ROI image
                        (snapshot + shapes) or bare snapshot
    fov_store.py        save/load named FOV bookmarks (position + snapshot);
                        session/archive rotation (no Qt)
    map_widget.py       XY travel map (saved FOVs labelled; turned to the camera
                        once measured; dot drag emits a target, the panel
                        moves speed-capped) + ZGauge beside it, which also
                        draws path 2's focal plane (Z + the ETL offset)
    mcm301_driver.py    MCM301 driver (the current rig); wraps the vendor DLL
    mcm301_sdk/
      README.md         the vendored MCM301Lib_x64.dll (+ Thorlabs EULA): why
                        it is here, and how to update it
    panel.py
    settings.py         calibration, SHARED with ../../stage_control/config.json
    stage_config.json   fallback copy only — the live calibration is the shared one
  vis_stim/
    circle.py           the circle-in-a-region aperture geometry (regions.py
                        grid + region width -> diameter) the tuning types
                        share, no Qt
    control.py          VisStimController: priming -> per-trial trigger
                        gating, counted off the shared session clock's own
                        tick (no DAQ line, unlike the .m code) and replacing
                        its blocking while loop with one step per painted frame
    grating.py          gamma-corrected drifting sinusoid + aperture geometry,
                        no Qt — ported from visStimCode's genGratingTex
    panel.py
    regions.py          the 3x3 region grid the map and tuning trial types
                        share, no Qt
    settings.py         StimParams/LoopVar/VisStimSettings — no Qt
    sweep.py            the tuning types (orientation/contrast/spatial freq/
                        size): conditions, degrees -> px, no Qt
    trials.py           loop variables -> full-factorial trial list; the
                        shuffled per-repeat order, no Qt
    window.py           the full-screen QWidget the grating paints into
  voltage_cam/
    _check_link.py      script: CoaXPress or USB3? run after any cabling change
    _probe_burst.py     script: MASTER PULSE BURST — N frames per edge, and
                        does it re-arm itself? Camera only; acqApp closed
    acquisition.py      ORCA worker + mock twin
    dcimg.py            DCAM's own recorder (dcamrec_*) by hand-written ctypes
                        — pylablib has the structs but binds no functions.
                        The driver writes the .dcimg, so those frames never
                        reach a Writer: preview survives, per-frame access
                        doesn't
    led.py              primary illumination LED on Dev3/port0/line2 + mock —
                        same shape as pupil_cam/control.py's LED controller
    overlay.py          the two paths' cameras as one RGB preview, each in its
                        colour (no registration yet: resize only), no Qt
    panel.py
    presets.py          AcqConfig + the datasheet-derived resolution presets
  wheel/
    acquisition.py      NI encoder worker + mock; the derivation lives here
    analyze_raw.py      script: V/rev from a raw capture
    capture_raw.py      script: hardware-clocked 1 kHz raw capture
    panel.py
    settings.py
routines/               experiment routines: atomic steps (move/display/wait/
                        puff) executed in order, with a Recording sticker on
                        the one step the camera captures for (click its row
                        number to toggle)
  panel.py              the protocol, the run controls, and one Start button
  banner.py             large colour-coded run-state popup, driven by the
                        panel's state_shown signal; click to dismiss
  table.py              the step list: every cell edits through a widget that
                        can only produce a legal value; Kind picks what a row
                        does, unused columns render "—"
  engine.py             the executor — every actuation arrives as a callable,
                        so the whole of it is testable before light is emitted
  estimate.py           how long a routine takes — the one place frames become
                        seconds, and it says so; no Qt
  pairs.py              a saved FOV and its DMD ROI set, paired by name
                        (<base>_fov / <base>_roi); picking one fills the other — no Qt
  settings.py           Step / Group / Recording / Routine / validate() — no Qt
  templates.py          the saved-protocol library, one JSON file each — no Qt
  timeline.py           one cycle drawn to scale: a Group bracket, step
                        blocks by kind/duration, and recordings as SEPARATE
                        bars (one per repeat, never merged) — view-only
saving/                 where the session file goes
  bpod_dialog.py        the Save tab's "Match to Bpod…": Check, then Apply
  bpod_match.py         after a session: align the routine's edge log to Bpod's
                        trials, renumber folders, VOID missed trials (CLI too)
  check_session.py      after a session (CLI): closed cleanly, every stream,
                        drops, gaps, rates, streams out of step — reads only
  config.py             SaveConfig + path building — no Qt
  panel.py
docs/
  ARCHITECTURE.md       one-page map: a session's flow, the adapter lifecycle,
                        adding an instrument, customizing a rig
  AUDIT-2026-08.md      closed audit — archive — gitignored, private repo
  AUDIT-2026-10.md      open optimization/terseness audit — gitignored, private repo
  CAMERA_TRANSFER.md
  DECISIONS.md          closed items, kept for their reasoning — archive — gitignored, private repo
  EYELOOP-INTEGRATION.md  the plan for moving it into devices/ — start here
  EYELOOP.md            EyeLoop tried 2026-08-26 — and eyeloop-3.14-patches.diff
                        beside it, the only durable copy of the 4 patches
  HANDOFF.md
  PUPIL_CAMERA_TRANSFER.md
  README.md
  REFERENCE.md          layout, gotchas, ground rules (§2), architecture (§5b) — private repo
  RIG.md                this rig's hardware facts — read before touching a device — private repo
  SESSIONLOG.md         older session entries — archive — gitignored, private repo
  STAGE_TRANSFER.md
  STRUCTURE.md          this file
  USER_GUIDE.md         operator quick-start, screenshots in images/guide/
  images/readme/        the README screenshots (re-shoot with tests/shots.py)
  WHEEL_TRANSFER.md
tests/                  plain scripts, not pytest; each file (and each part of a
                        multi-part file, `--part NAME`) runs in its own process
  _harness.py           Report, qt_app(), isolate_user_state(), run_parts()
  _routine_rig.py       the routine tests' fake rig, rig limits, drive()/ticks()
  _pupil_helpers.py     the test_pupil*.py files' AVI writer and synthetic eyes
  README.md             the two conventions: isolate user state, include a control
  run_all.py            the suite: run this
  snap.py               one panel rendered offscreen to a PNG (layout checks)
  shots.py              re-shoots the README screenshots from a mock session
  test_camera.py              readout table, frame timestamps, .dcimg, recording losses
  test_config.py              rigs.json, modes.json, settings persistence, mirror default
  test_console_safety.py
  test_device_contracts.py    the Protocols in acq/devices.py, both directions
  test_dmd.py                 frames/controllers, calibration, reticle wiring, ROIs
  test_encoder.py             position -> speed/distance, hardware-timed reads
  test_modules.py             every module subset; loading/unloading in place
  test_pickers.py             the saved-ROI and saved-FOV pickers
  test_pupil.py               EyeLoop seam, tracking, pins, eye region, clip replay, exposure bar, help
  test_pupil_auto.py          Auto's suggested parameters
  test_pupil_review.py        offline review, safety, review/live mirror, seed, Apply, mode, recorded, launcher
  test_routines.py            routine protocol and engine
  test_routines_files.py      triggers, bursts, the adapter's files
  test_routines_panel.py      panel, table, templates, whole app, timeline, pairing
  test_saving.py              save paths, the session writer (TIFF/CSV/AVI), Bpod match, check_session
  test_session_recording.py
  test_stage.py               stage calibration persistence, the Z axis
  test_stage_panel.py
  test_stage_focus_ui.py      Z widgets and the calibration dialog's two-warning gate
  test_structure.py     this file vs the code
  test_undefined_names.py     every name resolves; catches the moved-code defect
  test_vis_stim.py            trial expansion, geometry, the tick-driven state machine
window/                 the shell, one window of docks (General over stage |
                        camera over routines | DMD over pupil cam). No
                        per-instrument logic.
  common.py             what its parts share: MODE_NONE, module order
  docks.py              DockLayout: General column, docks, status bar, layout save
  main_window.py        MainWindow = the three mixins + clock, ticks, close
  services.py           WindowServices: what adapters call (ModuleHost)
  session.py            SessionControl: start/stop, hot-load modules, recording
main.py                 entry point: venv bootstrap, early camera open, the
                        module picker, then window/'s MainWindow
config.py               settings persistence + the MODULES table
console.py              enable_safe_console() — every entry point calls it first
dialogs.py              module picker (startup + General): a column per group
                        in MODULE_GROUPS (Path 1 | Path 2 | Shared), each
                        title a tick-all box; from General it also shows
                        whether each device is detected
run_pupil_review.py     launcher for the pupil review tool alone: makes its own venv,
                        fetches EyeLoop, runs from this checkout (stdlib only)
requirements-pupil.txt  the pupil tool's few dependencies (no DAQ/camera/DMD)
modes.json              named mode recipes (camera preset/exposure, DMD
                        all-on) main.py applies on selection
rigs.json               per-rig hardware profiles (NI device, DAQ channels,
                        what is fitted, timing overrides) — tracked; acqapp_local.json's "rig"
                        key names which one THIS machine is
named_store.py          session/archive rotation + safe file names shared by
                        fov_store and roi_store (no Qt)
probe.py                presence checks; enumeration only, never opens a device
sidebar.py              module cards: accent header + live mini view (the
                        adapter's mini_view), its panel folded under it (Fold;
                        in a dock, no card: the title bar opens it)
style.py                the dark theme and the per-module HEX colours
widgets.py              shared panel widgets — the collapsible group box
CLAUDE.md               how to work in here — gitignored, private repo
PLAN.md                 the short plan: orientation + next three — private repo
notes.ps1               commit the private files, push both repos — private repo
README.md               the authoritative description
requirements.txt
.gitignore
acqapp_local.json       local settings — gitignored
__init__.py
```

Not listed: `.venv/`, `__pycache__/`, `sessions/`, the operator's saved
`routine_templates/`, `rois/`, `fov_library/`, anything gitignored, and plain
`__init__.py` files (the ones with logic are listed). Rig captures live outside
the repo in `../../rig_captures/`.

## Adding a module

Three registrations, not the two that used to be documented:
`adapters.ADAPTERS`, `config.MODULES`, and a `style.HEX` colour — the third only
showed up as a `KeyError` at build time. Then a new file in `adapters/`, a
package in `devices/`, and an entry in the tree above.

Two optional declarations on the adapter, both read by the shell and neither
naming a module in `window/`: **`own_dock`** gives it a dock of its own (its
`view_widget()`, its mini view on the title bar, and ⚙ Settings there swapping
the view for its settings) instead of a General section, and
**`config.ALWAYS_ON`** keeps it out of the module picker. `routines` sets both.
A third, **`rides_on`**, names another module's dock to sit on while that one
is loaded: its panel's `strip` over that view, its `calibration` in that
Settings (the ETL on the Stage); otherwise it is a General section.
Its dock's default place is `_SLOTS` in `window/docks.py`; unlisted, it joins the right
column.
