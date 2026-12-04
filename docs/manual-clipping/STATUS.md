# Status

- **Current phase** Phase 0, Manual Clipping and Editing Setup UI foundation
- **Current milestone** 0.7 stabilization
- **Phase status** Implementation is complete and the Windows native checkpoints pass. Full acceptance remains incomplete pending macOS native verification. Existing regression issues and unrun checks are recorded separately.
- **Completed** Source and UI modules, state and workflow integration, dark and light screenshots, architecture, contracts, and regression evidence.
- **Last verified checkpoint** Nine focused Project tests, native Windows workspace and playback smoke at 125% scaling, targeted regression groups, and NVENC and CPU media smoke.
- **Active blocker** This host cannot run the Apple Silicon bundle or its AVFoundation preview.

Manual project persistence, exact frame operations, thumbnail and waveform generation, and processing or export are deferred as specified for Phase 0.

## Next action

Run the native Manual Clipping smoke on Apple Silicon with the existing project virtual environment and check startup from the app bundle, playback and both themes. Review the outstanding checks in TEST_RESULTS.md. Once Phase 1 is authorized, implement the source presentation-timestamp and accurate seek contract with CFR and VFR fixtures. Do not restart the completed Phase 0 implementation.
