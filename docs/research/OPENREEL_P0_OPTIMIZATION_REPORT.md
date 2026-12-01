# OpenReel P0 optimization report

**Date** 2026-12-01 · **Baseline** `038582d90ebab42feb691bf817cfd82ca0d15eb4` · **OpenReel reference** `b8f00fd2f1aa3b40baaf5730eb34ca7ca1cd396f`

## Scope and before-edit baseline

The [component audit](OPENREEL_COMPONENT_AUDIT.md), AGENTS.md, HANDOFF.md, both optimization plans and the prior speech-to-text audit informed the work. Implemented A, B and C in sequence. D used a disposable profiling harness. P1 manual editing, P2 advanced editing and P3 meme editing remain backlog. The changes use Python, PySide6 and the existing OpenCV and FFmpeg stack. Existing LLM call paths, media formats, settings and SQLite schemas carry forward.

Native Windows 11 x64 22631, Ryzen 5 6600H, 15.3 GiB usable RAM, RTX 3050 6 GB Laptop GPU, NVIDIA driver 621.40 (Windows 32.0.16.2140), project Python 3.12.16, PySide6 6.8.3, bundled Gyan FFmpeg/ffprobe 9.1. GUI performance runs selected the Windows QPA. Automated tests can choose offscreen. Fixtures, test data roots and baseline exports were created under `%TEMP%/oshorts-p0`. No dependency installation was needed. The original audit recorded a complete 195-test baseline with **191 passed, 3 failed and 1 skipped** in 23m 03s. A focused re-run reproduced the three failures before editing.

| Baseline finding | Investigation and disposition |
| --- | --- |
| Dependency view test searched `NAV_ITEMS`. | The current entry is the Settings modal and the component is inside a wrapper. The test now opens the category, checks the actual view ancestry and visibility, and waits for background completion. It stubs host-specific inspection and model lookup to isolate the UI from the installed cache while retaining model count and action assertions. |
| Transfer percentage labels measured 37 px and 53 px. | The stylesheet requests the existing mono fonts. Windows Qt offscreen had no system families and used loaded Poppins as fallback, despite listing Consolas in the requested families. Native Windows Qt exposed Consolas and its equal-width digits. The offscreen test loads the installed font explicitly and retains the original equal-width and cancellation assertions. |
| Wheel test treated Settings indices as widgets in the workspace stack. | The test now visits all real workspace and Settings routes using the relevant widget. It retains the existing wheel, parent-scroll, keyboard and persistence assertions. |

The tests above passed together with thumbnail and bulk clip verification after P0-A. The one baseline skip is the Windows-inapplicable POSIX process-group test.

An unmocked native Settings dependency check completed in 3.46 s, populated nine models and reported that all required dependencies were verified. A separate close-during-scan probe found a pre-existing shutdown defect. With one dependency worker still running, both the pinned baseline and the updated source returned 0 from Qt's event loop and subsequently exited with Windows status `0xC0000409`. The unmocked early-close check reproduced it on the updated source. The current main-window shutdown conditions omit Dependency Manager's private worker list. The route test isolates inspection to test the modal itself. Application shutdown during Dependency Manager scans remains a separate open issue.

## P0-A · Background frame selection

[`FramePickerDialog`](../../autoclip_studio/ui/clips_view.py) owns a one-shot debounce timer and a generation token. A Qt pool task owns one [OpenCV reader](../../autoclip_studio/thumbnails.py), one in-flight decode and one replaceable pending request. Slider release submits the latest request immediately. The GUI rejects stale generations and disables confirmation until the selected frame is available. Closing discards pending work. The native call in progress can finish and release its handle on that worker. The gallery hands the accepted QImage to the thumbnail task, so raw JPEG generation uses the frame displayed at confirmation. Stored timestamps retain the existing requested-seconds contract and OpenCV seek mapping. No scrub cache was added.

The native benchmark uses a 22 s 1920×1080 30 fps test pattern, libx264 ultrafast with a fixed 120-frame GOP, a 420×600 picker and 20 bursts of seven changes at 5 ms requested spacing. Each burst ends with a slider release and waits for the final visible preview before starting the next. Time is measured from the final slider assignment to the first subsequent preview paint. A 10 ms Qt timer measures GUI heartbeat intervals. Each arm uses a fresh Python process with the decoder warmed by opening the dialog. The OS file cache was not reset. The two isolated pairs alternated arm order.

| Pair | Baseline paint median / p95 | Worker paint median / p95 | Baseline heartbeat p95 | Worker heartbeat p95 |
| --- | ---: | ---: | ---: | ---: |
| 1 | 70.27 / 91.79 ms | 54.06 / 75.35 ms | 94.62 ms | 10.97 ms |
| 2 | 70.32 / 92.83 ms | 49.81 / 69.38 ms | 93.25 ms | 10.90 ms |

All 40 final images across the two pairs matched the corresponding baseline RGB hash. Final-paint p95 improved 17.9% and 25.3%. Only the second pair met the audit's 25% target. Both pairs met the under-50-ms heartbeat target. Exploratory runs that overlapped other tests were more variable and included a slower paint p95. The supported claim is that UI stalls dropped on this fixture and the final-paint speedup varies. The benchmark trace uses unique seek targets and provides no evidence for a frame cache.

The focused pytest run passed **12 tests**. Its new picker case holds an in-flight read, issues a burst, checks that only the final pending request is decoded, and verifies that an unready confirmation leaves the dialog open. It verifies the latest image is selected and the reader is released. Native Windows lifecycle exercise completed 25 reopen/close cycles and 2,500 slider updates, joined the pool and renamed the disposable video afterward. NVENC integration smoke passed with a validated 6.30 s MP4. An additional VFR fixture with reported rate 30/1 and average 11310/659 matched all 20 baseline images under the same seek trace. This establishes parity with the existing mapping for that file. Exact VFR PTS accuracy against an independent reference remains unmeasured.

The native gallery entry point also saved a selected preview at 3.8 s. The SQLite timestamp matched the selection, and the saved raw JPEG matched encoding the accepted QImage at the existing JPEG quality.

## P0-B · Source metadata and FFmpeg progress

[`source_metadata`](../../autoclip_studio/rendering.py) reads source dimensions, rotation, frame rate/VFR heuristic, audio presence and duration once for [the job](../../autoclip_studio/pipeline.py). The same snapshot drives subtitle import decisions and all clip renders. Analysis retry obtains a fresh snapshot and verifies the dimensions stored in the existing checkpoint. File-stat checks catch replacement or edits between probe and export. Direct renderer callers can still omit a snapshot or pass dimensions. Output staging, output ffprobe validation, atomic replacement, CPU fallback and process ownership are kept at their existing boundaries.

FFmpeg progress now advances on complete `progress=continue/end` blocks. Elapsed encode time is clamped to the clip and converted to monotonic progress within the render stage. A hardware-to-CPU retry keeps the high-water mark while the second attempt catches up. Export completion remains tied to validation/publication and project completion remains tied to the manifest. [FFmpeg structured progress](https://ffmpeg.org/ffmpeg.html#Main-options)

Four five-clip jobs per arm used one 18 s 1280×720 30 fps H.264/AAC fixture, fixed 2.7 s excerpts starting every 3 s, external SRT, 360×640 output, software crop, ASS, libx264 medium and one source file. Selection was deterministic and thumbnail generation was suppressed in both arms to isolate rendering. The first job in each fresh interpreter includes initial hardware-monitor discovery. The next three reset DB/export directories and retain process and OS warmth.

| Metric | Baseline | Changed |
| --- | ---: | ---: |
| Source ffprobe calls per job | 7 | 1 |
| Output validation ffprobe calls per job | 5 | 5 |
| First job wall time | 7,143.41 ms | 6,872.50 ms |
| Warm job wall times | 1,569.40 / 1,601.15 / 1,604.61 ms | 1,372.20 / 1,368.18 / 1,408.99 ms |
| Warm cumulative source-probe median | 231.67 ms | 33.23 ms |

All 20 paired exports matched byte-for-byte. The warm wall-time median was 1,601.15 → 1,372.20 ms, a 14.3% reduction on the fixed fixture. Three warm jobs support a median and observed range. They provide limited evidence about tail latency.

Focused regression suite **56 passed, 1 skipped**. The standard NVENC integration smoke passed. A separate 30 s render at 540×960 validated H.264/AAC output with CPU and NVENC, producing 4 and 3 strictly increasing, bounded encode callbacks. A real CPU cancel from the first progress callback preserved the pre-existing output, removed the staging file and emptied the managed process set. Tests also forced NVENC/VideoToolbox failure and forced validation failure without publishing a partial export.

## P0-C · Caption quality diagnostics

[`check_captions`](../../autoclip_studio/caption_qc.py) ports markup removal, reading-speed estimates, cue duration, row checks and running overlap detection for normalized logical cues. It counts combining marks as part of their base character and estimates line length from text instead of measuring ASS pixels. Advisory defaults are 22 characters per second, 240 words per minute, two rows, 42 estimated characters per row, 0.35–7 s duration and no minimum gap. There is no new preference or caption formatting rule. [The ASS writer](../../autoclip_studio/captions.py) emits the same events and invokes the diagnostic callback after writing. Normal renders add at most one summary line per clip for flagged cues. The line includes counts and up to three clip-local times, without transcript text. Template preview stays on its existing path. The [bundled third-party notices](../THIRD_PARTY_NOTICES.md) include the upstream MIT notice used in the Windows OneDir package.

Two comparison pairs used 45 s of mixed wordless cues and word-timed multilingual text, all 12 templates, 1080×1920 dimensions and 29.97 fps. Each measured 19 warm iterations per template after the first pass (228 samples/arm). The baseline source wrote ASS and the changed arm wrote ASS with an advisory callback. All 12 ASS files matched byte-for-byte in both pairs.

| Pair | Baseline first / warm median / p95 | With QC first / warm median / p95 |
| --- | ---: | ---: |
| 1 | 3.902 / 2.324 / 4.045 ms | 4.231 / 2.641 / 4.322 ms |
| 2 | 4.006 / 2.451 / 4.260 ms | 4.409 / 2.612 / 4.416 ms |

The focused suite passed **43 tests**. The standard NVENC integration smoke passed. A separate local-input integration run used external SRT and the real no-key highlight selector. It produced two H.264/AAC clips with Smart Reframe enabled, persisted clip/thumbnail rows and the manifest, and emitted one QC summary per clip. The unit cases cover nested overlap, empty cue, configurable gap, estimated character count, timing and same-output checks across templates. Precise / Readable timing, face-aware placement and animation all remain covered by existing tests. The diagnostic thresholds are estimates and have no authority over rendering.

Final UI review reproduced an advisory replacing the active stage message. The GUI now logs the summary without updating stage, progress or queue overview. The new regression assertion checks that the render status stays visible while the advisory is logged. **14 focused tests** and the NVENC smoke passed after the guard was added. This guard leaves the renderer, the timing benchmark and the refresh paths measured for D unaffected.

## P0-D · Profiling only

Native Windows Qt at 1280×850. The profile created 100 projects, 200 clips, 180 JPG/media pairs, 20 missing files and one processing row. The first populated refresh with one event drain took 2,217.76 ms. Warm cases used 20 unprofiled repetitions, followed by five `cProfile` repetitions per case. Mutations were performed outside the timed refresh. Queue and clip changes used their respective visible workspace. The event-inclusive interval includes deferred widget deletion and one Qt event drain.

| Case | Refresh call median / p95 | With Qt events median / p95 |
| --- | ---: | ---: |
| Rows unchanged | 3.88 / 4.79 ms | 3.96 / 66.53 ms |
| One queue row changed | 401.70 / 437.26 ms | 1,025.75 / 1,077.25 ms |
| One clip title changed | 1,493.51 / 1,616.32 ms | 2,217.10 / 2,453.03 ms |

Five queue-change profiles spent 2,231.7 ms cumulatively in `_rebuild_rows` out of 2,260.7 ms in `refresh_all`. Five clip-change profiles spent 5,625.1 ms rebuilding clip cards and 2,710.6 ms rebuilding queue rows out of 8,471.2 ms. Thumbnail setters accounted for 1,172.1 ms within the clip-card rebuild. Python filtering/sorting consumed under 2 ms per category across five calls, and the two SQLite reads consumed under 26 ms across five calls in each changed case. The large cost is rebuilding existing widgets, thumbnail work and subsequent Qt events after a local change.

The data supports evaluating a focused changed-row/card update on the existing Qt UI, with a 20% p95 gate and selection, keyboard, missing-file and queue-order regression checks. P0-D implementation requires separate approval. No virtualization or architecture changes were made.

## Final verification and rollback

The complete Windows suite finished with **199 passed, 1 skipped and 0 failed** in 21m 57s. The suite was started before the late GUI advisory-routing guard. The affected caption, queue, transfer and UI tests were rerun on the changed code (14 passed), followed by the NVENC smoke. After the log wording was finalized, the caption checker and stage assertion passed again (4 tests). The three original baseline failures passed. The expected skip was the POSIX process-group test.

- **A** can be rolled back by reversing the frame-picker worker and the selected-image handoff in `ui/clips_view.py`, `thumbnails.py` and the picker entry point in `gui.py`. Existing JPEGs, clip records and timestamp values remain compatible.
- **B** can be rolled back by reversing the metadata/progress changes in `pipeline.py` and the corresponding rendering hunks. Keep the C advisory callback if rolling back B alone. Output, checkpoint and settings data have the original format.
- **C** can be rolled back by removing the optional writer callback, the renderer log adapter, the GUI advisory guard and the QC module. The same ASS is generated with the callback absent. Keep the MIT notice with any distributed revision that contains the port.
- **D** added no production code. Native Apple Silicon, VideoToolbox runtime validation, a fresh OneDir build, and live provider/YouTube runs were outside this Windows verification. The timing results apply to the stated fixtures and machine.

## Reproducing the runs

From the repository root in Windows PowerShell, use the project Python and a disposable scratch directory. The commands below show the baseline archive layout and the relevant smoke and benchmark entry points. Save the embedded benchmark scripts under that scratch directory. The checked-out code is the changed arm. Process-cold and warm refer to interpreter and application state.

```powershell
$p = Join-Path ([IO.Path]::GetTempPath()) ('oshorts-p0-repro-' + [Guid]::NewGuid().ToString('N'))
$base = Join-Path $p 'baseline'
New-Item -ItemType Directory -Force $base | Out-Null
git archive --format=tar --output="$p/baseline.tar" 038582d90ebab42feb691bf817cfd82ca0d15eb4 autoclip_studio
tar.exe -xf (Join-Path $p 'baseline.tar') -C $base
$env:PATH = "$(Join-Path (Get-Location) 'tools/ffmpeg/bin');$env:PATH"
$env:PYTHONPATH = (Get-Location).Path
$env:AUTOCLIP_DATA_DIR = Join-Path $p 'reproduce-data'
$env:HF_HUB_OFFLINE = '1'
$env:HF_HUB_CACHE = Join-Path $p 'reproduce-models'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:QT_QPA_PLATFORM = 'windows'
$py = '.\.venv\Scripts\python.exe'
& $py (Join-Path $p 'picker_bench.py') $base $p picker
& $py (Join-Path $p 'picker_bench.py') (Get-Location).Path $p picker
$vfr = Join-Path $p 'vfr'
New-Item -ItemType Directory -Force $vfr | Out-Null
& ffmpeg -hide_banner -loglevel error -y -f lavfi -i 'testsrc2=size=1920x1080:rate=30:duration=22' -vf 'select=not(mod(n\,7))+not(mod(n\,2))' -fps_mode vfr -c:v libx264 -preset ultrafast -g 120 -sc_threshold 0 -pix_fmt yuv420p (Join-Path $vfr 'picker-long-gop.mp4')
& $py (Join-Path $p 'picker_bench.py') $base $vfr picker
& $py (Join-Path $p 'picker_bench.py') (Get-Location).Path $vfr picker
& $py (Join-Path $p 'render_bench.py') $base $p before-clean
& $py (Join-Path $p 'render_bench.py') (Get-Location).Path $p after-clean
& $py (Join-Path $p 'caption_bench.py') $base before
& $py (Join-Path $p 'caption_bench.py') (Get-Location).Path qc
& $py (Join-Path $p 'refresh_bench.py') (Get-Location).Path $p
& $py (Join-Path $p 'render_smoke.py')
Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
& $py -m tests.integration_smoke
& $py -m pytest -o addopts='' -q -p no:cacheprovider --basetemp (Join-Path $p 'pytest-tmp')
```

<details>
<summary>picker_bench.py</summary>

```python
import hashlib
import json
import math
import os
import statistics
import sys
from pathlib import Path
from time import perf_counter

repo, root, stage = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
sys.path.insert(0, str(repo))
os.environ.setdefault("AUTOCLIP_DATA_DIR", str(root / ("data-" + stage)))
from autoclip_studio.process import ProcessManager, find_media_tool

def summary(values):
    values = sorted(values)
    return [round(statistics.median(values), 2), round(values[math.ceil(.95 * len(values)) - 1], 2)]

def fixture():
    path = root / "picker-long-gop.mp4"
    if not path.exists():
        ProcessManager().run([find_media_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=22",
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "120", "-keyint_min", "120",
            "-sc_threshold", "0", "-pix_fmt", "yuv420p", path])
    return path

def picker():
    from PySide6.QtCore import QEvent, QObject, Qt, QTimer
    from PySide6.QtWidgets import QApplication
    from autoclip_studio.ui.clips_view import FramePickerDialog

    path = fixture()
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    dialog = FramePickerDialog(path, 22, 1)
    dialog.show()
    requests = 0
    scheduled = 0.
    last_tick = perf_counter()
    targets = []
    final_times = []
    paint_times = []
    pending_paint = None
    class PaintObserver(QObject):
        def eventFilter(self, _object, event):
            nonlocal pending_paint
            if event.type() == QEvent.Type.Paint and pending_paint is not None:
                paint_times.append((perf_counter() - pending_paint) * 1000)
                pending_paint = None
            return False
    observer = PaintObserver(dialog)
    dialog.preview.installEventFilter(observer)
    digests = []
    heartbeat = []
    old = dialog.preview.set_thumbnail
    def received(image, *args, **kwargs):
        nonlocal pending_paint
        old(image, *args, **kwargs)
        if image is not None and requests and requests % 7 == 0 and len(final_times) < requests // 7:
            pending_paint = scheduled
            final_times.append((perf_counter() - scheduled) * 1000)
            digests.append(hashlib.sha256(image.constBits()).hexdigest())
            QTimer.singleShot(25, send)
    dialog.preview.set_thumbnail = received

    def beat():
        nonlocal last_tick
        now = perf_counter()
        if requests:
            heartbeat.append((now - last_tick) * 1000)
        last_tick = now

    def send():
        nonlocal scheduled, requests
        if requests == 140:
            dialog.close()
            QTimer.singleShot(100, app.quit)
            return
        if requests % 7 == 0:
            dialog.slider.setSliderDown(True)
        if requests % 7 == 6:
            scheduled = perf_counter()
        value = 5 + ((requests * 113 + 17) % 419)
        targets.append(value)
        requests += 1
        dialog.slider.setValue(value)
        if requests % 7:
            QTimer.singleShot(5, send)
        else:
            dialog.slider.setSliderDown(False)

    timer = QTimer()
    timer.setTimerType(Qt.TimerType.PreciseTimer)
    timer.timeout.connect(beat)
    timer.start(10)
    QTimer.singleShot(250, send)
    QTimer.singleShot(180_000, app.quit)
    app.exec()
    assert len(final_times) == len(paint_times) == 20, (final_times, paint_times)
    print(json.dumps({"paint_ms_median_p95": summary(paint_times), "final_delivery_ms_median_p95": summary(final_times), "heartbeat_interval_ms_median_p95": summary(heartbeat),
        "heartbeat_max_ms": round(max(heartbeat), 2), "final_hashes": digests, "final_ticks": targets[6::7]}))

if stage == "picker":
    picker()
```

</details>

<details>
<summary>render_bench.py</summary>

```python
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
from time import perf_counter

repo, root, name = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
sys.path.insert(0, str(repo))
os.environ["AUTOCLIP_DATA_DIR"] = str(root / ("render-data-" + name))
from autoclip_studio import pipeline
from autoclip_studio.config import SettingsStore
from autoclip_studio.database import Database
from autoclip_studio.models import Highlight, ProjectOptions
from autoclip_studio.process import ProcessManager, find_media_tool

source = root / "pipeline-fixture.mp4"
if not source.exists():
    ProcessManager().run([find_media_tool("ffmpeg"), "-hide_banner", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=18",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=18",
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "60", "-pix_fmt", "yuv420p",
        "-c:a", "aac", source])
srt = root / "pipeline-fixture.srt"
srt.write_text("\n\n".join(f"{i+1}\n00:00:{i*3:02},200 --> 00:00:{i*3+2:02},500\nCaption for project clip {i+1}" for i in range(5)), encoding="utf8")
highlights = [Highlight(3*i, 3*i+2.7, f"Example {i+1}", "", "", 80) for i in range(5)]
pipeline.select_highlights = lambda *args, **kw: highlights
pipeline.generate_clip_thumbnail = lambda *args, **kw: (_ for _ in ()).throw(RuntimeError("disabled for render benchmark"))

class Recorder(ProcessManager):
    def __init__(self):
        super().__init__()
        self.source_probes = []
        self.output_probes = []
    def run(self, command, **kw):
        if Path(command[0]).stem != "ffprobe":
            return super().run(command, **kw)
        metrics = self.source_probes if Path(command[-1]).resolve() == source.resolve() else self.output_probes
        start = perf_counter()
        try:
            return super().run(command, **kw)
        finally:
            metrics.append(round((perf_counter()-start)*1000, 2))

results = []
for i in range(4):
    run = root / ("run-" + name) / str(i)
    run.mkdir(parents=True,exist_ok=True)
    db = Database(run/"db.sqlite")
    settings = SettingsStore(run/"settings.json")
    settings.data["hardware_encoding"] = False
    settings.api_key = lambda *_: ""
    opts = ProjectOptions(str(source), clip_count=5, resolution="360x640", face_tracking=False,
                          srt_path=str(srt), cache_enabled=False, output_dir=str(run/"output"))
    manager = Recorder()
    observed = []
    start = perf_counter()
    clips = pipeline.Pipeline(db, settings, manager).run(db.create_project(str(source), asdict(opts)),
            opts, lambda value,msg: observed.append((value,msg)))
    elapsed = (perf_counter()-start)*1000
    results.append({"ms":round(elapsed,2),"src_probe_ms": manager.source_probes,"output_probe_ms":manager.output_probes,
        "hashes":[hashlib.sha256(c.path.read_bytes()).hexdigest() for c in clips],
        "duration":[c.duration for c in clips], "observed":observed})
print(json.dumps(results))
```

</details>

<details>
<summary>caption_bench.py</summary>

```python
import hashlib
import json
from pathlib import Path
import statistics
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

repo, case = sys.argv[1:]
sys.path.insert(0, repo)
from autoclip_studio.captions import TEMPLATES, write_ass
from autoclip_studio.models import Highlight, Segment, Transcript, Word

words = "A quick hook with caf\u00e9 and Indonesian tanya-jawab before the next turn.".split()
transcript = Transcript(45, "en", [
    Segment(i * 3, i * 3 + 2, " ".join(words),
        [Word(i * 3 + j * .16, i * 3 + (j+1) * .16, word) for j, word in enumerate(words)]
        if i % 2 else [])
    for i in range(15)
])
highlight = Highlight(0, 45, "Caption test", "", "", 85)
with TemporaryDirectory() as temporary:
    output = Path(temporary) / "captions.ass"
    warm = []
    hashes = {}
    first = None
    reports = []
    kwargs = {"on_qc": reports.append} if case == "qc" else {}
    for i in range(20):
        for template in TEMPLATES:
            start = perf_counter()
            write_ass(transcript, highlight, output, (1080,1920), template, fps=29.97, **kwargs)
            elapsed = (perf_counter()-start)*1000
            if first is None:
                first = elapsed
            if i:
                warm.append(elapsed)
            hashes[template] = hashlib.sha256(output.read_bytes()).hexdigest()
    warm.sort()
    print(json.dumps({"first_ms":round(first,3),"median_ms":round(statistics.median(warm),3),
        "p95_ms":round(warm[int(len(warm)*.95)-1],3),"samples":len(warm),"hashes":hashes,
        "reports":[len(result) for result in reports[-len(TEMPLATES):]]}))
```

</details>

<details>
<summary>refresh_bench.py</summary>

```python
import cProfile
import json
import math
import os
from pathlib import Path
import pstats
import shutil
import statistics
import sys
from time import perf_counter

repo, root = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(repo))
os.environ["AUTOCLIP_DATA_DIR"] = str(root / "profile-refresh-data")
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from autoclip_studio.gui import MainWindow
from autoclip_studio.models import ProjectOptions
from dataclasses import asdict

app = QApplication([])
win = MainWindow()
win.resize(1280, 850)
win.show()
win.show_page(win.PAGE_CLIPS)
app.processEvents()
db = win.database
output = root / "refresh-media"
output.mkdir(exist_ok=True)
clip_src = root / "pipeline-fixture.mp4"
thumb = QImage(360, 640, QImage.Format.Format_RGB888)
thumb.fill("#203060")
ids = []
for i in range(100):
    p = db.create_project(f"fixture-{i}.mp4", asdict(ProjectOptions(f"fixture-{i}.mp4", project_name=f"Project {i}")))
    db.update_project(p, status="completed", progress=100)
    for j in range(2):
        idx = i * 2 + j
        path = output / f"{idx:03}.mp4"
        jpg = path.with_suffix(".jpg")
        if idx % 10:
            if not path.exists():
                os.link(clip_src, path)
            assert thumb.save(str(jpg), "JPG")
        db.add_clip(p, str(path), f"Captioned clip {idx}", "Hook", "Description", 80, 2.7,
                    thumbnail_path=str(jpg), thumbnail_raw_path=str(jpg))
    ids.append(p)
db.update_project(ids[-1], status="processing", progress=48, stage="Rendering")
clip_id = db.clips()[0]["id"]
start = perf_counter()
win.refresh_all()
app.processEvents()
print(f"first populated refresh with events ms {1000*(perf_counter()-start):.2f}", file=sys.stderr)
def stats(rows):
    rows = sorted(rows)
    return [round(statistics.median(rows),2),round(rows[math.ceil(.95*len(rows))-1],2)]
results = {}
for case in ("stable", "queue-changed", "clip-changed"):
    win.show_page(win.PAGE_QUEUE if case == "queue-changed" else win.PAGE_CLIPS)
    app.processEvents()
    profile = cProfile.Profile()
    values, final = [], []
    for i in range(20):
        if case == "queue-changed":
            db.update_project(ids[-1], stage=f"Stage {i}")
        if case == "clip-changed":
            assert db.rename_clip(clip_id, f"Updated clip {i}")
        start = perf_counter()
        win.refresh_all()
        values.append((perf_counter()-start)*1000)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        final.append((perf_counter()-start)*1000)
    for i in range(5):
        if case == "queue-changed":
            db.update_project(ids[-1], stage=f"Profile stage {i}")
        if case == "clip-changed":
            db.rename_clip(clip_id, f"Profile clip {i}")
        profile.runcall(win.refresh_all)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
    funcs=pstats.Stats(profile).stats
    wanted={"refresh_all", "_rebuild_cards", "_rebuild_rows", "set_data", "_sorted_filtered", "_filtered_sorted_projects",
            "_clip_status", "projects", "clips", "<built-in method nt.stat>"}
    levels=[(Path(file).name, line, name, int(n), round(c*1000,1))
            for (file,line,name),(prim,n,self_time,c,callers) in funcs.items() if name in wanted]
    results[case]={"refresh_ms_median_p95":stats(values),"with_events_ms_median_p95":stats(final),"profile_calls_cumulative_ms":levels}
win.close()
print(json.dumps(results))
```

</details>

<details>
<summary>render_smoke.py</summary>

```python
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from autoclip_studio.media import probe
from autoclip_studio.models import Highlight, Segment, Transcript
from autoclip_studio.process import CancelledError, ProcessManager, find_media_tool
from autoclip_studio.rendering import render_clip, source_metadata

with TemporaryDirectory(prefix="p0-b-smoke-") as temporary:
    root = Path(temporary)
    source = root / "source.mp4"
    generator = ProcessManager()
    generator.run([find_media_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=30",
        "-f", "lavfi", "-i", "sine=frequency=500:duration=30",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", source])
    metadata = source_metadata(source, generator)
    highlight = Highlight(0, 30, "Smoke", "", "", 80)
    transcript = Transcript(30, "en", [Segment(0, 2, "Test the structured render progress.")])
    for hardware in (False, True):
        manager = ProcessManager()
        values = []
        key = "hardware" if hardware else "cpu"
        output = root / f"{key}.mp4"
        duration = render_clip(source, highlight, transcript, output, root / key,
            (540,960), "9:16", False, True, "Impact", hardware, manager, print,
            metadata=metadata, on_encode_progress=values.append)
        assert len(values) >= 2 and values == sorted(set(values)) and all(0 < value < 1 for value in values), values
        streams = probe(output, manager)["streams"]
        assert (streams[0]["codec_name"], streams[0]["width"], streams[0]["height"]) == ("h264",540,960)
        assert streams[1]["codec_name"] == "aac" and 29.9 <= duration <= 30.1
        assert not manager._processes
        print(key,"duration",duration,"events",values)

    manager = ProcessManager()
    preserved = root / "cancelled.mp4"
    preserved.write_bytes(b"previous output")
    try:
        render_clip(source, highlight, transcript, preserved, root / "cancel",
            (540,960), "9:16", False, False, "Impact", False, manager, print,
            metadata=metadata, on_encode_progress=lambda fraction: manager.cancel())
    except CancelledError:
        assert preserved.read_bytes() == b"previous output"
        assert not list(root.glob(".render-*")) and not manager._processes
        print("Cancellation preserved the old output and released the owned FFmpeg process.")
    else:
        raise AssertionError("Expected FFmpeg cancellation")
```

</details>
