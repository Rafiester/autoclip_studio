# Handover

Read STATUS.md and this directory, inspect Git state and actual source, and continue from the verified checkpoint. Preserve Phase 0 and Phase 1 behavior. Phase 2 requires separate authorization.

## Implementation map

- autoclip_studio/gui.py keeps both Project tabs and submits a serialized ManualProject snapshot into the existing Queue.
- autoclip_studio/manual_project.py owns the millisecond selection and composition contract. manual_files.py provides version 1 project JSON and source signature checks.
- autoclip_studio/manual_media.py handles metadata, PTS-driven frame inspection and managed FFmpeg waveform processing. Stable Qt playback and source controls live in ui/manual_clipping. tasks.py and timeline_media.py own cancellable single-flight work and the thumbnail cache.
- autoclip_studio/manual_export.py implements precise and keyframe-limited stream-copy extraction. Verified part videos can be assembled in selection order without repeated encoding in Both mode.
- worker.py and database.py execute and persist Manual jobs in the existing lifecycle. ui/queue_workspace.py and ui/clips_workspace.py expose manual stages, media metadata and unscored outputs.
- tests/test_manual_media_export.py and tests/manual_clipping_native_smoke.py exercise local synthetic media and the real source application. Use the existing project Python and media tools. No new runtime dependencies.

TEST_RESULTS.md records commands, completed checks, baseline problems and open platform checks. PERFORMANCE.md records measured workloads. MEDIA_PIPELINE.md and CONTRACTS.md are the implementation reference for exact timing and file behavior.

For Phase 2, build cue mapping with half-open source ranges, stable UUIDs and composed offsets before connecting subtitle generation. Keep transitions and contextual effects as future transforms with explicit timing behavior. This host has Windows evidence only. Verify the Apple Silicon bundle and hardware path before claiming cross-platform acceptance.
