# AutoClip Studio handoff

## Current architecture

- [main.py](main.py) enters the native PySide6 desktop application in [gui.py](autoclip_studio/gui.py). Qt Widgets provide the Project, Processing Queue, Generated Clips, Caption Templates, Publishing Studio, and Settings workspaces. Shared theme tokens, Lucide icons, and opaque dropdowns live in [the UI package](autoclip_studio/ui/).
- The desktop session gate is acquired before splash or setup. The GUI adopts launcher ownership, and a redundant launch activates the existing session. Setup and media workers remain separately owned. Shutdown handles cancellation and settings flush.
- The [worker](autoclip_studio/worker.py) runs the [pipeline](autoclip_studio/pipeline.py) in the background. The pipeline ingests media, obtains or imports a transcript, selects highlights, applies framing and captions, then encodes, validates, and publishes clips.
- [SettingsStore](autoclip_studio/config.py) handles preferences, [SQLite](autoclip_studio/database.py) stores job history and the clip library, and [platform paths](autoclip_studio/paths.py) locate caches, logs, settings, and outputs. Credentials use Windows Credential Manager or macOS Keychain.
- [Performance management](autoclip_studio/performance.py) caches static hardware capabilities off the UI thread. Live thermal and memory checks run during active processing. Eco, Balanced, and Turbo profiles retain CPU fallback.

## Implemented features

- Project accepts YouTube and local media, optional SRT files, and source preview metadata. Audience Replay is shown when YouTube supplies it. The workspace supports output formats, composition previews, caption presets, framing, and queue submission with a settings snapshot.
- Highlight selection offers AI, Audience Replay, Hybrid, and deterministic [Smart Detection](autoclip_studio/smart_detection.py). Smart Detection caches accepted intervals based on source, transcript, replay, and selection inputs.
- [Smart Reframe](autoclip_studio/smart_reframe.py) and [Auto Director](autoclip_studio/auto_director.py) plan crops and speaker framing with optional YuNet and built-in Haar fallback. [Rendering](autoclip_studio/rendering.py) applies the crop plan and ASS captions with FFmpeg, then validates the export.
- Processing Queue supports progress, cancellation, and retry. Generated Clips supports local playback, preview thumbnail selection, and bulk actions. Caption Templates provides previews and styling controls.
- Storage & Cache inventories managed data and protects active jobs, reusable queued inputs, previews, and clips referenced by publishing. Verified generated files use platform Trash support.
- Publishing Studio supports Facebook Reels drafts, uploads, scheduling, and queue reconciliation. The implementation uses [a background service](autoclip_studio/publishing.py) and stores credentials in the OS vault. Authorized live Facebook Page verification remains pending.

## Platform behavior and implementation decisions

| Area | Windows | macOS |
| --- | --- | --- |
| Launch and identity | Windowless source launcher and Job Object, plus PyInstaller OneDir. AppUserModelID is AutoClip.Studio. | Apple Silicon app bundle hosts CPython from the project venv on the AppKit main thread. Bundle ID is com.autoclip.studio. Finder and Dock reopen activate the GUI. |
| Display and typography | Qt backing store and the native WinForms splash honor per-monitor DPI. Qt uses DirectWrite and bundled Poppins. | Approved bundled Poppins typography uses Qt's native CoreText path. |
| Playback | Qt Multimedia preview uses Windows-managed graphics by default. A per-app Windows Graphics preference targets the managed pythonw.exe for source launches or the packaged GUI executable for OneDir. | Qt Multimedia selects the native AVFoundation backend. |
| Media acceleration | Supported paths include Purfview CUDA transcription and FFmpeg NVENC export, with CPU alternatives. | Supported paths include MLX Whisper on Metal and FFmpeg VideoToolbox export, with CPU alternatives. |

- Widget text is CPU-rasterized. Preview adapter selection is independent of CUDA, NVENC, and CPU fallback.
- Performance Settings shows cached capabilities and on-demand technical details. Legacy Gaming Mode settings are ignored while saved performance profiles are preserved.
- Thumbnail selection uses a background reader. Rendering shares source metadata across clips, validates each output, and reports caption diagnostics as advisories. [Optimization report](docs/research/OPENREEL_P0_OPTIMIZATION_REPORT.md)

## Windows typography

**OPEN — Owner visual acceptance pending.**

- Recovery reference is the original Qt setup in 92d62fe and 4e8c076 and Poppins adoption in 498add8. Both current entry paths use QApplication with unmodified arguments. Native Qt Widgets keep platform-default font strategy, hinting, antialiasing, and display scaling. Qt 6.8 selects DirectWrite on Windows and uses the native Cocoa/CoreText path on macOS.
- Both platforms register the original bundled Poppins Regular, Medium, SemiBold, and Bold, with application and stylesheet inheritance for semantic roles. The existing specialized monospace and video caption fonts remain separate.
- The Windows launcher splash keeps its independent WinForms rendering and per-monitor DPI. The recovery retains the later device-pixel-ratio refresh, tile sizing, and deferred speech-probe shutdown fixes.
- Earlier typography experiments are historical. The recovered Project view is available for owner inspection. Automated or technical verification does not establish visual acceptance.

## Other open items

- Live Facebook Page upload and scheduling still need an authorized account. The Phase 2 report also leaves native Windows publishing verification pending. [Facebook verification checklist](docs/guides/FACEBOOK_PUBLISHING.md#manual-live-end-to-end-verification-checklist)
- Earlier Windows runs reported a YouTube preview debounce assertion against a legacy status widget and a close-during-dependency-scan failure reproduced before and after the optimization change. Current reproducibility is unverified. The deferred speech-probe shutdown crash was addressed separately. [Historical handoff](docs/archive/HANDOFF_HISTORY.md)
- Public macOS distribution remains dependent on Developer ID signing and notarization. Local app bundle and DMG validation is recorded in the historical handoff.

## Verification status

- **Native Windows recovery** — The existing source launcher opened the Project view at 125% in per-monitor v2 mode. The native Qt font check matched all four resolved Poppins faces to the bundled TTF glyph and metrics tables. The launch used isolated data. macOS runtime verification was unavailable.
- **Windows desktop and media** — Earlier native checks covered source and OneDir launch, redundant-launch activation, shutdown, preview playback, CUDA and CPU transcription, and NVENC export. These results are scoped to their recorded revisions.
- **macOS** — Prior Apple Silicon verification covered the native app and DMG, playback, MLX and VideoToolbox media paths, and the performance UI. These results are scoped to their recorded revisions.
- **Documentation cleanup** — Verification covered the documentation diff, archival fidelity, and a static review of the two typography test files.

## Next development priorities

1. Review the recovered Windows Project view with the owner and record visual acceptance when given.
2. Complete authorized Facebook publishing verification and the pending native Windows publishing check.
3. Revisit the recorded Windows preview and dependency-scan issues when new evidence or work on those paths warrants it.

## References

- [README and architecture overview](README.md#software-architecture)
- [Publishing Studio service and UI handoff](docs/development/PUBLISHING_STUDIO_HANDOFF.md) and [Facebook Reels integration guide](docs/guides/FACEBOOK_PUBLISHING.md)
- [Speech-to-text audit](docs/research/speech-to-text-audit.md) and [optimization plan](docs/development/optimization-plan.md)
- [OpenReel component audit](docs/research/OPENREEL_COMPONENT_AUDIT.md) and [Windows optimization evidence](docs/research/OPENREEL_P0_OPTIMIZATION_REPORT.md)
- [Earlier Windows Project capture](docs/archive/windows-rendering/F-matched-project.png) and [native splash capture](docs/archive/windows-rendering/F-native-splash.png)
- [Complete historical handoff](docs/archive/HANDOFF_HISTORY.md). Consult the relevant sections when needed. See the [historical path mappings](docs/archive/README.md) for relocated references.
