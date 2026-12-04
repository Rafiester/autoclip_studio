# Phase 4 implementation — AI Comedy Director, Contextual Automated Editing & Final System Integration

Phase 4 completes the Manual Clipping and Automated Editing workflow by adding a modular, local-first, schema-validated AI Comedy Director that reuses the existing AutoClip Studio AI provider infrastructure, Phase 2 transcription/subtitles, and Phase 3 effects/transitions/assets/renderer.

## Baseline & Prerequisite Audit (Milestone 4.1)

- Verified clean Git baseline at commit `10dcca6` (Phase 3 verified checkpoint).
- Verified existing AI provider infrastructure:
  - `autoclip_studio/config.py` (`SettingsStore.resolve_provider_config`, OS Keyring credential storage via Windows Credential Manager / macOS Keychain, `_strip_secrets` guard).
  - `autoclip_studio/providers.py` (`AIProvider` supporting `gemini`, `openai`, and `custom` OpenAI-compatible endpoints, JSON mode with HTTP 400 fallback, retries with `Retry-After`, URL safety validation, `cancel_event`, and API key redaction).
- Verified Phase 0–3 contracts:
  - `manual_project.py` (ms selection ranges, `DirectorSettings`, `ManualEditingPlan`).
  - `manual_subtitles.py` (3-domain timestamps, `SubtitleEvent`, `EmphasisSpan`, `local_overrides`, `map_events_to_composition`).
  - `manual_editing_plan.py` (`EFFECT_REGISTRY` 11 effects, `TRANSITION_REGISTRY` 7 transitions, `validate_editing_plan`, `export_capability_catalog`).
  - `manual_assets.py` (13 bundled CC0-1.0 assets + validated local user imports).
  - `manual_ffmpeg_compiler.py` & `manual_export.py` (6-layer deterministic render, smart lossless/audio-only/precise modes, short cached previews).

## Milestones

| Milestone | Status | Summary |
| --- | --- | --- |
| 4.1 Prerequisite audit | Done | Audited Phase 0–3 contracts, `providers.py`, `config.py`, `worker.py`, `storage.py`, and `editing.py`. |
| 4.2–4.4 Director core, context, audio/visual & provider | Done | Created modular `autoclip_studio/manual_ai_director/` package (`policies`, `prompts`, `context_builder`, `provider_adapter`, `parser_validator`, `compiler`, `cache`, `service`) + non-breaking `AIProvider.complete_with_meta()` vision/usage support. |
| 4.5–4.6 Parser, validator, compiler, budgets & repair | Done | Safe JSON parser (`<=256 KiB`, depth `<=12`), two-stage validation (Stage A response + Stage B Phase 3 `validate_editing_plan`), deterministic intensity budgets & flash safety outside LLM, locked/manual protection, deduplication, partial regeneration, bounded repair. |
| 4.7–4.9 Visual context, UI, cache & schema v4 persistence | Done | Explicitly approved `<=480p` PyAV frame sampling, connected Editing Setup AI card + Editing Review candidate banner & rationale inspector, bounded LRU cache (`manual-director`, 100 files / 20 MiB), schema v4 with v1–v3 backward compatibility and offline reopen. |
| 4.10–4.12 Rendering, tests, quality eval, docs & handover | Done | Queue/export `auto_apply` integration, `settb=AVTB` FFmpeg mixed-transition fix, unit/mock/security/privacy/real-media/UI tests, benchmarks, Phase 0–4 regression verification, README, and `FINAL_ACCEPTANCE_REPORT.md`. |
