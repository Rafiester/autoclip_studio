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
| Display and typography | Qt backing store and the native WinForms splash honor per-monitor DPI. See the experimental typography baseline below. | Approved bundled Poppins typography uses Qt's native CoreText path. |
| Playback | Qt Multimedia preview uses Windows-managed graphics by default. A per-app Windows Graphics preference targets the managed pythonw.exe for source launches or the packaged GUI executable for OneDir. | Qt Multimedia selects the native AVFoundation backend. |
| Media acceleration | Supported paths include Purfview CUDA transcription and FFmpeg NVENC export, with CPU alternatives. | Supported paths include MLX Whisper on Metal and FFmpeg VideoToolbox export, with CPU alternatives. |

- Widget text is CPU-rasterized. Preview adapter selection is independent of CUDA, NVENC, and CPU fallback.
- Performance Settings shows cached capabilities and on-demand technical details. Legacy Gaming Mode settings are ignored while saved performance profiles are preserved.
- Thumbnail selection uses a background reader. Rendering shares source metadata across clips, validates each output, and reports caption diagnostics as advisories. [Optimization report](docs/research/OPENREEL_P0_OPTIMIZATION_REPORT.md)

## Windows typography

**OPEN — Owner visual acceptance pending.**

- **Experimental baseline** — Commit d38e697 uses Qt's GDI font backend, grayscale antialiasing, and bundled AutoClip Sans. The current flags are PreferDefaultHinting and PreferAntialias combined with NoSubpixelAntialias.
- **Owner feedback** — Color fringing has reportedly improved. The owner still reports rough glyph edges and insufficient smoothness.
- **Evaluation** — This configuration is available for comparison while alternative native backends, font assets, and hinting settings are evaluated. Earlier rendering experiments are historical findings. The [Native Typography Policy](AGENTS.md#native-typography-policy) defines the required outcomes. Technical checks and reported improvements leave visual acceptance pending.

### Typography test audit

| Assertion | Potential constraint |
| --- | --- |
| [test_ui_theme.py, font assets and registration](tests/test_ui_theme.py#L47) | Requires exact Poppins and AutoClip Sans asset filenames, the platform-specific registered family, and four named styles. Asset and license checks support packaging while those assets ship. |
| [test_ui_theme.py, widget and log roles](tests/test_ui_theme.py#L96) | Pins ordinary widgets to the exact platform family and excludes that family from logs. Preserve role sizing, weight hierarchy, and monospace log behavior when evaluating changes. |
| [test_ui_theme.py, theme switch and splash](tests/test_ui_theme.py#L141) | Pins PreferDefaultHinting for the splash title and themed section label on every platform where the test runs. The section weight check covers a separate role requirement. |
| [test_theme_system.py, font assets and registration](tests/test_theme_system.py#L24) | Requires exact Poppins assets and its license, and pins the platform-specific registered family. |
| [test_theme_system.py, roles and fractional icons](tests/test_theme_system.py#L59) | Pins exact family and face names for text roles in both themes. The same test checks role sizes and fractional-DPI icon dimensions. |

The two files contain no direct assertion of a font backend or QFont style strategy. This audit was read-only.

## Other open items

- Live Facebook Page upload and scheduling still need an authorized account. The Phase 2 report also leaves native Windows publishing verification pending. [Facebook verification checklist](docs/FACEBOOK_PUBLISHING.md#manual-live-end-to-end-verification-checklist)
- Earlier Windows runs reported a YouTube preview debounce assertion against a legacy status widget and a close-during-dependency-scan failure reproduced before and after the optimization change. Current reproducibility is unverified. The deferred speech-probe shutdown crash was addressed separately. [Historical handoff](docs/archive/HANDOFF_HISTORY.md)
- Public macOS distribution remains dependent on Developer ID signing and notarization. Local app bundle and DMG validation is recorded in the historical handoff.

## Verification status

- **Windows typography baseline** — The d38e697 report records native checks at 125% DPI, four exact face matches, and Light and Dark observations. The preceding AutoClip Sans integration reports four focused tests passing. Both are prior technical evidence. Owner visual acceptance is pending.
- **Windows desktop and media** — Earlier native checks covered source and OneDir launch, redundant-launch activation, shutdown, preview playback, CUDA and CPU transcription, and NVENC export. These results are scoped to their recorded revisions.
- **macOS** — Prior Apple Silicon verification covered the native app and DMG, playback, MLX and VideoToolbox media paths, and the performance UI. These results are scoped to their recorded revisions.
- **Documentation cleanup** — Verification covered the documentation diff, archival fidelity, and a static review of the two typography test files.

## Next development priorities

1. Compare the GDI baseline with candidate native typography configurations in one representative Windows UI at the same display scale. Review glyph edges, spacing, and weight with the owner before closing the issue.
2. Complete authorized Facebook publishing verification and the pending native Windows publishing check.
3. Revisit the recorded Windows preview and dependency-scan issues when new evidence or work on those paths warrants it.

## References

- [README and architecture overview](README.md#software-architecture)
- [Publishing Studio service and UI handoff](docs/PUBLISHING_STUDIO_HANDOFF.md) and [Facebook Reels integration guide](docs/FACEBOOK_PUBLISHING.md)
- [Speech-to-text audit](docs/speech-to-text-audit.md) and [optimization plan](docs/optimization-plan.md)
- [OpenReel component audit](docs/research/OPENREEL_COMPONENT_AUDIT.md) and [Windows optimization evidence](docs/research/OPENREEL_P0_OPTIMIZATION_REPORT.md)
- [Earlier Windows Project capture](docs/windows-rendering/F-matched-project.png) and [native splash capture](docs/windows-rendering/F-native-splash.png)
- [Complete historical handoff](docs/archive/HANDOFF_HISTORY.md). Consult the relevant sections when needed. Original repository-relative references are written from the repository root.
