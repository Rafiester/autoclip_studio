# Transition Engine & Composition Timeline (`manual_editing_plan.py` & `manual_ffmpeg_compiler.py`)

Phase 3 replaces the Phase 1/2 hard-cut-only combined timeline with a general overlapping composition builder while preserving exact hard-cut lossless performance whenever transitions are disabled.

## Supported Transitions (`TRANSITION_REGISTRY` — 7 transitions)

| ID | Display Name | FFmpeg `xfade` | Default / Bounds (ms) | Audio Behavior | Lossless Compatible |
| --- | --- | --- | --- | --- | --- |
| `hard_cut` | Hard Cut | *(concat)* | 0 / [0, 0] | Hard cut | Yes |
| `crossfade` | Crossfade | `fade` | 300 / [100, 2000] | `acrossfade` (triangular) | No |
| `fade_black` | Fade Through Black | `fadeblack` | 400 / [150, 2000] | `acrossfade` (triangular) | No |
| `fade_white` | Flash Transition | `fadewhite` | 250 / [100, 800] | `acrossfade` (flash-sensitive) | No |
| `slide_left` | Slide Left | `slideleft` | 300 / [150, 1200] | `acrossfade` (triangular) | No |
| `slide_right` | Slide Right | `slideright` | 300 / [150, 1200] | `acrossfade` (triangular) | No |
| `zoom_in` | Zoom Transition | `zoomin` | 300 / [150, 1000] | `acrossfade` (triangular) | No |

## Boundary Identification & Composition Math

- Each per-boundary transition is keyed by stable `(from_clip_id, to_clip_id)` adjacency (`TransitionEvent`) rather than fragile numeric indices.
- `apply_transition_to_all=True` applies `default_transition` and `default_transition_ms` uniformly to every adjacent pair; `apply_transition_to_all=False` uses explicit per-boundary overrides and falls back to the default for unconfigured boundaries.
- **Frame quantization**: `quantize_ms_to_fps(ms, composition_fps)` aligns every overlap duration to exact composition frame multiples so FFmpeg `xfade` offsets never drift by partial frames.
- **Cumulative overlap math**:
  - For clips $0 \dots N-1$ with durations $d_i$ and boundary overlaps $o_k$ (between clip $k$ and $k+1$):
  - $\text{comp\_start}_i = \sum_{j < i} d_j - \sum_{k < i} o_k$, $\text{comp\_end}_i = \text{comp\_start}_i + d_i$.
  - Total duration $= \sum d_i - \sum o_k$.
  - Example (verified in `test_critical_three_clip_transitions_and_subtitle_sync` at 24 fps): Clip A (5000 ms) + Crossfade 500 ms + Clip B (6000 ms) + Crossfade 250 ms + Clip C (4000 ms) = **14,250 ms**.

## Safety Checks & Reordering Behavior

- **Short clip protection**: Validator rejects any boundary where `effective_duration_ms >= left.duration_ms` or `>= right.duration_ms` (`transition_exceeds_clip`).
- **3-way overlap prevention**: For any middle clip with both incoming and outgoing overlapping transitions, validator rejects `incoming_overlap_ms + outgoing_overlap_ms >= clip.duration_ms` (`three_way_transition_overlap`).
- **Clip reordering**: Clip-local visual effects, overlays, and SFX remain attached to their `clip_id`. Stale `(from_clip_id, to_clip_id)` boundaries that are no longer adjacent emit a `stale_transition_boundary` warning and are cleaned up on structural edit via `prune_stale_plan_events()`.

## Subtitle Synchronization Across Transitions

- `build_composition_timeline(project)` passes exact quantized `transition_overlaps_ms` into Phase 2's `map_events_to_composition(..., transition_overlaps_ms=...)`.
- **Zero Whisper re-runs**: Changing transition type, transition duration, or clip order remaps every subtitle and word timestamp purely mathematically in milliseconds.
- **Post-transition burn-in**: When combined export uses overlapping transitions, per-clip pre-subtitle segments are rendered first, chained through `xfade` + `acrossfade`, and **composition-remapped ASS subtitles are burned afterward** so captions never smear or cross-dissolve during transitions. Individual clip exports keep clip-local timing and unshifted sidecars.
