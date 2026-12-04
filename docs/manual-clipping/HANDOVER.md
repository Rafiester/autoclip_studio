# Handover

Read STATUS.md and this directory, inspect Git status and the implementation, and resume from the verified checkpoint. Do not restart completed Phase 0 work. Phase 1 requires separate authorization.

## Source map

- autoclip_studio/gui.py mounts MainWindow.project_tabs, project_workflows and ManualClippingWorkspace. It releases the Manual source on shutdown.
- autoclip_studio/manual_project.py defines ManualProject, MediaSource, ClipRange, EditingSettings and SelectionState.
- autoclip_studio/ui/manual_clipping/ contains the workspace, Qt playback adapter, timeline, selected clips and Editing Setup. Manual state lives in the workspace.
- tests/test_manual_clipping.py covers range and settings contracts and Project integration. tests/manual_clipping_native_smoke.py uses the source entry point with isolated settings, SQLite and synthetic videos. Run it with the project Python on a desktop session.
- This directory includes the architecture, contracts, recorded decisions, test matrix, test results, phase report and app captures.

## Verification and continuation

Commands and outcomes are in TEST_RESULTS.md. Keep the seven pre-existing untracked roadmap documents out of implementation commits. Existing Windows typography is owner-approved and the global rendering configuration is outside this feature.

For separately authorized Phase 1, start with a presentation-timestamp and seek interface using the existing process discovery and playback patterns. Add constant- and variable-frame-rate fixture checks before wiring exact frame steps or snapping. Preserve millisecond range boundaries as the editable project clock and keep frame IDs and later export offsets explicit. Read CONTRACTS.md for output order, transition overlap and subtitle offset conventions.
