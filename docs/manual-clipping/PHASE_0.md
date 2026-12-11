# Phase 0 implementation

The selection workspace is available under Project > Manual Clipping. The AI Auto Clipping tab is the default and keeps its nested Link and Local forms. The table and screenshots record the original phase. See the [current timeline workspace and controls](MEDIA_PIPELINE.md#select-and-edit-ranges).

| Milestone | Outcome |
| --- | --- |
| 0.1 Reconnaissance | Mapped the native entry point, shared Qt components, persistence, queue, dependency discovery, and processing modules. Recorded the Windows startup and rendering baseline. |
| 0.2 Project integration | Added exactly two Project workflow tabs and kept the existing sidebar routes. |
| 0.3 Workspace shell | Added local file import/drop, source metadata, letterboxed preview, selected clips, and a fixed action bar. Narrow layouts stack the panels with vertical scrolling. |
| 0.4 Timeline | Added time ruler, playhead, temporary handles, numbered committed ranges, active range, zoom, horizontal timeline navigation and fit. Thumbnail and waveform track labels explain availability. |
| 0.5 Editing Setup | Added an internal configuration step with project summary, output mode, presets, subtitles, transitions, effects, audio, AI Director and export. Generate is disabled. |
| 0.6 State and contracts | Preserved both mounted workflows, range IDs and explicit output order. Added bounded history, scoped supported shortcuts, and a documented millisecond contract. |
| 0.7 Stabilization | Exercised native Windows and local fixtures. See TEST_RESULTS.md for the verification gates and outstanding evidence. |

## Deferred capabilities

Manual project-file persistence, exact frame operations, frame snapping, decoded timeline thumbnails, real audio waveforms, export, rendering, speaker-aware captions, effects, transitions, contextual sounds and AI requests belong to later phases. Session-local planning options are available now and require no credentials or new application dependencies.

## Windows captures

These captures use synthetic local video. The smoke harness captures the application widget tree and includes the live video sink frame in the preview area where Qt uses a separate native surface.

- [Dark empty workspace](screenshots/dark-empty.png)
- [Dark timeline and selected clips](screenshots/dark-selection.png)
- [Light timeline and selected clips](screenshots/light-selection.png)
- [Narrow light workspace](screenshots/light-narrow.png)
- [Light Editing Setup](screenshots/light-editing.png)

See [status](STATUS.md), [architecture](ARCHITECTURE.md), [contracts](CONTRACTS.md), and [test results](TEST_RESULTS.md).
