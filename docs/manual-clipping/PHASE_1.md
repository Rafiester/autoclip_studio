# Phase 1 implementation

Manual Clipping runs inside the existing Project tab. It imports local video through managed FFprobe metadata and Qt playback, inspects adjacent decoded frames, edits and orders independent ranges, and saves and reopens local projects. It sends real Clean Cut jobs through the existing Queue and registers completed files in Generated Clips. The table and screenshots record the original phase. See the [current timeline workspace and controls](MEDIA_PIPELINE.md#select-and-edit-ranges).

| Milestone | Outcome |
| --- | --- |
| 1.1 Baseline | Phase 0 handover reconciled against commit 6cf4e1d. Nine focused baseline tests passed. |
| 1.2–1.3 Source and playback | Background metadata, existing Qt player and fullscreen, track picker, and actual decoded PTS inspection. |
| 1.4–1.5 Timeline and ranges | Ruler scrub, anchored zoom, range handles, direct time edits, reorder, bounded history, frame marking and nearby frame snap. |
| 1.6 Optional media | Bounded visible thumbnails and an on-demand audio envelope. Both use cancellable tasks. |
| 1.7 Persistence | Atomic versioned JSON, dirty-state confirmation, round trip and native relink after rename. |
| 1.8 Export | Precise and compatible stream copy, Individual, Combined and Both, AAC tracks, validated output, CPU and native NVENC. |
| 1.9 Integration | Immutable job snapshot, Queue, retry/cancel, and existing Clips playback with unscored Manual rows. |
| 1.10 Verification | Windows source desktop, local media fixtures, regression groups, screenshots and benchmark. See TEST_RESULTS.md for remaining platform and coverage gaps. |

## Windows captures

- [Dark timeline, waveform and selections](screenshots/phase-1/dark-selection.png)
- [Light editing setup](screenshots/phase-1/light-editing.png)
- [Completed Queue entry](screenshots/phase-1/light-queue.png)
- [Generated Clips](screenshots/phase-1/light-generated.png)
- [Narrow workspace](screenshots/phase-1/light-narrow.png)

See [source and job contracts](CONTRACTS.md), [media pipeline](MEDIA_PIPELINE.md), [benchmarks](PERFORMANCE.md) and [test evidence](TEST_RESULTS.md).
