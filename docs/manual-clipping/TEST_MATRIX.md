# Test matrix

| Coverage | Scenario | Evidence |
| --- | --- | --- |
| Baseline | Native source startup, existing Project source modes, media render, repository suite | TEST_RESULTS.md |
| Range state | Invalid and zero-length ranges, duration, stable ID, rename, boundary update, output reorder, clear, undo/redo, source reset | tests/test_manual_clipping.py |
| Settings | Defaults, Gaming Comedy, Custom, uniform crossfade overlap, unknown boundary configurations, individual export | tests/test_manual_clipping.py |
| Project integration | Exactly two Project tabs, default AI, Link/Local state, SRT input, clip count, repeated switches, retained Manual ranges, setup and back | tests/test_manual_clipping.py and tests/test_project_workspace.py |
| Native UI | Dark and light, wide and narrow, 125% display scaling, controls, active indicators, focus, available actions | screenshots and TEST_RESULTS.md |
| Media and lifecycle | Native import, invalid file, preservation of previous source after failed replacement, portrait and landscape, pause on hide, fullscreen exit, source reuse, shutdown | Native source smoke and TEST_RESULTS.md |
| Regression | Queue, Clips, Settings, provider configuration, dependency manager, settings persistence, existing player, typography and startup | Existing pytest suite and native smoke |
| Cross-platform | Native Apple Silicon playback, fullscreen and UI comparison | Run on an Apple Silicon host |
| Deferred | Real cutting, file persistence, rendered effects, subtitles, AI directing and export | Disabled actions or labeled configuration |
