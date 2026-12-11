# AutoClip Studio handoff

## Current architecture

- [main.py](main.py) enters the native PySide6 desktop application in [gui.py](autoclip_studio/gui.py). Qt Widgets provide the Project, Processing Queue, Generated Clips, Caption Templates, Publishing Studio, and Settings workspaces. Shared theme tokens, Lucide icons, and opaque dropdowns live in [the UI package](autoclip_studio/ui/).
- The desktop session gate is acquired before splash. Native launchers ([Launcher.cs](packaging/launcher/Launcher.cs), [Launcher.m](packaging/macos/Launcher.m)) display only the compact splash and headlessly bootstrap the Tier-1 GUI runtime (`uv`, Python 3.12, `PySide6`, and core UI packages) via `scripts/setup.py --bootstrap-gui` before opening the main workspace directly. All media tools, AI/vision libraries, and models are managed lazily from **Settings → Dependencies** (`DependencyManagerView`) while media workers remain separately owned. Shutdown handles cancellation and settings flush.
- The [worker](autoclip_studio/worker.py) runs the [pipeline](autoclip_studio/pipeline.py) in the background. The pipeline ingests media, obtains or imports a transcript, selects highlights, applies framing and captions, then encodes, validates, and publishes clips.
- [SettingsStore](autoclip_studio/config.py) handles preferences, [SQLite](autoclip_studio/database.py) stores job history and the clip library, and [runtime paths](autoclip_studio/runtime_paths.py) / [platform paths](autoclip_studio/paths.py) centralize all managed Python (`runtime/python`), venv (`runtime/venv`), CLI tools (`runtime/tools`), AI models (`runtime/models`), caches (`runtime/cache`), and temp scratch (`runtime/temp`) while keeping user settings, SQLite history, exported clips, and logs in `DATA_ROOT` (and writable `<DATA_ROOT>/runtime` for frozen/installed builds). Native launchers live at `dist/windows/AutoClip Studio.exe` and `dist/macos/AutoClip Studio.app`. Credentials use Windows Credential Manager or macOS Keychain.
- [Performance management](autoclip_studio/performance.py) caches static hardware capabilities off the UI thread. Live thermal and memory checks run during active processing. Eco, Balanced, and Turbo profiles retain CPU fallback.

## Implemented features

- Manual Clipping puts Selected Clips at the upper left and the native player at the upper right, with adjustable splitters and a full-width timeline below. Click to seek and set an anchor, Shift-click to mark or adjust a range, then choose Add Selection. The grouped timeline toolbar keeps Proceed to Editing at the right edge. When zoomed in, drag the horizontal scrollbar or use Shift + mouse wheel to pan without seeking. [Manual Clipping media and timeline guide](docs/manual-clipping/MEDIA_PIPELINE.md)
- Manual Clip recognizes MPEG-TS by FFprobe metadata. FFprobe diagnostics are captured separately from metadata JSON. Timestamp checks sample a bounded set of packets. Large continuous recordings open directly in Qt, and smaller files can use an indexed stream-copy preview. When duration is missing or the sample detects timestamp jumps, Manual Clip uses a normalized timeline. The original source stays linked and export presets are unchanged. Windows playback, seeking, and A/V sync after export were verified with generated TS fixtures. Native macOS playback remains unverified.
- Project accepts YouTube and local media, optional SRT files, and source preview metadata. Audience Replay is shown when YouTube supplies it. YouTube preview fetches direct CDN thumbnails and official oEmbed title/channel concurrently (~0.85–1.06 s progressive display vs ~3.5 s full `yt-dlp` extraction without `--sleep-requests`) with shared HTTP keep-alive sessions, spinners, and stale-request cancellation. The workspace supports output formats, composition previews, caption presets, framing, and queue submission with a settings snapshot.
- Highlight selection offers AI, Audience Replay, Hybrid, and deterministic [Smart Detection](autoclip_studio/smart_detection.py). Smart Detection caches accepted intervals based on source, transcript, replay, and selection inputs.
- [Smart Reframe](autoclip_studio/smart_reframe.py) and [Auto Director](autoclip_studio/auto_director.py) plan crops and speaker framing with optional YuNet and built-in Haar fallback. [Rendering](autoclip_studio/rendering.py) applies the crop plan and ASS captions with FFmpeg, then validates the export.
- Processing Queue supports non-blocking background subprocess cancellation (`ProcessManager.cancel(background=True)`), an explicit initialization guard (`model_initialization`) during synchronous Faster-Whisper/MLX model loads, persistent partial-update download progress merging with ~5 Hz coalescing, and retry. Generated Clips supports local playback, preview thumbnail selection, and bulk actions. Caption Templates provides previews and styling controls.
- Storage & Cache inventories managed data and protects active jobs, reusable queued inputs, previews, and clips referenced by publishing. Verified generated files use platform Trash support.
- Settings opens on General from the sidebar and keeps explicit category shortcuts. **Settings → Dependencies** (`DependencyManagerView`) consolidates system/hardware compatibility, Cloud-only transcription preference, compact separator-divided dependency rows with dynamic inline progress during installs, Whisper model management, and collapsible diagnostics (`setup.log`/`launcher.log` & redacted JSON diagnostics). When required processing tools are absent at startup, MainWindow shows a dismissible Missing Dependency banner (`Open Dependencies` / `Dismiss`), and video/transcription actions validate required components lazily with direct `Open Dependencies` navigation.
- Publishing Studio supports Facebook Reels drafts, uploads, scheduling, and queue reconciliation. The implementation uses [a background service](autoclip_studio/publishing.py) and stores credentials in the OS vault. Authorized live Facebook Page verification remains pending.

## Platform behavior and implementation decisions

| Area | Windows | macOS |
| --- | --- | --- |
| Launch and identity | Windowless source launcher and Job Object, plus PyInstaller OneDir. AppUserModelID is AutoClip.Studio. | Apple Silicon app bundle hosts CPython from the project venv on the AppKit main thread. Bundle ID is com.autoclip.studio. Finder and Dock reopen activate the GUI. |
| Display and typography | Qt uses native display scaling with vector text for supported non-editable controls. The Windows launcher splash honors per-monitor DPI. | Qt uses its native display and font rendering. |
| Playback | Qt Multimedia preview uses Windows-managed graphics by default. A per-app Windows Graphics preference targets the managed pythonw.exe for source launches or the packaged GUI executable for OneDir. | Qt Multimedia selects the native AVFoundation backend. |
| Media acceleration | Supported paths include Purfview CUDA transcription and FFmpeg NVENC export, with CPU alternatives. | Supported paths include MLX Whisper on Metal and FFmpeg VideoToolbox export, with CPU alternatives. |

- Widget text is CPU-rasterized. Preview adapter selection is independent of CUDA, NVENC, and CPU fallback.
- Performance Settings shows cached capabilities and on-demand technical details. Legacy Gaming Mode settings are ignored while saved performance profiles are preserved.
- Thumbnail selection uses a background reader. Rendering shares source metadata across clips, validates each output, and reports caption diagnostics as advisories. [Optimization report](docs/research/OPENREEL_P0_OPTIMIZATION_REPORT.md)

## Windows typography

**RESOLVED — Owner visual approval received.**

- A shared registration path loads bundled Poppins Light, Regular, Medium, SemiBold, and Bold on Windows and macOS. The QApplication font and shared QSS supply the existing semantic roles. Monospace and video caption fonts remain separate.
- For the current weight hierarchy and native comparisons, see [Typography refinement](docs/typography-refinement/README.md).
- The [Windows renderer](autoclip_studio/ui/vector_text.py) shapes text with `QTextLayout` and paints antialiased glyph outlines through a proxy style and custom controls. Editable inputs and monospace widgets use native text rendering. macOS keeps the native Qt text path.
- The standalone `SetupWizard.cs` and macOS Cocoa setup wizard were removed and consolidated into [dependency_view.py](autoclip_studio/ui/dependency_view.py); launcher `--setup` opens the main window directly on `settings.dependencies`.

## Other open items

- Live Facebook Page upload and scheduling still need an authorized account. The Phase 2 report also leaves native Windows publishing verification pending. [Facebook verification checklist](docs/guides/FACEBOOK_PUBLISHING.md#manual-live-end-to-end-verification-checklist)
- Earlier Windows runs reported a YouTube preview debounce assertion against a legacy status widget and a close-during-dependency-scan failure reproduced before and after the optimization change. Current reproducibility is unverified. The deferred speech-probe shutdown crash was addressed separately. [Historical handoff](docs/archive/HANDOFF_HISTORY.md)
- Public macOS distribution remains dependent on Developer ID signing and notarization. Local app bundle and DMG validation is recorded in the historical handoff.

## Verification status

- **Approved Windows typography transfer** — The owner visually approved the transferred Windows rendering. This review covered source, Git diffs, dependency and packaging references, and launcher metadata. The executable’s exact build provenance and current runtime behavior were outside static verification.
- **Windows desktop and media** — Earlier native checks covered source and OneDir launch, redundant-launch activation, shutdown, preview playback, CUDA and CPU transcription, and NVENC export. These results are scoped to their recorded revisions.
- **macOS** — Prior Apple Silicon verification covered the native app and DMG, playback, MLX and VideoToolbox media paths, and the performance UI. These results are scoped to their recorded revisions.

## Next development priorities

1. Complete authorized Facebook publishing verification and the pending native Windows publishing check.
2. Revisit the recorded Windows preview and dependency-scan issues when new evidence or work on those paths warrants it.

## References

- [README and architecture overview](README.md#software-architecture)
- [Publishing Studio service and UI handoff](docs/development/PUBLISHING_STUDIO_HANDOFF.md) and [Facebook Reels integration guide](docs/guides/FACEBOOK_PUBLISHING.md)
- [Speech-to-text audit](docs/research/speech-to-text-audit.md) and [optimization plan](docs/development/optimization-plan.md)
- [OpenReel component audit](docs/research/OPENREEL_COMPONENT_AUDIT.md) and [Windows optimization evidence](docs/research/OPENREEL_P0_OPTIMIZATION_REPORT.md)
- [Earlier Windows Project capture](docs/archive/windows-rendering/F-matched-project.png) and [native splash capture](docs/archive/windows-rendering/F-native-splash.png)
- [Complete historical handoff](docs/archive/HANDOFF_HISTORY.md). Consult the relevant sections when needed. See the [historical path mappings](docs/archive/README.md) for relocated references.
