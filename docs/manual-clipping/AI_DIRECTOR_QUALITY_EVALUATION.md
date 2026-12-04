# AI Director Quality Evaluation

This document distinguishes verified deterministic behavior, mock-provider end-to-end validation, and unverified live-provider semantic evaluation.

## Automated Evaluation Criteria Verified (Deterministic + Mock Provider)

Using synthetic multi-speaker Indonesian/English gaming comedy fixtures (`tests/test_manual_ai_director.py` and `tests/test_manual_ai_director_real_media.py`):

1. **Comedic Restraint & Deterministic Budgets**:
   - Verified `subtle`, `balanced`, and `energetic` caps (`max_effects_per_10s`, `max_overlays_per_10s`, `max_sfx_per_10s`, `max_transitions_per_30s`, `max_concurrent_overlays`, `min_effect_gap_ms`, `min_sfx_gap_ms`, `max_flash_per_30s`) are enforced deterministically outside the LLM.
   - Flooding a plan with 12 simultaneous AI effects, rapid flashes, and stacked overlays compiles strictly down to budget-compliant, flash-safe events with remaining items recorded in `skipped_decisions`.
2. **Indonesian / English Gaming Slang & Audio Cue Alignment**:
   - Verified `extract_clip_audio_features()` extracts real FFmpeg PCM amplitude envelopes (`relative_energy="high"` on loud Clip B punchline `"BELAKANG LU ANJIR!"`, `relative_energy="low"` on quieter Clip C reaction `"YAH MATI DEH GAGAL!"`).
   - Verified `shortlist_assets()` deterministically matches Indonesian/English cues (`anjir`/`kaget` → `gfx_exclamation`, `sfx_impact_hit`; `gagal`/`mati` → `sfx_fail_buzz`, `sfx_sad_tone`).
3. **Visual Quality & Layer Isolation (Visually Inspected Rendered Frames)**:
   - `p4_e2e_clip_b_punchline.png`: Punch-in zoom on Clip B gameplay + bold yellow `!` annotation overlay + crisp cyan glowing Pop-In caption (`"BELAKANG LU ANJIR!"`).
   - `p4_e2e_transition_bc.png`: Clean dark `fade_black` dip between Clip B and Clip C.
   - `p4_e2e_clip_c_grayscale_sub.png`: Completely desaturated grayscale Clip C footage with vibrant glowing yellow caption (`"YAH MATI DEH GAGAL!"`) rendered cleanly on top (layer 6 post-effect isolation).
4. **Refusal / Clean-Cut Preservation (`no_edits`)**:
   - Verified that when an AI provider returns zero moments / zero decisions for calm footage, `status == "no_edits"`, zero events are injected, and `LOSSLESS` stream copy (`"Stream copy"`) is preserved untouched.
5. **User Override Protection & Partial Regeneration**:
   - Locked (`locked=True`) and manual (`origin="manual"`) events are never modified or deleted during full or single-clip regeneration.
   - Regenerating Clip 2 updates only unlocked AI events on Clip 2 while keeping Clip 1 events untouched.
6. **Non-Destructive Subtitle Emphasis**:
   - Verified `apply_subtitle_overrides_non_destructively()` applies emphasis spans/animation/lane overrides without ever changing spoken `SubtitleEvent.text` or `SubtitleEvent.original_text`.

## Live External Provider Semantic Evaluation — NOT RUN

- **Status:** `NOT RUN` (awaiting explicit user authorization before spending external API credits).
- Although the developer host has a configured Gemini credential in Windows Credential Manager, automated tests intentionally did **not** invoke paid live API endpoints without explicit user approval.
- To run a live semantic evaluation manually in the desktop UI:
  1. Open **Project → Manual Clipping**, import a real Indonesian/English gaming clip, select 2–3 comedic ranges, and run selected-range transcription.
  2. In **Editing Setup**, enable **AI Comedy Director**, keep **Review before exporting** enabled, inspect the pre-run **Analysis Summary** (clip count, token estimate, provider/model), and click **Generate AI Editing Plan**.
  3. Inspect the candidate events, AI Rationale + Evidence quotes, and short FFmpeg previews in **Editing Review**, then approve or adjust before exporting.
