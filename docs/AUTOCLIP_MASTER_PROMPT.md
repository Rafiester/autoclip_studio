# AutoClip Studio — Master AI Development Context

> **Purpose:** This document is the authoritative, self-contained technical knowledge base and operational instruction set for AI coding assistants (ChatGPT, Gemini, Claude, Codex, and agentic tools) working on **AutoClip Studio**. Read this document thoroughly before designing, proposing, or implementing any change.
>
> **Important Rule:** *Never assume undocumented functionality exists. Always verify the actual implementation in the repository source code before modifying or extending it.*

---

## 1. Project Identity & Overview

| Attribute | Verified Value |
| --- | --- |
| **Product Name** | **AutoClip Studio** |
| **Version** | `1.0.0` (`pyproject.toml`, `packaging/AutoClipStudio.iss`) |
| **Application Type** | Local-first native desktop application (Python 3.12 + PySide6 / Qt6 + FFmpeg) — **not** Electron / Node.js |
| **Supported Operating Systems** | **Windows 11 x86-64** (primary verified host) and **macOS 13+ Apple Silicon (ARM64)** |
| **Unsupported Targets** | WSL, Docker, Intel macOS (unverified/outside supported desktop workflow) |
| **Windows AppUserModelID** | `AutoClip.Studio` (`autoclip_studio/app_identity.py`) |
| **macOS Bundle Identifier** | `com.autoclip.studio` (`autoclip_studio/app_identity.py`) |
| **License Status** | No repository-wide license file. Bundled Poppins fonts use SIL OFL 1.1; adapted caption QC uses MIT attribution; third-party dependencies retain their respective licenses (`docs/THIRD_PARTY_NOTICES.md`). |

**What AutoClip Studio Does:**
AutoClip Studio is a local-first desktop video clipping studio that turns long local recordings (MP4, MOV, MKV, WebM, MPEG-TS, etc.) and YouTube videos into ranked, reframed, captioned vertical shorts—and provides an integrated **Manual Clipping & Automated Editing** workspace for selecting exact moments from long recordings with gaming subtitles, visual effects, transitions, local sound effects/overlays, and an optional **AI Comedy Director**, plus a **Publishing Studio** targeting Facebook Reels.

Core local workflows (**Smart Detection** and **Manual Clipping**) operate completely offline after dependency/model setup with zero API keys required. External AI providers (Google Gemini, OpenAI, or custom OpenAI-compatible endpoints) and Facebook Reels publishing are strictly opt-in.

---

## 2. Product Vision & Scope

### Target Use Cases
1. **Podcast / Interview / Long-Form Auto-Clipping:** Ingest a local recording or YouTube URL, transcribe locally (or load SRT/YouTube captions), detect viral/high-engagement highlights, track the active speaker in a 9:16 portrait crop, burn animated captions, and export validated MP4s.
2. **Gaming & Creator Manual Clipping:** Scrub long recordings (including multi-track audio and MPEG-TS streams), mark multiple exact clip ranges, cut losslessly or precisely, generate selected-range multi-speaker gaming subtitles, apply deterministic visual FX/transitions/overlays/SFX (manually or via an opt-in AI Comedy Director), and export individual or combined clips.
3. **Local Clip Management & Direct Reels Publishing:** Preview generated clips natively, pick custom frame thumbnails, manage disk/cache footprint safely, and draft/upload/schedule vertical 9:16 Reels to authorized Facebook Pages.

### Explicit Non-Goals (Intentional Scope Boundaries)
- **Not a full nonlinear video editor (NLE):** No arbitrary multi-track keyframe timelines, node compositors, or heavy timeline render caches.
- **No generative media synthesis:** Does not generate AI images, videos, or audio (uses 13 bundled CC0-1.0 assets + user local Asset Library only).
- **No game-specific hooks or heavy CV stacks:** No OCR, YOLO, or game telemetry hooks in Manual Clipping.
- **No agent-framework bloat:** No LangChain, CrewAI, AutoGen, or vector databases.
- **Workflow separation:** Existing **AI Auto Clipping** (`pipeline.py`, `captions.py`) and **Manual Clipping** (`manual_*.py`, `manual_ai_director/`) remain cleanly decoupled while sharing `SettingsStore`, `ProcessManager`, `Database`, `PipelineWorker`, Queue, and Generated Clips.

---

## 3. Core User Workflows

1. **First-Run Bootstrap & Dependency Management:**
   - Native launcher (`AutoClip Studio.exe` on Windows, `AutoClip Studio.app` on macOS) acquires the single-instance session gate, shows a compact native splash, and headlessly bootstraps Tier-1 GUI dependencies (`uv`, Python 3.12, `PySide6`, core UI packages) via `scripts/setup.py --bootstrap-gui`.
   - Heavy media tools (`FFmpeg`, `yt-dlp`), optional acceleration (`CUDA/Purfview`, `MLX`, `YuNet`), and Whisper models are inspected and managed lazily in **Settings → Dependencies** (`DependencyManagerView`). Missing tools trigger a dismissible banner in `MainWindow` and lazy pre-action checks.
2. **AI Auto Clipping (`Project → AI Auto Clipping` tab):**
   - Import local file or paste YouTube URL (progressive preview via direct CDN thumbnail + oEmbed in ~0.85–1.06 s).
   - Select detection mode (**Smart Detection**, **AI Analysis**, **Most Replayed**, or **Hybrid Analysis**), clip count/duration, framing mode/style, aspect ratio/resolution, caption template/positioning, and optional external SRT or YouTube subtitles.
   - Submit job → serialized in **Processing Queue** → inspect results in **Generated Clips**.
3. **Manual Clipping & Automated Editing (`Project → Manual Clipping` tab):**
   - Step 1 (Workspace & Timeline): Load local recording (including MPEG-TS), scrub/frame-step via Qt Multimedia + PyAV, click to anchor and Shift-click to mark each range, and use Add Selection to commit with undo/redo. Selected Clips and the player sit above a resizable full-width timeline. Choose Proceed to Editing to configure Clean Cut or an Editing Preset.
   - Step 2 (Optional Subtitles & Speakers): Run selected-range Whisper transcription, assign multi-track/manual speakers, refine in **Subtitle Review** with interactive + exact FFmpeg/libass frame previews.
   - Step 3 (Optional AI Comedy Director): Opt-in `Manual`, `Text Analysis`, or consent-gated `Visual Context` (`<= 480p` frames) to propose structured edits into the Phase 3 plan.
   - Step 4 (Editing Review & Export): Review/approve effects, transitions, overlays, and SFX with short cached FFmpeg previews, then submit to the shared Queue for Individual, Combined, or Both export into **Generated Clips**.
4. **Clip Library, Thumbnails & Publishing (`Generated Clips` & `Publishing Studio`):**
   - Play clips in `ClipDetailPlayerPanel`, rename/export/delete (OS Trash), pick custom thumbnails via background-decoded `FramePickerDialog`, or hand off one/many clips directly into **Publishing Studio → Facebook** to compose captions/hashtags, schedule via calendar/Auto Schedule, upload via Graph API `v27.0`, and reconcile remote status.

---

## 4. Technical Architecture

### High-Level Layered Architecture

```text
Native Launcher (C# WinForms + Job Object | Objective-C Cocoa ARM64)
  └─> main.py (DesktopInstance single-instance lock, runtime_paths env, splash handoff)
        └─> autoclip_studio/gui.py (MainWindow — PySide6 UI Thread)
              ├─ Sidebar Navigation (Project, Queue, Generated Clips, Publishing Studio, Caption Templates, Settings Modal)
              ├─ SettingsStore (config.py → settings.json + OS Keyring)
              ├─ Database (database.py → SQLite WAL: projects & clips tables)
              ├─ StorageService (storage.py → cache/output inventory & cleanup holds)
              ├─ FacebookPublishingService (publishing.py + facebook_api.py → background upload/reconcile thread)
              └─ QThread + PipelineWorker (worker.py)
                    ├─ AI Auto Clipping: Pipeline (pipeline.py)
                    │    ├─ Ingest & Validation (media.py, youtube_metadata.py, youtube_auth.py, heatmap.py)
                    │    ├─ Speech / Subtitles (subtitles.py, youtube_subtitles.py, transcription.py, speech_engine.py)
                    │    ├─ Highlight Selection (smart_detection.py, highlights.py, providers.py)
                    │    ├─ Framing & Director (smart_reframe.py, auto_director.py, tracking.py)
                    │    └─ Captions & Render (captions.py, caption_qc.py, rendering.py, thumbnails.py)
                    └─ Manual Clipping Export: export_manual (manual_export.py)
                         ├─ Project/Media/Files (manual_project.py, manual_media.py, manual_files.py)
                         ├─ Selected-Range Subtitles (manual_transcription.py, manual_speakers.py, manual_subtitles.py, manual_subtitle_renderer.py)
                         ├─ AI Comedy Director (manual_ai_director/* → providers.py)
                         └─ Deterministic 6-Layer Compiler (manual_editing_plan.py, manual_assets.py, manual_ffmpeg_compiler.py)
                    └─ ProcessManager (process.py → Windows Job Object / POSIX process group subprocess ownership)
```

### Architectural Boundaries & Concurrency Rules
- **Single-Instance Desktop Session:** `DesktopInstance` (`app_identity.py`) acquires a per-user Windows Named Mutex + Activation Event or POSIX `flock` + `activate` marker file before creating splash/windows. Redundant launches activate the existing window (including when busy or minimized) and exit `0`.
- **UI Thread vs. Workers:** All media probing, downloading, transcription, AI network calls, tracking, FFmpeg rendering, frame picking, thumbnail generation, dependency checks, and Facebook uploads run off the Qt UI thread (`PipelineWorker` on `QThread`, `FunctionThread`, `QThreadPool`, or dedicated service threads).
- **Sequential Job Queue:** `MainWindow.dispatch_next_queued_job()` runs one active `PipelineWorker` at a time to prevent CPU/GPU/VRAM contention between Whisper inference and FFmpeg encoding.
- **Subprocess Ownership:** Every external tool (`ffmpeg`, `ffprobe`, `yt-dlp`, `faster-whisper-xxl.exe`) MUST execute through `ProcessManager` (`process.py`), which binds children to a `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` Windows Job Object or a POSIX session (`start_new_session=True`, `os.killpg`) so cancellation and app exit never orphan child processes.
- **Error Handling & Redaction:** Subprocess/provider/network errors pass through `diagnostics.redact()` / `facebook_api.redact_secrets()` before logging or UI display. `ProcessManager.cancel(background=True)` terminates active subprocess trees asynchronously so UI cancellation never freezes; `model_initialization()` guards synchronous CTranslate2/MLX native model loads.

---

## 5. Repository Structure

| Path | Role & Key Files |
| --- | --- |
| `main.py` | Application entry point: sets macOS `QT_MEDIA_BACKEND=darwin`, configures `runtime_paths`, acquires `DesktopInstance`, handles splash handoff, invokes `gui.run()`, and handles Windows frozen DLL-detach exit (`TerminateProcess` on frozen Windows after clean drain). |
| `autoclip_studio/` | Core application package (~101 Python modules across core, `manual_ai_director/`, and `ui/`). |
| `autoclip_studio/gui.py` | `MainWindow` (~4,200 lines): navigation shell, queue dispatch, worker signal wiring, missing-dependency banner, preview panel mounting, shutdown gating. |
| `autoclip_studio/pipeline.py` & `worker.py` | Sequential Auto Clipping orchestration (`Pipeline.run`) and `PipelineWorker` / `FunctionThread` Qt threading bridge (also dispatches `manual_export`). |
| `autoclip_studio/config.py`, `database.py`, `models.py` | `SettingsStore` (schema v2 + keyring), `Database` (SQLite WAL), core dataclasses (`Word`, `Segment`, `Transcript`, `Highlight`, `ProjectOptions`, `RenderedClip`). |
| `autoclip_studio/paths.py` & `runtime_paths.py` | Centralized `DATA_ROOT` and `RUNTIME_ROOT` (`runtime/python`, `runtime/venv`, `runtime/tools`, `runtime/models`, `runtime/cache`, `runtime/temp`) with legacy `.venv`/`.runtime`/`tools` fallbacks. |
| `autoclip_studio/process.py`, `platform_utils.py`, `app_identity.py`, `diagnostics.py` | Subprocess lifecycle (`ProcessManager`, `find_media_tool`), OS helpers, single-instance lock & AppUserModelID/Bundle ID, structured logging & secret redaction. |
| `autoclip_studio/media.py`, `download_state.py`, `heatmap.py`, `youtube_*.py` | FFprobe media probing/validation, `yt-dlp` resumable downloading, YouTube replay heatmap parsing, fast oEmbed+CDN metadata preview, browser-cookie auth, YouTube subtitle import. |
| `autoclip_studio/transcription.py`, `speech_engine.py`, `subtitles.py` | Faster-Whisper / Purfview XXL / MLX Whisper backends, CUDA VRAM policy, A/V timeline alignment, SRT parsing, transcript caching. |
| `autoclip_studio/smart_detection.py`, `highlights.py`, `providers.py` | Deterministic no-key highlight scorer, AI/Hybrid/Replay highlight orchestration, resilient HTTP `AIProvider` (Gemini, OpenAI, Custom + `complete_with_meta()`). |
| `autoclip_studio/smart_reframe.py`, `auto_director.py`, `tracking.py` | Multi-person active speaker detection (YuNet ONNX + Haar cascade fallback), audio VAD envelope, cinematic Auto Director crop state machine, FFmpeg crop expression builder. |
| `autoclip_studio/captions.py`, `caption_qc.py`, `caption_preview.py`, `rendering.py`, `thumbnails.py` | 12 animated ASS caption templates, platform safe areas, OpenReel-derived advisory QC, FFmpeg NVENC/VideoToolbox/libx264 encoder with staged validation, background frame/thumbnail extraction. |
| `autoclip_studio/manual_*.py` | Manual Clipping backend: `manual_project.py`, `manual_media.py`, `manual_files.py` (schema v1–v4), `manual_export.py`, `manual_subtitles.py`, `manual_transcription.py`, `manual_speakers.py`, `manual_subtitle_renderer.py`, `manual_editing_plan.py`, `manual_assets.py`, `manual_ffmpeg_compiler.py`. |
| `autoclip_studio/manual_ai_director/` | Phase 4 AI Comedy Director: `policies.py`, `prompts.py`, `context_builder.py`, `provider_adapter.py`, `parser_validator.py`, `compiler.py`, `cache.py`, `service.py`. |
| `autoclip_studio/publishing.py`, `facebook_api.py` | Production `FacebookPublishingService` (durable v2 queue/store, background worker, reconciliation) + Meta Graph API `v27.0` client + `FacebookCredentialStore` + isolated `MockPublishingService`. |
| `autoclip_studio/storage.py`, `clip_cleanup.py`, `performance.py`, `dependencies.py`, `project_naming.py` | Storage/cache scanner & OS Trash cleanup with publishing/queue holds, hardware capability cache & Eco/Balanced/Turbo profiles, lazy dependency/model inspector & installer. |
| `autoclip_studio/ui/` | PySide6 widgets: `theme.py`, `style.py`, `vector_text.py`, `icons.py`, `dropdown.py`, `motion.py`, `components.py`, `sidebar.py`, `splash.py`, `project_workspace.py`, `queue_workspace.py`, `clips_workspace.py`, `clips_view.py`, `caption_library.py`, `publishing_*.py`, `settings_dialog.py`, `dependency_view.py`, `speech_view.py`, `performance_view.py`, `storage_view.py`, `download_view.py`, `heatmap_view.py`, `local_preview.py`, `youtube_*.py`, `log_view.py`, and `ui/manual_clipping/` (`workspace.py`, `timeline.py`, `timeline_media.py`, `preview.py`, `clips.py`, `editing.py`, `subtitle_review.py`, `editing_review.py`, `tasks.py`). |
| `autoclip_studio/assets/` | Official icons (`autoclip.ico`, `autoclip.icns`, `symbol.png`, `AutoClipTrans.png`), bundled Poppins OFL fonts (`fonts/poppins/`), Lucide icon assets, and `manual_library/` (13 CC0-1.0 graphics & SFX). |
| `packaging/` | Native Windows C# launcher (`launcher/Launcher.cs`, `SplashForm.cs`, `WindowsJob.cs`), macOS Objective-C launcher (`macos/Launcher.m`), PyInstaller spec (`AutoClipStudio.spec`), Inno Setup (`AutoClipStudio.iss`), build scripts (`build.py`, `build_macos.py`, `make_icon.py`, `make_icns.py`, `version_info.txt`, `requirements-build.txt`). |
| `scripts/` | Headless bootstrapper (`setup.py`), dependency manifest (`dependencies.json`, schema v2), `uv` manifest (`toolchain.json`), `secret_scan.py`, `packaging_installer_smoke.ps1`. |
| `tests/` | ~63 test modules covering unit, regression, UI, real-media FFmpeg, and smoke suites (`integration_smoke.py`, `full_pipeline_smoke.py`, `manual_clipping_*_smoke.py`). |
| `docs/` | Active documentation (`development/`, `guides/`, `manual-clipping/`, `research/`, `typography-refinement/`, `THIRD_PARTY_NOTICES.md`) and `archive/` (`HANDOFF_HISTORY.md`). |

---

## 6. Technology Stack & Dependencies

### Core Python Dependencies (`requirements.txt` & `pyproject.toml`)
- **Python:** `>=3.11,<3.13` (provisioned as **Python 3.12** via `uv` into `runtime/python` + `runtime/venv`).
- **UI Framework:** `PySide6==6.8.3` (Qt6 Widgets + Qt Multimedia).
- **Local Speech-to-Text:** `faster-whisper==1.2.1` (CTranslate2, Windows/CPU/CUDA) and `mlx-whisper==0.4.2` (`sys_platform == "darwin" and platform_machine == "arm64"`).
- **Media / Vision:** `av==15.1.0` (PyAV for frame-accurate inspection & bounded sampling), `opencv-python-headless==4.10.0.84` (face tracking, Haar cascades, YuNet ONNX, frame extraction), `yt-dlp>=2026.11.23`.
- **HTTP, Security & System:** `requests==2.32.5`, `keyring==25.6.0`, `platformdirs==4.3.8`, `psutil==7.2.2`, `nvidia-ml-py==13.615.71`, `pywin32==312` (Windows only), `pytest==8.3.5`.

### External Managed Binaries & Optional Components (`scripts/dependencies.json`)
- **`uv` (`>=0.13.10`):** Package & standalone Python bootstrapper (`runtime/tools/uv.exe` on Windows; `uv` on macOS).
- **`FFmpeg` & `FFprobe` (`>=9.1`):** Mandatory media engine with `libass` (`subtitles` filter) support. Windows downloads pinned Gyan essentials ZIP (`SHA-256` verified) to `runtime/tools/ffmpeg`; macOS supports Homebrew `ffmpeg-full`.
- **Purfview Faster-Whisper-XXL (`faster-whisper-xxl.exe`):** Optional Windows-only standalone CTranslate2 CUDA CLI engine (auto-discovered from Subtitle Edit AppData or imported into `runtime/tools/speech-engines/`).
- **JavaScript Runtime (Deno / optional Node.js):** **Not an app runtime.** Optional external CLI (`deno.exe` bundled in Windows OneDir, `brew install deno` on macOS) used exclusively by `yt-dlp` for YouTube EJS signature/n-challenge solving.
- **YuNet ONNX (`face_detection_yunet_2023mar.onnx`):** Optional 232 KB 5-point facial landmark model (`runtime/models/`) enhancing active-speaker lip/face tracking; falls back cleanly to built-in OpenCV Haar cascades.
- **Whisper Models:** Managed in `runtime/models` (`tiny`, `base`, `small`, `medium`, `large-v2`, `large-v3`, `large-v3-turbo`, plus `small-q4` and `large-v3-turbo-q4` defined in `speech_engine.py`).

> **Clarification on Common Misconceptions:** AutoClip Studio does **not** use `whisper.cpp`, WhisperX/PyTorch alignment, Electron, or a Node.js backend. All desktop UI is PySide6, and local STT is Faster-Whisper / Purfview XXL / MLX Whisper.

---

## 7. Complete Feature Inventory

Status Legend: `Implemented` | `Partially Implemented` | `UI Only` | `Planned` | `Deprecated` | `Broken` | `Unverified`

| Feature | Status | Purpose & How It Works | Primary Modules | Dependencies & Limitations | Safe Extension Points |
| --- | --- | --- | --- | --- | --- |
| **Local & YouTube Media Ingest** | `Implemented` | Accepts local video files (including MPEG-TS) and YouTube URLs. Fast YouTube preview via concurrent CDN thumb + oEmbed (~0.85–1.06 s); resumable `yt-dlp` downloads with browser-cookie auth and rate-limit/auth states. | `media.py`, `download_state.py`, `youtube_metadata.py`, `youtube_auth.py`, `ui/local_preview.py`, `ui/youtube_preview.py` | Requires `ffprobe`; YouTube requires `yt-dlp` and often Deno/JS runtime. Live YouTube calls depend on upstream changes. | Extend `media.py` format/stream probes or `youtube_metadata.py` parsers; keep `ProcessManager` ownership. |
| **Smart Detection (No-Key Highlights)** | `Implemented` | Deterministic local highlight ranking combining Replay (30%), Speech (20%), Audio energy (15%), Hook phrases EN/ID (15%), Sentence boundaries (15%), and Scene changes (5%); redistributes missing signal weights; caches v4 results. | `smart_detection.py`, `heatmap.py` | Needs transcript/SRT; returns fewer clips if source lacks qualifying windows. | Tune/add signals in `smart_detection.py` while bumping `SMART_CACHE_VERSION`. |
| **AI & Hybrid Highlight Analysis** | `Implemented` | Sends chunked timestamped transcript (or optional Gemini video upload) to configured `AIProvider`; blends AI + YouTube replay scores in Hybrid mode; persists analysis checkpoint for retry/fallback to Smart Detection. | `highlights.py`, `providers.py`, `heatmap.py`, `pipeline.py` | Needs external API key/model; live provider semantic quality depends on chosen model. | Add provider presets in `config.py` / `providers.py`; preserve `ProviderError` categories and cooperative cancellation. |
| **Audience Replay ("Most Replayed")** | `Implemented` | Parses YouTube heatmap intensity curves to rank top audience-replayed intervals and visualizes curves in Project workspace. | `heatmap.py`, `ui/heatmap_view.py` | Requires valid YouTube replay data; offers explicit fallback when unavailable. | Extend peak segmentation in `heatmap.py`. |
| **Local Speech-to-Text (Multi-Engine)** | `Implemented` | Extracts speech via external SRT → YouTube subtitles → local Whisper (`Purfview XXL` CUDA on Windows, `Faster-Whisper` CPU/CUDA, `MLX Whisper` on Apple Silicon). Aligns audio/video stream offsets and caches transcripts. | `transcription.py`, `speech_engine.py`, `subtitles.py`, `youtube_subtitles.py`, `ui/speech_view.py` | Python CUDA requires CUDA 12/cuDNN 9 DLLs (falls back to CPU); macOS MLX unverified on Windows host. | Add engine adapters in `speech_engine.py` / `transcription.py`; include new options in transcript cache keys. |
| **Smart Reframing & Active Speaker Detection** | `Implemented` | Tracks faces (YuNet ONNX + multi-orientation Haar fallback), mouth motion, and audio VAD envelope; `Auto Director` computes eased pans/cuts across 6 modes and 3 pacing styles; caches framing plan v5. | `smart_reframe.py`, `auto_director.py`, `tracking.py` | Software OpenCV analysis; forward-decode optimization deferred to protect VFR parity. | Add styles in `auto_director.py` or framing modes in `smart_reframe.py` (bump cache version). |
| **Auto-Clipping Animated Captions & QC** | `Implemented` | 12 styled ASS templates with word-level animation, Precise/Readable sync profiles, TikTok/Reels/Shorts safe areas, face-box avoidance, and advisory OpenReel-derived QC diagnostics. | `captions.py`, `caption_qc.py`, `caption_preview.py`, `ui/caption_library.py` | Requires FFmpeg built with `libass`; system caption fonts optional. | Add templates to `TEMPLATES` in `captions.py`; keep QC advisory-only. |
| **Video Rendering Engine** | `Implemented` | Single-pass FFmpeg crop/scale/ASS encode with runtime-probed `h264_nvenc` / `h264_videotoolbox` and automatic `libx264` CPU fallback; staged temp export, FFprobe output validation, atomic publish, monotonic progress. | `rendering.py`, `process.py` | AMF/QSV advertised by FFmpeg but unverified; filters remain CPU-side while encode is GPU-accelerated. | Extend encoder probes or filter builders in `rendering.py`; never bypass staged validation. |
| **Manual Clipping — Timeline & Cutting (Ph 0–1)** | `Implemented` | Two-tab Project workspace (`AI Auto Clipping` + `Manual Clipping`), Qt playback + PyAV microsecond frame-stepping, multi-range Vegas-style selection, thumbnails + optional waveform, MPEG-TS support (bounded packet sampling & normalized timeline), undo/redo, lossless/precise Individual/Combined/Both export. | `manual_project.py`, `manual_media.py`, `manual_files.py`, `manual_export.py`, `ui/manual_clipping/*` | macOS MPEG-TS/AVFoundation playback unverified; 1.8 GB physical gameplay file unbenchmarked. | Extend `manual_project.py` / `manual_media.py`; preserve schema v1–v4 backward compatibility. |
| **Manual Clipping — Gaming Subtitles & Speakers (Ph 2)** | `Implemented` | Selected-range FFmpeg WAV extraction + Whisper reuse, 3-domain integer-ms timing, manual & multi-track speaker ID, 4 gaming presets, 8-lane layout, 8 libass animations, Subtitle Review UI with interactive + exact FFmpeg/libass frame preview. | `manual_subtitles.py`, `manual_transcription.py`, `manual_speakers.py`, `manual_subtitle_renderer.py`, `ui/manual_clipping/subtitle_review.py` | Optional neural speaker diarization (ONNX/sherpa/pyannote) is `Partially Implemented` / `Unverified` (honest unavailable probe + graceful fallback when no ONNX model installed). | Add presets/animations in `manual_subtitle_renderer.py`; keep independent from `captions.py`. |
| **Manual Clipping — Effects, Transitions, Assets & SFX (Ph 3)** | `Implemented` | Schema-validated `ManualEditingPlan`, 11 visual FX, 7 transitions (with subtitle overlap remapping), 5 editing presets, 13 bundled CC0-1.0 graphics/SFX + safe reference-based local Asset Library, headroom-safe SFX mixing/ducking, short cached previews, Editing Review UI. | `manual_editing_plan.py`, `manual_assets.py`, `manual_ffmpeg_compiler.py`, `ui/manual_clipping/editing_review.py` | macOS VideoToolbox runtime unverified for Phase 3 graphs. | Register new effects/transitions in `EFFECT_REGISTRY` / `TRANSITION_REGISTRY` + `manual_ffmpeg_compiler.py`. |
| **Manual Clipping — AI Comedy Director (Ph 4)** | `Implemented` *(Live LLM semantic test `Unverified`)* | Opt-in decision layer reusing `SettingsStore` + `AIProvider.complete_with_meta()` in `manual`, `text`, or consent-gated `visual` (`<= 480p`) mode; selected-range audio features + asset shortlisting; `<MEDIA_DATA>` injection defense; 2-stage validation; deterministic budgets/flash safety; Review-First & Auto Generate; offline schema v4. | `manual_ai_director/*`, `providers.py`, `ui/manual_clipping/editing.py`, `editing_review.py` | Verified on Windows with `MockDirectorProvider` + real FFmpeg/PySide6; live external LLM semantic test intentionally not run to avoid API spend; macOS unverified. | Extend prompts/policies in `manual_ai_director/policies.py` & `prompts.py`; keep deterministic enforcement in `compiler.py`. |
| **Processing Queue & Generated Clips Library** | `Implemented` | SQLite-backed durable queue with drag/reorder, pause/resume downloads, non-blocking cancellation, retry, analysis-only retry; Generated Clips gallery with inline player, fullscreen, background `FramePickerDialog`, rename, bulk actions, OS Trash deletion. | `database.py`, `ui/queue_workspace.py`, `ui/clips_workspace.py`, `ui/clips_view.py`, `thumbnails.py`, `clip_cleanup.py` | P0-D incremental card/row refresh optimization is profiled (`Planned`), not yet implemented; full rebuilds on 200-clip mutations take ~1.5–2.2 s. | Optimize `clips_workspace.py` / `queue_workspace.py` behind regression checks; keep SQLite transactions atomic. |
| **Publishing Studio (Facebook Reels)** | `Implemented` *(Live Page & Win native runtime `Unverified`)* | Multi-clip composition, per-clip captions/hashtags, timezone-aware calendar & Auto Schedule, Meta Graph API `v27.0` chunked `rupload`, remote scheduling (10 min–29 days), restart reconciliation, OS keyring token storage, storage cleanup holds. | `publishing.py`, `facebook_api.py`, `ui/publishing_*.py` | Requires authorized Meta Page Access Token (`pages_manage_posts`, `pages_read_engagement`); multi-user OAuth requires Meta App Review + backend (`Planned`); live Facebook Page upload & native Windows verification still pending. | Implement new platform services behind the `PublishingService` contract in `publishing.py`. |
| **Settings, Dependencies, Storage & Performance** | `Implemented` | Modal Settings dialog with 7 categories; lazy `DependencyManagerView` with inline progress & diagnostics; `StorageService` inventory + OS Trash cleanup; lifecycle-aware `Performance` profiles (`eco`, `balanced`, `turbo`) + thermal protection. | `config.py`, `dependencies.py`, `storage.py`, `performance.py`, `ui/settings_dialog.py`, `ui/dependency_view.py`, `ui/storage_view.py`, `ui/performance_view.py` | Pre-existing early-close crash (`0xC0000409`) if window closes mid-dependency scan (`Broken`/open defect). | Register new caches in `storage.py`'s `_PATTERNS` and new tools in `scripts/dependencies.json`. |
| **Legacy Standalone Setup Wizards & Gaming Mode** | `Deprecated` | Standalone `SetupWizard.cs`, macOS Cocoa setup wizard, and legacy "Gaming Mode" performance toggle were removed/ignored. | `config.py`, `performance.py`, `ui/dependency_view.py` | `--setup` now opens `MainWindow` directly on `settings.dependencies`. Do not revive standalone setup wizards. | Keep all dependency/setup UX inside `DependencyManagerView`. |

---

## 8. AI Analysis & Processing Pipeline

### 8.1 AI Auto Clipping Pipeline (`autoclip_studio/pipeline.py`)
1. **Prepare & Probe:** Validate local source or download YouTube source (`media.py`); capture immutable `source_metadata` snapshot once per job (`rendering.py`: dimensions, rotation, FPS/VFR heuristic, audio presence, duration) to avoid redundant per-clip `ffprobe` calls.
2. **Speech Acquisition (Strict Priority):**
   1. External `.srt` file (with optional `srt_offset_seconds`) via `subtitles.py`.
   2. YouTube subtitles (if enabled) via `youtube_subtitles.py` (cue-level timing).
   3. Local transcription via `transcription.py` + `speech_engine.py` (reusing transcript cache when valid).
3. **Highlight Detection:**
   - **Smart Detection (`smart_detection.py`):** Deterministic local scoring (`WEIGHTS = {replay: 30, speech: 20, audio: 15, phrase: 15, sentence: 15, scene: 5}`) with bilingual EN/ID hook/filler/hanging-end regexes; missing signals redistribute weight; cached under `highlights/smart-<sha256>.json` (`SMART_CACHE_VERSION = 4`).
   - **AI Analysis (`highlights.py` + `providers.py`):** Chunks transcript for configured `AIProvider` (`gemini`, `openai`, `custom`) with retry/backoff (`MAX_ATTEMPTS = 5`, `429`/`502`/`503`/`504` handling, optional `auto_fallback` across `fallback_models`) and optional Gemini video file upload (`multimodal=True`). Normalizes both JSON objects and top-level JSON arrays safely.
   - **Most Replayed / Hybrid:** Uses `heatmap.py` replay peaks alone or blends with AI scores via `ai_weight` (default `0.6`).
   - **Analysis Checkpoint & Recovery:** If AI analysis fails after media/transcript prep, the checkpoint is preserved so the user can retry analysis-only or switch to Smart Detection without redownloading/retranscribing.
4. **Reframe, Caption & Render Loop:** For each accepted `Highlight`, builds `FramingPlan` (`smart_reframe.py` + `auto_director.py`), writes ASS captions (`captions.py`) with advisory QC (`caption_qc.py`), encodes/validates/atomically publishes MP4 (`rendering.py`), generates thumbnails (`thumbnails.py`), inserts SQLite clip row, and atomically writes `project.json` manifest upon completion.

### 8.2 Manual Clipping AI Comedy Director (`autoclip_studio/manual_ai_director/`)
- **Strictly Opt-In:** `editing.director.enabled = False` by default. Operates as a pure JSON decision layer over Phase 3 `ManualEditingPlan` + non-destructive Phase 2 subtitle overrides. Never runs FFmpeg, accesses files, or executes code.
- **Modes:** `manual` (off), `text` (selected-range transcript + local FFmpeg/NumPy 8 kHz audio energy/pause/speech-rate metrics + shortlisted bundled/user asset catalog), and consent-gated `visual` (adds bounded `<= 480p` PyAV JPEG frames, default 6, hard cap 12, never persisted to disk).
- **Provider Reuse:** Calls `SettingsStore.resolve_provider_config()` and `AIProvider.complete_with_meta()` (`providers.py`), supporting Gemini, OpenAI, and custom OpenAI-compatible endpoints with HTTP 400 plain-text JSON fallback.
- **Security & Validation:**
  - Zero unselected footage, zero full-video uploads, zero local paths, zero credentials, and neutral speaker aliases (`speaker_1`, `speaker_2`, `unknown`).
  - Untrusted transcript data is wrapped in `<MEDIA_DATA>...</MEDIA_DATA>` delimiters (`prompts.py`).
  - **Safe Parser + Stage A (`parser_validator.py`):** Enforces JSON `<= 256 KiB`, depth `<= 12`, rejects `NaN`/`Inf`, URLs, paths, shell/FFmpeg/eval tokens, unknown fields, unregistered asset IDs, and ungrounded `evidence_quote` strings.
  - **Compiler + Stage B (`compiler.py`):** Enforces deterministic intensity budgets (`subtle`/`balanced`/`energetic`) and `reduced_flash` spacing outside the LLM, protects `locked=True` and `origin="manual"` events, supports partial single-clip regeneration, never mutates `SubtitleEvent.text`/`original_text`, and validates via authoritative `validate_editing_plan()`.
  - **Lifecycle & Cache:** Supports **Review-First** (candidate vs. approved isolation, stale-snapshot detection, Approve/Reject) and **Automatic Generate**. Caches validated responses in `CACHE_DIR/manual-director` (100 files / 20 MiB LRU). Schema v4 projects reopen and export 100% offline.

---

## 9. Video Downloading & Transcription

### YouTube Preview & Downloading (`media.py`, `youtube_metadata.py`, `youtube_auth.py`, `download_state.py`)
- **Fast Progressive Preview:** Fetches direct YouTube CDN thumbnail + official oEmbed title/channel concurrently (~0.85–1.06 s) using shared HTTP keep-alive sessions with stale-request cancellation before falling back to heavier `yt-dlp` metadata extraction.
- **Resumable Downloads:** Uses `yt-dlp` (minimum `2026.11.23`) with partial-file workspaces, persistent progress merging (~5 Hz coalesced UI updates), pause/resume (`PausedError` preserves partial files), optional browser-cookie authentication (`youtube_auth.py`), and distinct queue states (`paused`, `auth_required`, `rate_limited`).
- **Cache Identity:** Distinct URLs (including `/live/` URLs without standard 11-char IDs) hash to unique `url-<24-hex>` identities; uncached imports isolate into job-owned temporary directories rather than polluting shared `downloads/`.

### Local Transcription (`transcription.py`, `speech_engine.py`, `manual_transcription.py`)
- **Engines & Selection (`SpeechSettings.engine = "auto"`):**
  - **Windows x86-64:** Prefers **Purfview Faster-Whisper-XXL** (`faster-whisper-xxl.exe`, CTranslate2 CUDA) when capability-checked and compatible weights exist (staged via filesystem link for weights + private metadata copies to work around Purfview's absolute-path restriction). Falls back to Python **Faster-Whisper** (`1.2.1` / CTranslate2) on CUDA or CPU INT8.
  - **Apple Silicon macOS:** Uses **MLX Whisper** (`mlx-whisper` on Apple Metal) when installed; falls back to Python Faster-Whisper CPU.
  - **Cloud-only Preference:** `dependencies.cloud_only = True` skips mandatory local Whisper installs for users relying on SRT/YouTube captions.
- **Hardware & Memory Hygiene:** Queries free VRAM (`nvidia-ml-py`/`nvidia-smi`) to select compute type (`float16` vs `int8_float16`) and cap batch size. Unloads Python CTranslate2 models (`unload_model()`) or releases MLX memory before advancing to FFmpeg encoding; Purfview exits as a subprocess.
- **Timestamp Alignment & Caching:** Probes A/V stream start offsets so transcript timestamps map cleanly onto the video timeline. Bounds segment/word spans and flags repetition/silence hallucinations. Auto-clipping transcript cache keys include source path/size/mtime/sampled bytes, engine identity, model, language, compute type, batch size, VAD, and word-timestamp flags.
- **Manual Clipping Selected-Range Extraction (`manual_transcription.py`):** Never transcribes full videos unless fully selected. Extracts only `[clip.start_ms - pad, clip.end_ms + pad]` (default `1500 ms` pad, max `5000 ms`; 10 s preroll for MPEG-TS) to 16 kHz mono WAV (~32 KB/s), deletes immediately after transcription, discards out-of-range context words (`<50 ms` / `<25%` overlap), and caches in `CACHE_DIR/manual-transcripts` (200 entries / 50 MiB LRU).

---

## 10. Audio Processing

| Context | Implementation Details | Modules |
| --- | --- | --- |
| **Auto-Clipping Audio Pipeline** | Probes audio stream presence once per job; resets audio PTS on clip trim and encodes AAC (`-c:a aac`) when source audio exists (silent videos handled cleanly without failure). | `rendering.py`, `media.py` |
| **Active-Speaker Voice Activity (VAD)** | Computes speech-band audio activity envelope (`extract_audio_vad_envelope()`) to correlate audio speech energy with tracked face/mouth motion. | `smart_reframe.py` |
| **Smart Detection Audio Energy** | Extracts audio energy signal (`15%` base weight) to score vocal emphasis/excitement peaks alongside transcript cues. | `smart_detection.py` |
| **Manual Clipping Waveform & Multi-Track Discovery** | Optional timeline waveform (off by default) downsamples Track 0 via one managed FFmpeg process to 4 kHz mono and reduces to `<= 2,400` peak bins (memory-only, no disk cache). `manual_media.py` discovers multi-track audio `language`, `default` disposition, `start_us`, and titles (`tags.title` / `handler_name`). | `manual_media.py`, `ui/manual_clipping/timeline_media.py` |
| **Manual Clipping Audio Export & SFX Mixing** | Standard Precise export normalizes audio to AAC 48 kHz (`192k`) with multi-track preservation or explicit audio removal. Phase 3 SFX mixing uses FFmpeg `amix=normalize=0,alimiter=0.95` for headroom-safe mixing with optional speech ducking. Audio-only SFX preserves lossless video stream copy (`-c:v copy -c:a aac`). | `manual_ffmpeg_compiler.py`, `manual_export.py` |
| **AI Director Audio Features** | Streams selected-range 8 kHz mono PCM via FFmpeg + NumPy into compact numeric stats (`mean_rms`, `peak_rms`, `relative_energy`, `pause_before_ms`, `speech_rate_wps`). Raw audio is never sent to AI providers. | `manual_ai_director/context_builder.py` |
| **macOS CoreAudio Resampling Fix** | `main.py` sets `QT_MEDIA_BACKEND=darwin` before `QApplication` creation so 48 kHz AAC clips play properly on 44.1 kHz Bluetooth CoreAudio devices via AVFoundation instead of silent Qt FFmpeg audio. | `main.py` |

---

## 11. Face Tracking & Auto-Reframing

- **Primary Modules:** `autoclip_studio/smart_reframe.py`, `autoclip_studio/auto_director.py`, `autoclip_studio/tracking.py`.
- **Reframe Modes (`REFRAME_MODES`):**
  1. `auto` — Auto Smart Reframe (scene-adaptive single/group/speaker framing)
  2. `active_speaker` — Active Speaker (prioritizes speaking face using lip motion + VAD)
  3. `split_screen` — Podcast Split Screen (stacked/split multi-speaker layout via `compute_split_box`)
  4. `single_subject` — Single Subject Tracking
  5. `fit_original` — Fit Original Video (letterboxed/blurred canvas)
  6. `off` — Off (Center Crop)
- **Director Pacing Styles (`REFRAME_STYLES`):** `natural` (Balanced), `stable` (Fewer Cuts), `dynamic` (Responsive), governed by `min_shot_duration` (`asd.min_hold_seconds`, default `1.6s`) and `confirm_window`.
- **Detection Backends:**
  - **Preferred:** Optional YuNet ONNX 5-point facial landmark detector (`face_detection_yunet_2023mar.onnx` in `runtime/models/`), enabled via `asd.prefer_yunet = True`.
  - **Fallback:** Built-in OpenCV multi-orientation Haar cascades (`haarcascade_frontalface_default.xml`, profile/alt variants) with NMS and false-face filtering (`_filter_false_faces`).
- **Trajectory & Rendering Integration:**
  - Combines face detections, mouth/upper-face ROI motion, audio VAD envelope, scene-cut detection (`_is_scene_cut`), and content saliency fallback (`_content_saliency_center_x`).
  - Produces a serializable `FramingPlan` (cache **v5** under `CACHE_DIR/tracking/`), including `CropKeyframe` trajectories and normalized output `FaceZone` windows (used by `captions.py` to avoid covering speakers' faces).
  - Translates keyframes into balanced piecewise FFmpeg `crop` x-expressions (`keyframes_to_crop_x_expression`) to avoid FFmpeg expression-parser stack overflow on long clips (verified on 241-sample / 180 s clips).

---

## 12. Subtitle System

AutoClip Studio maintains **two strictly separated subtitle engines** to keep podcast auto-clipping untouched while supporting multi-speaker gaming captions in Manual Clipping:

### 12.1 AI Auto Clipping Captions (`captions.py`, `caption_qc.py`, `caption_preview.py`)
- **12 Built-In ASS Templates:** `Impact` (default), `Clean`, `Neon`, `Karaoke`, `Hormozi`, `Pop Bounce`, `Box Highlight`, `Cinematic`, `Gradient`, `Typewriter`, `Podcast`, `Viral Shorts`.
- **Timing & Sync:** `precise` (tight word alignment) and `readable` (slight lead-in/hold extensions) sync profiles (`SYNC_MODES`), plus `caption_offset_ms`. Animates real word timestamps when available; gracefully falls back to cue-level timing for SRT/YouTube subtitles.
- **Layout & Safe Areas:** Configurable `caption_y_ratio` (default `0.73`, clamped `0.12–0.88`), face-zone avoidance (`caption_avoid_faces`), and platform safe areas (`all`, `tiktok`, `reels`, `shorts`).
- **Caption Quality Diagnostics (`caption_qc.py`):** OpenReel-adapted pure-Python advisory checker (22 CPS, 240 WPM, max 2 rows, 42 estimated chars/row, 0.35–7 s duration, overlap detection). Logs at most one summary line per clip without altering ASS output or overwriting active progress stage messages.

### 12.2 Manual Clipping Gaming Subtitles (`manual_subtitles.py`, `manual_speakers.py`, `manual_subtitle_renderer.py`)
- **3-Domain Integer-Millisecond Model:** Half-open `[start_ms, end_ms)` intervals tracked distinctly across **Source**, **Clip-Local**, and **Composition** domains (`map_events_to_composition()` adjusts seamlessly for clip reordering and overlapping Phase 3 transitions without rerunning Whisper).
- **Speaker Identification (`manual_speakers.py`):** Supports manual speaker assignment and isolated multi-track audio stream mapping (fully verified), plus an optional ONNX/sherpa/pyannote diarization probe (reports unavailability honestly when no ONNX model is installed).
- **Gaming Presets & Renderer:** 4 presets (`Clean`, `Gaming Comedy`, `Gaming Minimal`, `Custom`), 4 segmentation density modes (`Short Phrase`, `Standard Phrase`, `Word Highlight`, `Full Sentence`), speaker-specific colors, colored outlines, glow halos, 8 dynamic multi-speaker lanes, and 8 libass word animations. Preserves Indonesian/English slang verbatim.
- **Preview & Export:** **Subtitle Review** provides both fast `QPainter` preview (`Interactive Approximation`) and exact ~90–100 ms single-frame FFmpeg/libass render (`Exact FFmpeg/libass Render`). Supports burned-in, sidecar `.srt`/`.ass`, or both.

---

## 13. Video Rendering Engine

### 13.1 Auto-Clipping Renderer (`autoclip_studio/rendering.py`)
- **Hardware Acceleration & Fallback:** Runtime-probes FFmpeg encoders scoped to the active executable/device before use (`h264_nvenc` on Windows NVIDIA, `h264_videotoolbox` on Apple Silicon macOS) and caches session failures so broken backends aren't retried on every clip. Automatically retries with CPU `libx264` if hardware encoding fails mid-clip while preserving monotonic UI progress.
- **Filter Chain:** Crop/split-screen composition, Lanczos scaling (software filters even when NVENC/VideoToolbox encodes), optional ASS burn-in (`subtitles` filter), even-dimension padding, AAC audio mapping.
- **Staged Validation & Atomic Publish:** Writes to a hidden temporary staging file, validates via `ffprobe` (`validate_mp4`: valid video stream + duration), then atomically replaces/publishes the final MP4. Cancellation or validation failure deletes staging files and preserves any prior valid output.
- **Structured Progress:** Parses FFmpeg `-progress` `progress=continue/end` blocks into bounded, monotonic stage progress callbacks.

### 13.2 Manual Clipping Compiler & Exporter (`manual_ffmpeg_compiler.py`, `manual_export.py`)
- **Runtime Filter Discovery:** Probes `ffmpeg -filters` once per FFmpeg binary (`size`, `mtime_ns` cache key) and validates plans before execution.
- **4-Case Smart Export Path Selection:**
  1. **Clean Lossless Stream Copy (`-c copy`):** Used when `Lossless when compatible` is selected, input is compatible MP4/MOV (H.264/HEVC + AAC) with keyframe-aligned start (`<= 1 ms`), and no FX/overlays/SFX/burn-in/transitions are active (including AI `no_edits`).
  2. **Audio-Only SFX + Lossless Video Copy (`-c:v copy -c:a aac`):** Mixes SFX with `amix=normalize=0,alimiter=0.95` without re-encoding video.
  3. **Phase 3 Deterministic 6-Layer Single-Pass Graph:** `freeze_frame` → camera/distortion (`punch_zoom`, `screen_shake`, `spotlight_zoom`, `zoom_blur`, `comedic_warp`) → color/lighting (`grayscale`, `sepia`, `red_rage`, `flash`) → overlays/`speed_lines` → ASS subtitles → `setsar=1` + audio mix/limiter. Hardware-accelerated (`h264_nvenc` / `h264_videotoolbox`) with CPU `libx264` fallback.
  4. **Standard Precise Encode:** Pads odd dimensions (`pad=ceil(iw/2)*2:ceil(ih/2)*2,setsar=1`) so Case 3 and Case 4 clips remain `-c copy` concat-compatible.
- **Combined Assembly:** Hard-cut combined exports concatenate verified segments via FFmpeg concat demuxer (`-c copy`) with zero double re-encoding. Overlapping transitions (`crossfade`, `fade_black`, `fade_white`, `slide_left`, `slide_right`, `zoom_in`) render normalized pre-subtitle segments through `xfade` + `acrossfade` (`settb=AVTB` normalized) and burn transition-remapped subtitles **after** transitions.
- **Short Cached Previews:** `render_clip_event_preview()` (`<= 8 s`, `<= 720p`) and `render_transition_preview()` (`2.5–3.0 s`) share the exact export filter compiler and cache into `CACHE_DIR/manual-effect-previews` (60 files / 120 MiB LRU).

---

## 14. Queue & Generated Clips

### Processing Queue (`ui/queue_workspace.py`, `database.py`, `worker.py`)
- Displays all Auto Clipping and Manual Clipping jobs from SQLite `projects` table in `queue_order`.
- Supports drag/button reordering of `queued` jobs, pausing/resuming YouTube downloads, non-blocking cancellation (`ProcessManager.cancel(background=True)`), explicit `model_initialization` guard status during Whisper model loads, full retry, analysis-only retry (from saved checkpoint), and deleting history records.
- On startup, `Database.recover_interrupted_projects()` transitions orphaned `processing` rows left by crashes/forced kills into recoverable failed/interrupted states.

### Generated Clips (`ui/clips_workspace.py`, `ui/clips_view.py`, `thumbnails.py`, `clip_cleanup.py`)
- Displays exported clips with scores (or unscored badge for Manual Clipping), duration, project grouping, search/filter, and missing-file indicators.
- **`ClipDetailPlayerPanel`:** Owns `QMediaPlayer` + `QAudioOutput`, transport controls, release-to-seek, audio preferences, and shared fullscreen session. Dynamically reparented/shared with **Publishing Studio → Create** via `MainWindow._mount_publishing_preview()` and cleanly released on navigation change.
- **`FramePickerDialog`:** Uses a background Qt pool worker owning a single OpenCV reader with debounce + request-generation tokens; hands the exact confirmed `QImage` directly to thumbnail export so saved JPEGs match the selected preview frame.
- **Safe Cleanup & Publishing Holds:** Individual/bulk deletion and `StorageService.clear_generated()` use OS Trash/Recycle Bin (`move_path_to_trash`), verify file identity, check cross-clip references (`other_clips_asset_refs`), and refuse silent deletion of clips protected by active/queued/retryable publishing jobs (`FacebookPublishingService.protected_clip_ids()`).

---

## 15. Settings & Configuration

### Single Source of Truth: `SettingsStore` (`autoclip_studio/config.py`)
- Persists preferences to `<DATA_ROOT>/settings.json` (schema **v2**, atomic write, debounced save + explicit `flush()` on shutdown, automatic `.bak` backup on corruption, recursive `_strip_secrets()` guard blocking forbidden credential keys).
- **Modal Settings Dialog (`ui/settings_dialog.py`):** Opened from the bottom sidebar `Settings` button (`settings.general` default) with 7 explicit categories:
  1. **General (`settings.general`, idx 8):** Output directory, caching toggle, default project options, YouTube downloader/auth preferences.
  2. **Appearance (`settings.appearance`, idx 9):** `light` (default), `dark`, or `system` theme with visual `ThemePreviewCard` previews.
  3. **AI Providers (`settings.ai_providers`, idx 4):** Active provider (`gemini`, `openai`, `custom`), base URL, model list cache, fallback models, auto-fallback, API key management (stored strictly in OS Keyring).
  4. **Transcription (`settings.transcription`, idx 5):** Engine (`auto`, Purfview, Python Faster-Whisper, MLX), model (`DEFAULT_TRANSCRIPTION_MODEL = "large-v2"` in `models.py`), compute type, batch size, VAD, word timestamps, CPU fallback, SRT export, custom paths/prompts.
  5. **Performance (`settings.performance`, idx 6):** Cached hardware capabilities (loaded off UI thread), `eco` / `balanced` (default) / `turbo` profiles, thermal protection (`83°C` throttle / `75°C` resume, active-processing-only polling), hardware encoding toggle.
  6. **Storage & Cache (`settings.storage`, idx 10):** Managed disk breakdown (`downloads`, `transcripts`, `analysis`, `temporary`, generated clips), selective cache clearing, and Trash-backed `Clear Generated Clips`.
  7. **Dependencies (`settings.dependencies`, idx 7):** Consolidated dependency & hardware inspector, `Cloud-only` transcription toggle, inline install/repair progress, Whisper model downloads/removals, and collapsible redacted diagnostics (`setup.log` / `launcher.log` / JSON).

### Credential Security
- All AI provider API keys (`config.py`) and Facebook Page Access Tokens (`facebook_api.py`) are stored exclusively via `keyring` (`SERVICE_NAME = "AutoClip Studio"`): **Windows Credential Manager** on Windows, **macOS Keychain** on macOS.
- `_ensure_secure_keyring_backend()` explicitly rejects `fail`, `null`, or `plaintext` keyring backends—never falls back to unencrypted disk storage.

---

## 16. Data Flow & Persistence

### Directory & Storage Layout (`paths.py`, `runtime_paths.py`)

| Root / Store | Source Checkout Location | Installed / Frozen Build Location | Override Env Var |
| --- | --- | --- | --- |
| **`DATA_ROOT`** (Settings, SQLite, Logs, Exports, Publishing JSON) | Windows: `%LOCALAPPDATA%\AutoClip\AutoClip Studio`<br>macOS: `~/Library/Application Support/AutoClip Studio` | Same per-user `DATA_ROOT` | `AUTOCLIP_DATA_DIR` |
| **`RUNTIME_ROOT`** (Managed Python, Venv, Tools, Models, Caches, Temp) | `<repo>/runtime/` (`python/`, `venv/`, `tools/`, `models/`, `cache/`, `temp/`)<br>*(Falls back to legacy `.venv`, `.runtime`, `tools` if present)* | `<DATA_ROOT>/runtime/` (never writes into `Program Files` or `.app` bundle) | `AUTOCLIP_RUNTIME_DIR` |

### Persistent Data Stores
1. **SQLite WAL (`<DATA_ROOT>/autoclip.db`, `database.py`):**
   - `projects`: `id`, `source`, `status`, `progress`, `options` (JSON snapshot), `error`, `created_at`, `updated_at`, `queue_order`, `stage`, `download_state` (JSON).
   - `clips`: `id`, `project_id`, `path`, `title`, `hook`, `description`, `score`, `duration`, `created_at`, `thumbnail_path`, `thumbnail_raw_path`, `thumbnail_timestamp`, `thumbnail_cache_key`, `ai_score`, `replay_score`, `reason`, `detection_mode`.
   - Schema evolution uses additive `PRAGMA table_info` column checks (`ALTER TABLE ADD COLUMN`).
2. **Preferences (`<DATA_ROOT>/settings.json`, `config.py`):** Schema v2 JSON, secret-stripped, atomically replaced.
3. **Exported Project Manifests (`<output_dir>/<project>/project.json`):** Written atomically after clip export with MP4 paths, thumbnails, highlights, and options.
4. **Manual Clipping Project Files (`manual_files.py`):** Versioned standalone JSON supporting `SUPPORTED_SCHEMA_VERSIONS = (1, 2, 3, 4)` (atomic write). Schema v4 stores source metadata, ranges, Phase 2 subtitles/speakers, Phase 3 `ManualEditingPlan`, and Phase 4 approved `director_state` metadata—with zero credentials or raw frames—enabling 100% offline reopen & export.
5. **Publishing Store (`<DATA_ROOT>/autoclip.publishing.json`, `publishing.py`):** Version-2 JSON serialized via `QLockFile` and committed atomically via `QSaveFile`. Stores drafts, queue job snapshots, `remote_video_id`, confirmed remote schedules, and verified `permalink_url`s (zero tokens or copied media).
6. **Managed Caches (`<RUNTIME_ROOT>/cache/`, registered in `storage.py`):**
   - `downloads`: cached source downloads.
   - `transcripts`: `transcripts/`, `manual-transcripts/` (200 files / 50 MiB LRU), `youtube-subtitles/`.
   - `analysis`: `highlights/`, `manual-director/` (100 files / 20 MiB LRU), `tracking/`, `youtube-metadata/`.
   - `temporary`: `caption-previews/`, `manual-effect-previews/` (60 files / 120 MiB LRU), `manual-asset-thumbs/` (200 files).

---

## 17. Windows & macOS Compatibility

Every feature and fix **must** preserve compatibility across both platforms without silently breaking the other.

| Area | Windows (Windows 11 x86-64) | macOS (macOS 13+ Apple Silicon ARM64) |
| --- | --- | --- |
| **Python Runtime & Venv** | Provisioned Python 3.12 (`runtime\python`, `runtime\venv\Scripts\python.exe` / `pythonw.exe`). `pywin32==312` installed. | Native ARM64 Python 3.12 (`runtime/venv/bin/python`). `mlx-whisper==0.4.2` installed. |
| **Native Launcher & Identity** | C# WinForms launcher (`dist\windows\AutoClip Studio.exe`, `Launcher.cs`, `WindowsJob.cs`) + PyInstaller OneDir (`AutoClipStudio.exe`). `AppUserModelID = AutoClip.Studio` set before window creation and on Inno Setup shortcuts. | Objective-C Cocoa bundle (`dist/macos/AutoClip Studio.app`, `Launcher.m`) hosting CPython from `runtime/venv` on AppKit main thread. `CFBundleIdentifier = com.autoclip.studio`. Regular activation policy + Finder/Dock reopen. |
| **Single-Instance Gate** | Per-user Windows Named Mutex (`Local\AutoClip.Studio.<SID>.Instance`) + Named Event (`.Activate`). | `fcntl.flock` lock file + `activate` touch marker in `_CS_DARWIN_USER_TEMP_DIR` (`com.autoclip.studio.<session>`). |
| **Process Tree Cleanup** | `ProcessManager` assigns children to Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) and calls `TerminateJobObject`. Frozen Windows builds call `TerminateProcess` after clean Qt/DB drain to avoid ML DLL-detach hangs. | `ProcessManager` spawns with `start_new_session=True` and terminates via `os.killpg(..., SIGTERM)` → `SIGKILL`. |
| **FFmpeg & Codecs** | Pinned Gyan FFmpeg 9.1 ZIP (`SHA-256` verified) in `runtime/tools/ffmpeg/bin` (bundled in OneDir). Hardware encode: `h264_nvenc` (NVIDIA). CPU fallback: `libx264`. | Homebrew `ffmpeg-full` (must include `libass`) discovered in `/opt/homebrew/opt/ffmpeg-full/bin` or PATH. Hardware encode: `h264_videotoolbox` (Apple Media Engine). CPU fallback: `libx264`. |
| **Local Speech-to-Text** | Prefers `Purfview Faster-Whisper-XXL` (CUDA subprocess) → Python `Faster-Whisper` (CUDA if CUDA 12/cuDNN 9 available, else CPU INT8). | Prefers `MLX Whisper` on Apple Metal → Python `Faster-Whisper` CPU fallback. |
| **JavaScript Runtime (yt-dlp)** | Optional `deno.exe` (bundled in OneDir `tools/package/deno.exe`) or system Deno/Node.js for YouTube EJS. | Optional `brew install deno` (or system Node.js) for YouTube EJS. |
| **Qt Multimedia & Graphics** | Windows-managed GPU by default; QWidget text CPU-rasterized. Per-app Windows Graphics override targets managed `pythonw.exe` (source) or `AutoClipStudio.exe` (OneDir). | `main.py` forces `QT_MEDIA_BACKEND=darwin` (native Apple AVFoundation + CoreAudio resampling). |
| **Typography & DPI** | Bundled Poppins (5 weights) + approved Windows vector outline renderer (`ui/vector_text.py`) for supported non-editable controls; native Qt rendering for editable inputs & monospace. Refreshes pixmaps on `DevicePixelRatioChange`. | Native Qt text rendering with bundled Poppins and macOS display scaling (`vector_text.py` bypasses vector path on macOS). |
| **Credential Store** | Windows Credential Manager (`keyring.backends.Windows`). | macOS Keychain. |
| **Filesystem & Packaging** | Case-insensitive paths, Windows path quoting/symlink permissions (Purfview model linking falls back to Python direct read if symlinks disallowed). Packaged via PyInstaller OneDir + Inno Setup (`release/AutoClipStudio-Setup-x64.exe`). | POSIX permissions (`0o600`/`0o700`), writable `<DATA_ROOT>/runtime` outside `.app`. Packaged via `build_macos.py` (`.app` + optional `.dmg`; public distribution requires Developer ID signing & notarization). |

---

## 18. UI/UX & Design System

### Confirmed Design Principles (`AGENTS.md`, `ui/theme.py`, `ui/sidebar.py`)
- **Product Identity:** **AutoClip Studio** with an Atlassian Design System (ADS)-inspired, clean, compact desktop SaaS aesthetic ("Simple by default, powerful when needed"; progressive disclosure; plain-English explanations; zero decorative clutter).
- **Theme System (`ui/theme.py`):**
  - **Default Theme:** **Light** (`DEFAULTS["appearance"] = "light"`). Full **Dark** and **System** support via `ThemeManager`.
  - **Brand Red Accent:** Light `brand_primary = #C92C38` (`hover #A9212C`, `selected_bg #FDEBEC`, white on-brand text `>= 4.5:1`); Dark `brand_primary = #E45A64` (`hover #F0757E`, `selected_bg #42272D`, dark `#1D2125` on-brand text).
  - **Neutral Elevation Hierarchy:** Light (`bg_app #F7F8F9`, `bg_surface #FFFFFF`, `text_primary #172B4D`); Dark (`bg_app #161A1D`, `bg_canvas #1D2125`, `bg_surface #22272B`, `bg_popup #282E33`, `text_primary #DEE4EA`).
- **Spacing & Radius Tokens (`ui/theme.py`):**
  - 8px-based logical spacing scale (`2xs: 2`, `xs: 4`, `sm2: 6`, `sm: 8`, `ms: 12`, `md: 16`, `lg: 20`, `xl: 24`, `2xl: 32`, `3xl: 40`, `4xl: 48`).
  - Border radius tokens (`RADIUS`): `xs: 3px`, `sm: 4px`, `md: 6px`, `lg: 8px`, `xl: 10px` (4–6px controls, 6–8px panels, 8–10px dialogs/cards/badges). *(Note: Historical prose mentions "~10px rounded controls", but `theme.py` is authoritative.)*
- **Typography (`ui/theme.py`, `docs/typography-refinement/README.md`):**
  - Five bundled **Poppins** faces (OFL 1.1): **Light (300)** for helper text, **Regular (400)** for body/inputs/dense info (`13px` body), **Medium (500)** for buttons, active nav, active tabs, and section/card headings (`14–16px`), **SemiBold (600)** for page titles (`24px`), **Bold (700)** for splash branding.
  - Monospace is reserved strictly for logs, transfer telemetry, and timecodes.
  - **Windows Typography Status:** **RESOLVED — Owner visually approved** `ui/vector_text.py` (`QTextLayout` antialiased outlines for non-editable controls; native Qt for editable inputs & monospace). Do not alter this rendering architecture without explicit owner approval and native visual comparisons.
- **Navigation & Reusable Components:**
  - `FloatingSidebar` (`ui/sidebar.py`, `244px` expanded / `68px` collapsed) with 5 primary routes (`Project`, `Processing Queue`, `Generated Clips`, `Publishing Studio`, `Caption Templates`) and a bottom `Settings` button opening `SettingsDialog`. Legacy names (`dashboard`, `new_project`) exist only as compatibility aliases.
  - **Lucide Icons (`ui/icons.py`):** Neutral tones when inactive, brand red accent when active/selected.
  - **Shared Opaque Dropdowns (`ui/dropdown.py`):** **All** dropdowns/combo boxes MUST reuse `RichComboDelegate` and the opaque dropdown popup design system (never translucent popups or raw unstyled combos).
  - **Motion (`ui/motion.py`):** Subtle micro-interactions only; never sacrifice scroll stability or responsiveness (e.g., Publishing Studio disables animated height expansion to prevent narrow-window scroll snap-back).
  - **Responsive Bounds:** Minimum window size `760 × 560` logical pixels; all workspaces must render with zero horizontal overflow in Light and Dark themes across 100%, 125%, and 150% DPI scaling.

---

## 19. Build & Packaging

### Windows (`packaging/build.py`, `AutoClipStudio.spec`, `AutoClipStudio.iss`)
- **Source Bootstrap Launcher (`dist\windows\AutoClip Studio.exe`):** Built via `.\runtime\venv\Scripts\python.exe packaging/build.py` (compiles C# `Launcher.cs`, `SplashForm.cs`, `WindowsJob.cs`). Launches `scripts/setup.py --bootstrap-gui` headlessly if needed, then runs `main.py` via windowless `pythonw.exe` inside a launcher Job Object. Supports `--check` and `--setup` flags. Source edits take effect immediately without rebuilding the launcher.
- **Standalone PyInstaller OneDir (`dist\windows\standalone\AutoClipStudio\AutoClipStudio.exe`):** Built via `packaging/build.py --standalone` using `packaging/AutoClipStudio.spec`. Bundles `ffmpeg.exe`, `ffprobe.exe` + DLLs, `yt-dlp.exe`, `deno.exe`, `autoclip_studio/assets` (including Poppins fonts & `manual_library/`), `THIRD_PARTY_NOTICES.md`, `faster_whisper`/`cv2` data, and `keyring.backends.Windows`. Measured ~812 MiB in prior baseline.
- **Windows Installer (`release\AutoClipStudio-Setup-x64.exe`):** Built via `packaging/build.py --installer` using Inno Setup (`AutoClipStudio.iss`, per-user `PrivilegesRequired=lowest`, installs to `{localappdata}\Programs\AutoClip Studio`, binds `AppUserModelID = AutoClip.Studio` on Start Menu & Desktop shortcuts).

### macOS (`packaging/build_macos.py`, `packaging/macos/Launcher.m`)
- **App Bundle (`dist/macos/AutoClip Studio.app`):** Built via `runtime/venv/bin/python packaging/build_macos.py` (requires Xcode Command Line Tools). Compiles native ARM64 Objective-C launcher (`Launcher.m`) that loads CPython from `runtime/venv` on the AppKit main thread and registers `com.autoclip.studio`.
- **DMG Image:** Built via `runtime/venv/bin/python packaging/build_macos.py --dmg`.
- **Distribution Requirement:** Public macOS release requires Apple Developer ID signing and notarization (not yet configured).

---

## 20. Known Bugs, Technical Debt & Unresolved Contradictions

### Confirmed Bugs & Open Technical Defects
1. **Shutdown Crash During Active Dependency Scan (`0xC0000409` on Windows):** Closing `MainWindow` while a `DependencyManagerView` background scan worker is still running exits Qt's event loop with 0 and then crashes with Windows status `0xC0000409` because main-window shutdown gating omits Dependency Manager's private worker list (`OPENREEL_P0_OPTIMIZATION_REPORT.md`, `HANDOFF.md`).
2. **Pre-existing Test / Offscreen Quirks (`KNOWN_LIMITATIONS.md`):**
   - `tests/test_ui_theme.py` has module-order splash font sensitivity when run as a full module (passes standalone).
   - Forced `QT_QPA_PLATFORM=offscreen` on Windows can hit a `vector_text._glyph_outline` crash (native Windows Qt is the supported backend).
   - Prior Windows runs recorded a YouTube preview debounce assertion against a legacy status widget (current reproducibility unverified).
3. **Gallery & Queue Refresh Performance Debt (P0-D):** At 100 projects / 200 clips, a single queue-row mutation triggers a full widget rebuild (~1.03 s with Qt events) and a single clip-title mutation takes ~2.22 s (`_rebuild_cards` + `_rebuild_rows` + synchronous thumbnail setters). Profiled only; incremental updates await approval.
4. **Python CUDA Runtime DLL Dependency:** Python `Faster-Whisper` CUDA mode requires system/runtime CUDA 12 (`cublas64_12.dll`) and cuDNN 9 libraries; when absent, it falls back cleanly to CPU (while Purfview XXL bundles its own CUDA runtime).

### Known Limitations & Verification Gaps
- **Apple Silicon macOS Verification Gaps:** Manual Clipping Phases 0–4, MPEG-TS playback/export, lightweight Poppins Light typography refinement, and recent P0 optimizations have **not** been runtime-verified on Apple Silicon hardware (`AVFoundation`, `VideoToolbox`, `MLX Whisper`, macOS Keychain).
- **Live Facebook Publishing Verification:** Live upload/scheduling against an authorized Facebook Page and native Windows Publishing Studio runtime checks remain pending. Multi-user Facebook OAuth requires Meta App Review + external backend.
- **Live AI Comedy Director Semantic Evaluation:** Phase 4 was verified with `MockDirectorProvider` + unit-tested HTTP payloads; live paid Gemini/OpenAI semantic evaluation has not been run without explicit user authorization.
- **Large Physical Media & Fresh Release Packaging:** No physical 1.8 GB / 18-minute 1080p60 gameplay recording exists in-repo (long timeline tested on synthetic 1:00:10 H.264); fresh standalone OneDir / `.app` builds post-Phase 4 have not been cut/smoke-tested.
- **Optional Neural Diarization:** Phase 2 ONNX/sherpa/pyannote speaker diarization is unverified without a pre-installed ONNX model; manual & multi-track speaker assignment are fully verified.
- **AMF / QSV Hardware Encoders:** Advertised by bundled FFmpeg but unverified at runtime; only NVIDIA NVENC (Windows) and Apple VideoToolbox (prior macOS run) have been exercised.

### Recorded Documentation Contradictions (Needs Awareness / Source Verification)
| Topic | Conflict Across Docs / Source | Verified Ground Truth |
| --- | --- | --- |
| **Default Whisper Model** | `docs/research/speech-to-text-audit.md` says *"default project model remains small"*. | `autoclip_studio/models.py` sets `DEFAULT_TRANSCRIPTION_MODEL = "large-v2"` (used by `config.py`). |
| **Venv Path (`runtime/venv` vs `.venv`)** | `docs/manual-clipping/HANDOVER.md` and `OPENREEL_P0_OPTIMIZATION_REPORT.md` use `.\.venv\Scripts\python.exe`. | `AGENTS.md`, `README.md`, `HANDOFF.md`, and `runtime_paths.py` standardize on `runtime/venv` (with `.venv` as legacy fallback). |
| **Control Corner Radius** | Historical product brief mentions *"~10px rounded controls"*. | `ui/theme.py` defines `RADIUS = {xs: 3, sm: 4, md: 6, lg: 8, xl: 10}` (4–6px controls, 6–8px panels, 8–10px dialogs/badges). |
| **Poppins Face Count** | `AGENTS.md` lists 4 weights (Regular, Medium, SemiBold, Bold). | `HANDOFF.md`, `docs/typography-refinement/README.md`, and `ui/theme.py` load **5** weights including **Poppins-Light.ttf (300)**. |
| **Whisper Model List** | `scripts/dependencies.json` lists 7 models. | `speech_engine.py` defines 9 `MODELS` adding `small-q4` and `large-v3-turbo-q4`. |
| **`pyproject.toml` Description** | Still reads *"Windows-native..."*. | Application targets both Windows 11 x86-64 and macOS 13+ Apple Silicon. |
| **Missing File Reference** | `docs/manual-clipping/HANDOVER.md` cites `ui/manual_clipping/persistence.py`. | File does not exist; persistence is handled by `manual_files.py` and `ui/manual_clipping/workspace.py` / `clips.py`. |

---

## 21. Planned Features & Roadmap

Do **not** treat items below as implemented:
1. **Live Facebook Publishing & Native Windows Publishing Verification:** Complete the authorized Facebook Page E2E checklist (`docs/guides/FACEBOOK_PUBLISHING.md`) and native Windows PowerShell / OneDir verification.
2. **Apple Silicon Verification Pass:** Verify Manual Clipping Phases 0–4, MPEG-TS playback/export, Poppins Light hierarchy, and P0 optimizations on native macOS ARM64.
3. **Incremental Queue & Generated Clips Refresh (P0-D):** Implement changed-row/card updates (targeting `>= 20%` p95 refresh reduction at 100 projects / 200 clips) upon owner approval.
4. **Dependency-Scan Shutdown Gate Fix:** Include `DependencyManagerView` background workers in `MainWindow` close/shutdown draining to eliminate `0xC0000409`.
5. **Fresh Standalone Packaging & Release Signing:** Smoke-test post-Phase 4 Windows OneDir/Inno Setup and macOS `.app`/`.dmg`, plus Apple Developer ID signing & notarization.
6. **Future Multi-User OAuth & Additional Publishing Platforms:** Multi-user Facebook Login OAuth (requires Meta App Review + external OAuth token-exchange backend) and additional social platforms behind `PublishingService`.
7. **Optional Live AI Director Evaluation & Neural Diarization:** User-authorized live LLM quality benchmarks and optional ONNX diarization model validation.

---

## 22. Coding Conventions

- **Python Style:** Python 3.12 with `from __future__ import annotations`, dataclasses with `slots=True` (and `frozen=True` for immutable specs/value objects), strict type hints, and `pathlib.Path` for all filesystem paths.
- **Paths & Environment:** Always resolve app/data/runtime/temp paths through `autoclip_studio/paths.py` and `runtime_paths.py` (`make_temp_dir`, `temp_directory`, `bundled_binary`, `runtime_env_overlay`). Never hardcode user directories, drive letters, or system temp folders for managed runtime state.
- **Atomic File Writes & SQLite Safety:** Write JSON configs, manifests, project files, and publishing stores atomically (temp file + replace or `QSaveFile` + `QLockFile`). Always close SQLite connections cleanly (`with self._lock, closing(self._connect()) as db, db:`).
- **Subprocess Execution:** Always route CLI calls through `ProcessManager.run()` with explicit `check_cancelled()`, bounded `output_tail` for noisy commands, and `separate_stderr=True` when parsing machine-readable stdout (e.g., `ffprobe` JSON).
- **UI Architecture:** Keep styling centralized in `ui/theme.py` tokens and QSS (`build_theme_stylesheet`); reuse `SectionCard`, `RichComboDelegate` (`ui/dropdown.py`), `lucide_icon` (`ui/icons.py`), and `ui/motion.py`. Never bypass `SettingsStore` for persisted preferences.
- **Diagnostics & Security:** Pass all error messages, HTTP responses, and logs through `diagnostics.redact()` (or `redact_secrets()`). Never log or serialize tokens, API keys, cookies, or private media paths into shared diagnostics.

---

## 23. Rules for AI Coding Assistants

Every AI assistant proposing or implementing changes in AutoClip Studio **MUST** adhere to these rules:

1. **Read & understand architecture first:** Consult this master context and verify module boundaries before suggesting changes.
2. **Never assume undocumented functionality exists:** *Always inspect the relevant source files directly in the repository before modifying or extending behavior.*
3. **Reuse existing abstractions:** Reuse `SettingsStore`, `Database`, `ProcessManager`, `AIProvider`, `StorageService`, `ThemeManager`, `RichComboDelegate`, `lucide_icon`, and `runtime_paths`. Do not duplicate provider, credential, dropdown, or FFmpeg stacks.
4. **Preserve existing workflows & compatibility:** Keep AI Auto Clipping, Manual Clipping, Publishing Studio, SQLite schemas, JSON settings, exported `project.json` manifests, and CPU fallbacks backward-compatible unless explicitly instructed otherwise.
5. **Maintain cross-platform Windows & macOS parity:** Never introduce a Windows-only or macOS-only assumption (paths, codecs, keyring, process termination, Qt backends) that silently breaks the other platform.
6. **Respect dependency & runtime constraints:** Do not introduce heavy dependencies (Electron, Node.js servers, PyTorch/WhisperX, LangChain, Docker/WSL) without explicit user approval.
7. **Avoid unnecessary rewrites & unrelated refactoring:** Keep diffs minimal, incremental, and strictly scoped to the requested task.
8. **Keep the UI responsive:** Never perform network I/O, FFmpeg/FFprobe calls, OpenCV frame decoding, or Whisper/AI inference on the Qt main thread.
9. **Implement safe cancellation, cleanup & error handling:** Support cooperative cancellation (`cancel_event` / `ProcessManager`), clean up staging/temp files on failure/cancel, and ensure owned workers drain cleanly on window close.
10. **Keep hardware monitoring lifecycle-aware:** Cache static hardware capabilities off the UI thread; never add continuous idle telemetry timers or periodic hardware subprocess polling.
11. **Preserve the UI/UX design system:** Follow Light-default + Dark theme tokens (`ui/theme.py`), Poppins 5-weight hierarchy, approved Windows vector text (`ui/vector_text.py`), Lucide icons, and opaque dropdowns (`ui/dropdown.py`).
12. **Protect secrets & user privacy:** Never hardcode credentials or machine-specific paths; store secrets exclusively in OS Keyring (`SettingsStore` / `FacebookCredentialStore`); enforce data-minimization and prompt-injection isolation in AI features.
13. **Validate proportionally & update docs:** Run targeted tests/smokes appropriate to the change and update affected documentation (`HANDOFF.md`, feature docs, `README.md`, or this master prompt) when architecture or behavior changes.

---

## 24. Feature Development Workflow

Follow this 8-phase workflow for every feature request or non-trivial change:

1. **Phase 1 — Understand:** Clarify requested behavior, user workflow, acceptance criteria, constraints, and whether the task affects Auto Clipping, Manual Clipping, Publishing Studio, or shared infrastructure.
2. **Phase 2 — Investigate:** Inspect the actual source files, schemas, registries, UI widgets, and existing tests in the affected modules. Verify assumptions against live code.
3. **Phase 3 — Impact Analysis:** Identify affected modules, Windows vs. macOS differences, hardware/CPU fallback implications, SQLite/JSON/cache schema compatibility, storage protection holds, and potential regressions.
4. **Phase 4 — Implementation Planning:** Propose a concise, minimal plan aligned with existing architecture (for performance work, record a baseline plan before editing source).
5. **Phase 5 — Implementation:** Implement strictly within requested scope, reusing existing patterns, tokens, and process/thread safety primitives.
6. **Phase 6 — Validation:** Run targeted unit/regression tests and relevant media/UI smoke tests; document any platform checks that cannot be run on the current host (e.g., Apple Silicon checks when developing on Windows).
7. **Phase 7 — Documentation:** Update `HANDOFF.md` and affected feature/architecture docs to reflect verified changes, status, and remaining verification gaps.
8. **Phase 8 — Git Delivery:** Stage only task-related files and create a local Git commit with a clear, meaningful commit message. **Never push to a remote repository unless the user explicitly requests it.**

---

## 25. Testing & Validation Requirements

### Project Interpreters
- **Windows:** `.\runtime\venv\Scripts\python.exe` *(legacy fallback: `.\.venv\Scripts\python.exe`)*
- **macOS:** `runtime/venv/bin/python`

### Standard Commands
```powershell
# Syntax & targeted unit/regression tests (Windows)
.\runtime\venv\Scripts\python.exe -m compileall -q main.py autoclip_studio
.\runtime\venv\Scripts\python.exe -m pytest -q tests/<relevant_test_file>.py

# Full automated suite
.\runtime\venv\Scripts\python.exe -m pytest

# Media integration smoke test (generates synthetic fixture, runs tracking + ASS + FFmpeg + validates MP4)
.\runtime\venv\Scripts\python.exe -m tests.integration_smoke

# Manual Clipping native & UI smoke tests
.\runtime\venv\Scripts\python.exe -m tests.manual_clipping_native_smoke
.\runtime\venv\Scripts\python.exe -m tests.manual_clipping_phase4_ui_smoke

# Secret hygiene check
.\runtime\venv\Scripts\python.exe scripts/secret_scan.py
```

### Verification Proportionality Rules (`AGENTS.md`)
- **Small UI / typography fixes:** Targeted unit tests + one representative native visual check (Light & Dark themes, narrow `760px` & wide layouts, fractional DPI scaling such as 125%/150% where relevant). Automated tests alone cannot confirm visual acceptance.
- **Backend / pipeline / media features:** Targeted `pytest` suites + `tests.integration_smoke` (or `test_manual_*_real_media.py`) verifying both hardware acceleration and CPU fallback paths, plus cancellation and output validation.
- **Startup, launcher, identity, or packaging changes:** Exercise native executable/bundle launch, redundant-launch activation, splash handoff, and clean shutdown.
- **Honest Gap Reporting:** Always distinguish **verified on host** from **blocked / unverified** (e.g., macOS runtime when on Windows, live paid API/Facebook calls without user authorization). Isolate dev test runs using `AUTOCLIP_DATA_DIR` and `AUTOCLIP_RUNTIME_DIR`.

---

## 26. Documentation Maintenance

| Document | When to Update |
| --- | --- |
| `HANDOFF.md` | After any feature completion, architectural change, bug fix, or new verification result. Keep concise; distinguish verified facts, assumptions, and open issues. |
| `README.md` | When user-facing capabilities, installation steps, roadmap status, or top-level architecture diagrams change. |
| `docs/manual-clipping/*` | When modifying Manual Clipping schemas (`v1–v4`), effect/transition registries, subtitle renderer, or AI Comedy Director contracts/policies. |
| `docs/guides/FACEBOOK_PUBLISHING.md` | When Meta Graph API version, permissions, media requirements, or publishing lifecycle changes. |
| `docs/THIRD_PARTY_NOTICES.md` | Whenever adding or replacing a third-party package, binary, model, or adapted external code/asset. |
| `docs/archive/HANDOFF_HISTORY.md` | Archive obsolete milestone/investigation reports here instead of bloating `HANDOFF.md`. |
| `AUTOCLIP_MASTER_PROMPT.md` | Refresh when major subsystems, dependencies, schemas, platform behaviors, or roadmap statuses change so onboarding context stays accurate. |

---

## 27. Git & Delivery Requirements

- **Mandatory Local Commit:** After validating every task that modifies repository files, create a **local Git commit** before reporting completion.
- **Selective Staging:** Stage **only** files belonging to the current task (`git add <specific files>`). Never blindly `git add -A` when unrelated untracked or modified user assets exist in the working tree.
- **Commit Message Format:** Use clear, conventional, imperative commit messages describing *what* changed and *why* (e.g., `feat(manual-clip): ...`, `fix(queue): ...`, `docs(context): ...`).
- **No Unsolicited Push:** **NEVER run `git push`** (or force-push, tag-push, or open PRs) unless the user explicitly requests pushing changes.
- **Final Handoff Content:** Every completed task handoff must report:
  1. Summary of changes and affected file paths.
  2. Exact verification commands executed and their outcomes (plus any unverified/platform-blocked checks).
  3. The resulting local Git **commit hash**.
