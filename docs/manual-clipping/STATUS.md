# Status

- **Current phase** Phase 1, Manual Timeline, Media Playback and Clipping Engine.
- **Current milestone** 1.10 stabilization.
- **Phase status** Implementation verified on Windows. Full cross-platform acceptance remains open.
- **Completed** FFprobe source metadata, actual decoded frame navigation, selection editing and zoom, thumbnails, optional waveform, project save/open and source relink, three output modes, precise and compatible stream copy, and existing Queue and Clips integration.
- **Last verified checkpoint** Native Windows source smoke at 125% scaling, real end-to-end Both export, renamed-source round trip, 18 real-media tests, focused Project and regression groups, and existing media render smoke.
- **Outstanding** Native Apple Silicon playback and VideoToolbox, the representative 1.8 GB gameplay workload, and the full repository suite. Phase 0 baseline-only typography failures remain recorded.

## Next action

Run the native Manual Clipping smoke on the Apple Silicon source bundle with the existing project virtual environment and verify VideoToolbox and AVFoundation. After separate authorization for Phase 2, begin with source-timed subtitle cue mapping tests against ManualProject.composition() for reordered ranges and captions that cross range boundaries. Do not restart the Phase 1 workspace.
