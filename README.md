<p align="center">
  <img src="docs/assets/branding/hero.svg" width="1080" alt="AutoClip Studio. Turn long videos into captioned shorts. Selected frames from a long video branch into portrait clips.">
</p>

<p align="center">
  <img src="docs/assets/branding/project-badges.svg" width="420" alt="Local-first desktop · PySide6 · FFmpeg">
</p>

**AutoClip Studio** turns local recordings and YouTube videos into ranked, reframed, captioned shorts—and also includes a **Manual Clipping** workflow for selecting exact moments from long recordings with gaming subtitles, visual effects, transitions, local sound effects/overlays, and an optional **AI Comedy Director**. It runs as a native desktop application on Windows and Apple Silicon Macs. Use **Smart Detection** or **Manual Clipping** without an AI provider or API key, or connect a configured provider when you want AI highlight ranking or AI-assisted comedic editing.

[Quick start](#quick-start) · [How it works](#how-it-works) · [Hardware acceleration](#native-hardware-acceleration) · [Development](#development)

## Illustrated feature showcase

| Analysis and preparation | Framing and export |
| --- | --- |
| ![Speech activity and audio signals lead to a selected clip](docs/assets/illustrations/smart-detection.svg)<br>**Smart Detection**<br>Rank candidates using transcript, audio and other available signals. | ![Two face outlines with a voice activity trace beside the highlighted speaker](docs/assets/illustrations/active-speaker.svg)<br>**Active speaker detection**<br>Combine face tracking, lip motion and voice activity to estimate who is speaking. |
| ![A transcript feeds an AI model that proposes candidate clips](docs/assets/illustrations/ai-analysis.svg)<br>**AI analysis**<br>Use a configured provider to select clips from timestamped context. | ![A landscape frame becomes a portrait crop around the subject](docs/assets/illustrations/video-reframing.svg)<br>**Intelligent reframing**<br>Follow the active subject in a vertical crop. |
| ![A replay curve with a selected interval around its highest peak](docs/assets/illustrations/audience-replay.svg)<br>**Audience replay**<br>Rank intervals using YouTube replay data when available. | ![A portrait clip with timed caption tokens and one emphasized word](docs/assets/illustrations/word-captions.svg)<br>**Animated captions**<br>Highlight words as they are spoken when word timings are available. |
| ![A file passes through desktop processing and becomes an exported clip](docs/assets/illustrations/local-processing.svg)<br>**Local media processing**<br>Import, transcribe, render and export on the desktop. | ![A processor routes work to a speech waveform and a video frame](docs/assets/illustrations/hardware-acceleration.svg)<br>**Hardware acceleration**<br>Use supported hardware for speech inference and encoding, with CPU fallback. |

## How it works

```mermaid
flowchart TD
    Local["Local recording"] --> Source["Prepared source"]
    YouTube["YouTube URL"] --> Download["Download and validate media"]
    Download --> Source
    Source --> Transcript["Load subtitles or transcribe with Whisper"]
    Transcript --> Rank["Select and rank highlight intervals"]
    YouTube -.-> Replay["Replay data when available"]
    Replay -.-> Rank
    Rank --> Frame["Track subjects and plan reframing"]
    Frame --> Encode["Render reframing and captions with FFmpeg"]
    Encode --> Verify["Validate and publish MP4s"]
    Verify --> Export["Generate thumbnails and save project metadata"]
```

For speech input, the pipeline uses an external SRT first, then YouTube subtitles if enabled, then local Whisper. Cached transcripts are reused when applicable. SRT and YouTube subtitles retain cue-level timing.

Each exported project contains MP4s, thumbnails and a `project.json` manifest. The application also records job history and clip metadata in SQLite.

## Highlight detection modes

| Mode | Signals | What it needs |
| --- | --- | --- |
| **Smart Detection** | Speech activity, audio energy, phrases, sentence boundaries, scene changes and optional replay data | A transcript or subtitle track. Missing signals automatically redistribute their share of the score. |
| **AI Analysis** | Timestamped transcript context, with optional Gemini video analysis | Credentials and a model for Gemini, OpenAI or a compatible endpoint. |
| **Most Replayed** | Audience replay peaks | Valid YouTube replay data. |
| **Hybrid Analysis** | AI and replay scores with a configurable weighting | An AI provider and valid YouTube replay data. |

Smart Detection reports a **Highlight Score** based on its ranking heuristics. It can return fewer clips when the source has too few suitable intervals. Failed AI analysis can be retried or switched to Smart Detection using the prepared video and transcript. Replay-dependent modes offer explicit alternatives when replay information is unavailable.

## Manual Clipping & automated editing

Switch to the **Manual Clipping** tab inside **Project** to select exact ranges from a local video without turning the app into a full nonlinear editor:

| Stage | Capabilities |
| --- | --- |
| **Timeline & cutting** | Frame-accurate stepping, zoomable timeline with thumbnails and optional audio waveform, multiple independent clip selections, reordering, undo/redo, lossless stream copy or precise re-encoding, and individual/combined/both export via the shared Queue and Generated Clips library. |
| **Gaming subtitles** | Selected-range transcription reusing local Whisper backends, multi-track and manual speaker identification, speaker-specific colors, expressive typography (`Clean`, `Gaming Comedy`, `Gaming Minimal`, `Custom`), colored outlines, glow, dynamic multi-speaker lanes, word animations, and an in-app **Subtitle Review** workspace with exact FFmpeg/libass frame preview. |
| **Effects, transitions & assets** | Schema-validated editing plans with 11 visual effects (`punch_zoom`, `screen_shake`, `spotlight_zoom`, `freeze_frame`, `grayscale`, `sepia`, `red_rage`, `flash`, `zoom_blur`, `comedic_warp`, `speed_lines`), 7 transitions (`hard_cut`, `crossfade`, `fade_black`, `fade_white`, `slide_left`, `slide_right`, `zoom_in`), headroom-safe SFX mixing with optional ducking, 13 bundled CC0-1.0 graphics/SFX, safe reference-based local asset imports, and an **Editing Review** workspace with short cached FFmpeg previews. |
| **AI Comedy Director (optional)** | Opt-in decision layer reusing your configured `Settings` AI provider and OS keyring (`Manual`, `Text Analysis`, or consent-gated `Visual Context` with bounded `<= 480p` frames). Analyzes selected ranges only (no full-video uploads, no local paths or credentials in prompts), enforces deterministic intensity budgets and flash safety outside the model, protects locked/manual user edits, and supports both Review-First approval and Automatic Generate with offline schema v4 project persistence. |

## Before and after

![Actual frames from a synthetic 16:9 source and the resulting captioned 9:16 MP4 at the same playback time](docs/assets/demos/synthetic-render.svg)

The same instant from the synthetic source and a **6.30-second, 360 × 640** clip rendered by AutoClip Studio with the Impact caption template. The source is an FFmpeg test pattern. The fixture and render settings come from the [media integration smoke test](tests/integration_smoke.py).

## Native hardware acceleration

![Speech inference and video encoding paths on Windows and Apple Silicon macOS](docs/assets/diagrams/native-acceleration.svg)

| Platform | Local transcription inference | Local video encoding |
| --- | --- | --- |
| Windows x86-64 | NVIDIA CUDA via Faster-Whisper or Purfview XXL | FFmpeg with NVIDIA NVENC |
| Apple Silicon macOS | MLX Whisper on Apple Metal | FFmpeg with Apple VideoToolbox |

Transcription prepares timestamped words or segments. Smart Detection uses local scoring, and speaker tracking and crop planning use OpenCV. Encoding runs separately after clip selection and framing. Hardware paths depend on runtime availability. FFmpeg probes hardware encoders before use. CPU inference uses Faster-Whisper and CPU encoding uses FFmpeg with `libx264`.

Windows verification exercised Purfview CUDA inference and NVENC encoding in the same offline job. The macOS paths above describe the implementation. The latest verification run was on Windows. [Historical Smart Detection results](docs/archive/HANDOFF_HISTORY.md#smart-detection)

## Technology stack

| Responsibility | Components |
| --- | --- |
| Desktop application | Python, PySide6 and Qt Multimedia |
| Source acquisition | yt-dlp, FFmpeg and ffprobe |
| Transcription | Faster-Whisper and CTranslate2, Purfview XXL on Windows or MLX Whisper on Apple Silicon |
| Highlight selection | Local Python scoring, YouTube replay analysis and optional provider adapters |
| Reframing and rendering | OpenCV, FFmpeg and ASS captions rendered with libass |
| Local persistence | SQLite, JSON settings and the platform credential store for API keys |
| Packaging | Native launchers, Windows PyInstaller OneDir and Inno Setup, and macOS app bundle |

## System requirements

| | Windows | macOS |
| --- | --- | --- |
| Platform | Windows 11, x86-64 | macOS 13 or newer, Apple Silicon |
| Source runtime | Python 3.12 provisioned by the checkout setup, or a compatible environment | Native ARM64 Python 3.12 |
| Media tools | FFmpeg and ffprobe via checkout setup or a packaged build | FFmpeg and ffprobe with libass support. The setup supports Homebrew's `ffmpeg-full`. |
| Optional hardware | Compatible NVIDIA GPU and drivers for CUDA or NVENC | Apple Silicon media hardware and the MLX runtime |

YouTube imports and initial dependency or speech-model downloads need internet access. YouTube extraction may also need a supported JavaScript runtime, such as Deno. After setup, a local file can be processed offline with Smart Detection and an existing Whisper model or an external subtitle file. Keep enough free space for the source, cached models and rendered clips.

## Installation

Clone the repository and follow the platform steps from the checkout root.

```sh
git clone https://github.com/Rafiester/autoclip_studio.git
cd autoclip_studio
```

### Windows

Open `dist\windows\AutoClip Studio.exe` and follow first-run setup if prompted. To validate the environment or open setup explicitly, use PowerShell.

```powershell
& ".\dist\windows\AutoClip Studio.exe" --check
& ".\dist\windows\AutoClip Studio.exe" --setup
```

The setup wizard scales to the monitor’s DPI. The desktop app uses the bundled Poppins fonts and vector outlines for supported non-editable controls on Windows. Editable inputs use native Qt text rendering.

Once the environment is ready in `runtime\venv`, you can also run `.\runtime\venv\Scripts\python.exe main.py`. An optional PyInstaller OneDir distribution builds to `dist\windows\standalone\AutoClipStudio\AutoClipStudio.exe` and the optional installer builds to `release\AutoClipStudio-Setup-x64.exe`.

### macOS

From a native Apple Silicon terminal with Python 3.12 and Homebrew available:

```sh
brew install ffmpeg-full deno
python3.12 -m venv runtime/venv
runtime/venv/bin/python -m pip install -r requirements.txt
runtime/venv/bin/python main.py
```

You can also launch `dist/macos/AutoClip Studio.app` after building it locally. The bundle launches the source checkout with its prepared Python environment inside `runtime/venv`.

## Quick start

1. Import a local video or paste a YouTube URL.
2. Choose **Smart Detection** for a credential-free job. Select **AI Analysis** or **Hybrid Analysis** if you have configured a compatible provider.
3. Choose the clip count and duration range. Optionally supply an SRT or use available YouTube subtitles.
4. Generate clips, then preview and export the results.

### Manage local storage

Open **Settings → Storage & Cache** to see managed storage, available disk space, and the last scan time. Select cache categories to estimate how much space you can clear. Clearing cache permanently removes eligible files and may require AutoClip Studio to download, transcribe, or analyze a source again.

Use **Clear Generated Clips** to move verified library videos and their eligible thumbnails to the Trash or Recycle Bin. The confirmation shows the estimated size. The system may retain that space until the bin is emptied. AutoClip Studio keeps project history, transcript exports, original imports, and installed models. In-use files and job retry data are protected.

## Software architecture

```mermaid
flowchart TD
    Desktop["PySide6 desktop"] --> Worker["Background job worker"]
    Worker --> Pipeline["Pipeline orchestration"]
    Pipeline --> Analysis["Ingest, transcription and highlight selection"]
    Pipeline --> Render["Reframing, captions and validated media export"]
    Pipeline --> Data["SQLite history and clip records"]
    Pipeline --> Files["Source cache and project files"]
    Analysis -.-> Provider["Optional external AI provider"]
```

- The [pipeline](autoclip_studio/pipeline.py) and [worker](autoclip_studio/worker.py) coordinate progress, cancellation, preparation, analysis retries and export.
- [Smart Detection](autoclip_studio/smart_detection.py) is deterministic and caches accepted intervals against the source, transcript, replay data and selection options.
- [Smart Reframe](autoclip_studio/smart_reframe.py) and [Auto Director](autoclip_studio/auto_director.py) build the crop plan. [Rendering](autoclip_studio/rendering.py) encodes, validates and publishes the result.
- [Settings](autoclip_studio/config.py) and the [runtime/data paths](autoclip_studio/paths.py) keep credentials in Windows Credential Manager or macOS Keychain. Preferences, logs, and job records stay in the platform data directory, while managed runtimes, tools, models, caches, and temp files stay centralized under `runtime/` (`%LOCALAPPDATA%\AutoClip\AutoClip Studio\runtime` for installed builds). Use `AUTOCLIP_DATA_DIR` and `AUTOCLIP_RUNTIME_DIR` to isolate development runs.

The default data root is `%LOCALAPPDATA%\AutoClip\AutoClip Studio` on Windows and `~/Library/Application Support/AutoClip Studio/` on macOS.

## Documentation

| Reference | Contents |
| --- | --- |
| [Handoff and verification](HANDOFF.md) | Current implementation, verification status and open issues |
| [Historical handoff](docs/archive/HANDOFF_HISTORY.md) | Detailed implementation reports, test results and benchmarks |
| [Speech-to-text audit](docs/research/speech-to-text-audit.md) | Transcription backends and technical evaluation |
| [Development optimization plan](docs/development/optimization-plan.md) | Performance priorities and implementation evidence |
| [Facebook Reels publishing guide](docs/guides/FACEBOOK_PUBLISHING.md) | Account setup, scheduling, and publishing verification |
| [OpenReel component audit](docs/research/OPENREEL_COMPONENT_AUDIT.md) | Architecture comparison and adaptation decisions |
| [Optimization report](docs/research/OPENREEL_P0_OPTIMIZATION_REPORT.md) | Windows measurements and rollback instructions |
| [Manual Clipping & AI Director report](docs/manual-clipping/FINAL_ACCEPTANCE_REPORT.md) | Phases 0–4 architecture, verification, privacy, and acceptance summary |
| [Third-party notices](docs/THIRD_PARTY_NOTICES.md) | Dependency licenses and adapted caption diagnostics |

## Development

Read [AGENTS.md](AGENTS.md) for the repository workflow. Use the existing virtual environment and native media tools.

```powershell
# Windows bootstrap launcher, optional OneDir distribution and optional installer
.\runtime\venv\Scripts\python.exe packaging/build.py
.\runtime\venv\Scripts\python.exe packaging/build.py --standalone
.\runtime\venv\Scripts\python.exe packaging/build.py --installer
```

The installer build also requires Inno Setup. Use `--iscc` to point to its compiler if needed. Building the native macOS launcher requires the Xcode Command Line Tools.

```sh
# macOS app bundle and optional DMG
runtime/venv/bin/python packaging/build_macos.py
runtime/venv/bin/python packaging/build_macos.py --dmg
```

## Testing and quality assurance

```powershell
.\runtime\venv\Scripts\python.exe -m pytest
.\runtime\venv\Scripts\python.exe -m tests.integration_smoke
```

```sh
runtime/venv/bin/python -m pytest
runtime/venv/bin/python -m tests.integration_smoke
```

The suite covers ranking, job recovery, persistence, captions, output integrity and media playback. The integration smoke test creates its own media and validates a rendered MP4. See the [verification status](HANDOFF.md#verification-status) and [historical Smart Detection results](docs/archive/HANDOFF_HISTORY.md#smart-detection).

## Roadmap

| Status | Work |
| --- | --- |
| Shipped in the current source | AI Auto Clipping (Smart Detection, replay and AI modes, active-speaker reframing, podcast captions) and Manual Clipping Phases 0–4 (timeline selection, lossless/precise cutting, selected-range gaming subtitles, 11 visual effects, 7 transitions, bundled/local Asset Library, SFX mixing, and optional AI Comedy Director) |
| Profiled | Generated Clips and queue refresh performance |
| Pending platform verification | Native Apple Silicon validation for Manual Clipping Phases 0–4, optional user-authorized live AI Director semantic testing, and fresh standalone packaging builds |

See the [optimization report](docs/research/OPENREEL_P0_OPTIMIZATION_REPORT.md) for refresh measurements and the [implementation handoff](HANDOFF.md) for current status.

## Contributing

When reporting a problem, include the operating system, source type, detection mode and steps to reproduce. Share only media you have permission to share. Remove credentials and private media paths from logs. For a change proposal, describe the affected workflow and include relevant test results. Update diagrams when pipeline behavior changes and illustrations when the underlying capability changes.

## Credits and license

The official AutoClip Studio mark comes from the [application assets](autoclip_studio/assets/). The bundled Poppins font ships under the [SIL Open Font License](autoclip_studio/assets/fonts/poppins/OFL.txt). The [third-party notices](docs/THIRD_PARTY_NOTICES.md) credit the dependencies and document the applicable license for the OpenReel-derived caption diagnostics.

The repository currently contains no project-wide license file. The listed component licenses apply to their respective components.
