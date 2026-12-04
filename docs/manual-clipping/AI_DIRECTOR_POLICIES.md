# AI Comedy Director Editing, Budget, Repair & Protection Policies

All editing limits are enforced **deterministically in application code** (`manual_ai_director/compiler.py` & `policies.py`), independent of LLM compliance.

## Per-Intensity Budget Limits (`DIRECTOR_BUDGET_BY_INTENSITY`)

| Constraint | Subtle | Balanced (Default) | Energetic |
| --- | ---: | ---: | ---: |
| Visual effects / minute | 4 | 10 | 16 |
| Overlays / minute | 1 | 3 | 6 |
| SFX / minute | 3 | 8 | 12 |
| Max concurrent visual FX | 1 | 2 | 3 |
| Max concurrent SFX | 1 | 2 | 2 |
| Min same-effect spacing | 3000 ms | 1800 ms | 1200 ms |
| Max consecutive zooms | 1 | 2 | 3 |
| Max continuous shake duration | 700 ms | 1200 ms | 1800 ms |
| Max SFX gain | -6.0 dB | -2.0 dB | 0.0 dB |
| Max zoom scale | 1.25× | 1.50× | 1.80× |

These are upper caps, **never minimum quotas**. Valid `no_edits` plans with zero effects succeed cleanly.

## Flash & Motion Safety

- Consecutive `flash` events must be separated by at least **600 ms** (`min_flash_spacing_ms`).
- Enabling `reduced_flash` caps all flash opacity at `<= 0.30`.
- Continuous `screen_shake` is capped by intensity (`700 / 1200 / 1800 ms`).

## Locked & Manual Event Protection

- Any event with `locked=True` or `origin != "ai"` is **never overwritten or deleted** during full or partial regeneration.
- When locked/manual events already occupy slots in the intensity budget, new AI events are trimmed first rather than touching user-authored edits.
- Candidate AI plans remain isolated in `project.director_state.candidate_plan` until explicitly approved via `approve_candidate_plan()` (or `auto_apply=True` when the user unchecks Review before rendering).

## Repair & Token Budget Defaults (`DirectorBudgetConfig`)

- `max_input_tokens = 6000`, `max_output_tokens = 2000`, `max_requests = 4`, `max_asset_candidates = 12`, `max_sampled_frames = 9` (up to 3/candidate), `max_repair_attempts = 1`.
- Deterministic repairs (logged in `repairs_applied`): clamping intensity caps, resetting unapproved off-center focal anchors in text-only mode to `(0.5, 0.5)`, trimming clip-end overhang when `>= min_duration_ms`, and deduplicating overlapping equivalent events. Unknown effects, unknown assets, fake evidence, URLs, paths, and executable strings are strictly rejected.
