# Verification results

Windows source runtime, Python 3.12.16 and PySide6 6.8.3. Desktop scaling was 125%.

| Status | Command or scenario | Result |
| --- | --- | --- |
| PASS | Baseline source startup through main.main | Project opened as the default route with its nested Link and Local modes. The application exited with code 0. |
| PASS | Baseline and final .venv\Scripts\python.exe -m tests.integration_smoke | Native NVENC rendered and validated a 6.30 s clip with captions. |
| PASS | CPU variant of tests.integration_smoke.main | Overrode only runtime encoder availability in the smoke process. The existing CPU render also produced and validated a 6.30 s clip. |
| PASS | .venv\Scripts\python.exe -m pytest -v --tb=short tests/test_manual_clipping.py tests/test_project_workspace.py | 9 passed. Includes normal Project entry, both workflows, range validation, active clip editing, zoom and pan, state retention and scoped shortcuts. |
| PASS | .venv\Scripts\python.exe -m tests.manual_clipping_native_smoke | Source launch and close, preview in both orientations, speed/mute control availability, seek, playback, fullscreen return, invalid source recovery, selection, Editing Setup and back, Settings, Queue, Clips, and light/dark captures. Opened a 1:00:10 fixture and sought to 59:59. After 20 tab switches the player instance was reused, RSS rose 11.78 MiB and the thread count went from 70 to 69. This is a short smoke sample. |
| PASS | Native Windows pytest for test_player_audio.py, test_dependencies.py and test_provider_reliability.py | 18 passed using a fresh AUTOCLIP_DATA_DIR. |
| PASS | Fresh-profile pytest for test_local_and_srt.py | 7 passed. |
| PASS | Fresh-profile pytest for test_queue_workspace.py and test_generated_clips_bulk.py | 8 passed. |
| PASS | Fresh-profile pytest for test_theme_system.py and, separately, test_persistent_settings.py | 4 and 7 passed. |
| PASS | Fresh-profile pytest for test_download_recovery.py and test_startup_and_downloader.py | 29 passed, 1 skipped. |
| PASS | Fresh-profile pytest for test_floating_sidebar_navigation.py | 1 passed. |
| MIXED | test_navigation_naming_and_wheel_protection.py | All 3 assertions passed in the baseline and native Windows comparisons. An offscreen branch run reported 3 passes and returned a nonzero process status after the summary. |
| PASS | .venv\Scripts\python.exe -m compileall -q main.py autoclip_studio tests/test_manual_clipping.py tests/manual_clipping_native_smoke.py | Syntax and import entry points verified. The project has no configured standalone lint or type-check command. |
| PRE-EXISTING ISSUE | tools\uv.exe pip check --python .\.venv\Scripts\python.exe | Duplicate installed distribution metadata for PySide6, Qt Essentials, Qt Addons, Shiboken and yt-dlp. Runtime Qt imported as 6.8.3. The Python environment initially lacked pytest, so its repository-pinned version was installed with the bundled uv. |
| PRE-EXISTING ISSUE | test_new_project_ui_tabs_and_srt_import with the existing application profile | The test requires a default clip count of 3 but reads the saved value of 10. Reproduced on baseline dd724b5 and the branch. It passes using a fresh AUTOCLIP_DATA_DIR. |
| PRE-EXISTING ISSUE | Fresh-profile .venv\Scripts\python.exe -m pytest -x -vv --tb=short tests/test_ui_theme.py | On both baseline dd724b5 and the branch, 3 passed and the splash font test failed with Poppins 400 at 13 px instead of 700 at 24 px. This failure appears in module order. The same test passes when run alone. |
| PRE-EXISTING ISSUE | Forced offscreen player test on Windows | Both baseline and branch raised an access violation in vector_text._glyph_outline from the existing Generated Clips preview. Native Qt is the applicable backend for this regression. |
| BLOCKED | Native macOS validation | This host is Windows. Apple Silicon hardware is needed for native AVFoundation playback and the Mac UI comparison. |
| NOT RUN | Physical source file larger than 1.8 GB and fresh OneDir or macOS packaging builds | The long-duration fixture has a small payload. This change leaves packaging configuration alone. |

The initial unfiltered baseline pytest and the combined regression run were stopped after the individual regression groups and baseline comparisons. There is no full-suite pass. The isolated commands above are the completed evidence.

During development the first tab container temporarily clipped the AI form at minimum width. The final native tab bar and stacked container passed the existing narrow Project regression. Switching the embedded video surface itself into fullscreen also mispositioned the native child surface on Windows. The final shared fullscreen window passed source playback and return-to-preview checks.

## Phase 1 verification

Windows source runtime with bundled FFmpeg/FFprobe. See PERFORMANCE.md for input sizes, resource sampling, and the limits of the benchmark.

| Status | Command or scenario | Result |
| --- | --- | --- |
| PASS | .venv\Scripts\python.exe -m pytest tests/test_manual_clipping.py tests/test_project_workspace.py on 6cf4e1d | 9 baseline tests passed. |
| PASS | .venv\Scripts\python.exe -m pytest -s -x tests/test_manual_media_export.py | 18 passed. Includes real media ordering, 240 decoded montage frames, two exported AAC tracks, a 250 ms offset-audio check within 50 ms, FFmpeg failure, saved snapshot retry, cancellation, cleanup, hardware and software paths. |
| PASS | .venv\Scripts\python.exe -m tests.manual_clipping_native_smoke | Windows desktop at 125%. Includes two aspect ratios, playback rates reported by Qt, decoded forward/back stepping, thumbnails, waveform, failed import recovery, project relink, Queue Both export and three Generated Clips, long-source seek and shutdown. |
| PASS | Fresh-profile pytest for Manual Clipping, media export, Project, Queue, Generated Clips and Local/SRT test modules | 32 passed at the integration checkpoint. The media suite was subsequently expanded. |
| PASS | Final pytest for tests/test_manual_media_export.py, tests/test_queue_workspace.py and tests/test_generated_clips_bulk.py | 26 passed. |
| PASS | Fresh-profile pytest for tests/test_startup_and_downloader.py, tests/test_dependencies.py, tests/test_provider_reliability.py, tests/test_process.py and tests/test_download_recovery.py | 45 passed, 1 skipped. |
| PASS | Native Windows pytest for tests/test_player_audio.py | 3 passed. |
| PASS | .venv\Scripts\python.exe -m tests.integration_smoke | Existing NVENC render and MP4 verification passed. |
| PRE-EXISTING ISSUE | Windows offscreen Qt typography tests | Phase 0 reproductions of splash-font mismatch and vector-text access violation are recorded above. Global typography and Qt versions stay outside Phase 1. |
| BLOCKED | Apple Silicon, AVFoundation and VideoToolbox validation | Windows host only. |
| NOT RUN | Full repository suite, sustained large-file workloads, fresh packaging builds and physical audio-device listening | Targeted regression tests, verified audio streams and the native desktop smoke supply the available evidence. |

Fixes found by tests include explicit multi-audio concat mapping, preroll for unindexed TS, cancellation assertions at real FFmpeg progress, asynchronous waveform reduction through the managed FFmpeg process, and source-video specs displayed on manual Queue rows. Generated manual rows display an unscored marker and do not enter the score average.
