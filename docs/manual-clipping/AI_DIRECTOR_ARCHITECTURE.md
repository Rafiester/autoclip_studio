# AI Comedy Director Architecture (`autoclip_studio/manual_ai_director/`)

Phase 4 adds a clean, modular, local-first **decision-making layer** on top of the verified Phase 0–3 Manual Clipping engine. The AI provider never renders videos, runs FFmpeg, accesses the filesystem, downloads assets, or executes code.

## Pipeline Data Flow

```text
Selected Clips (Phase 1)
  → Selected-Range Transcripts & Speakers (Phase 2)
  → Context Builder + Lightweight Local Audio Features + Asset Shortlist + Optional Approved Frames (<=480p)
  → Bounded Clip-Boundary Chunking & Local LRU Cache (`manual-director`)
  → Existing AutoClip Studio AIProvider (`providers.py` + `SettingsStore` Keyring)
  → Strict Safe JSON Parser + Stage A Security/Schema/Evidence Validator
  → Editing Plan Compiler + Deterministic Intensity Budgets + Flash Safety + Locked/Manual Protection
  → Authoritative Phase 3 Validator (`validate_editing_plan`, Stage B)
  → Review-First Candidate Plan (Editing Review) OR Explicitly Approved Automatic Mode
  → Existing Phase 3 FFmpeg Renderer (`manual_export.py`) + Queue / Generated Clips
```

## Module Map

| Module | Responsibility |
| --- | --- |
| `manual_ai_director/policies.py` | Prompt/policy/schema versions (`4.0.0`, schema `v1`), `DIRECTOR_MODES`, `DIRECTOR_BUDGET_BY_INTENSITY`, `DirectorBudgetConfig`, `DirectorPermissions`, `DirectorAnalysisState`, `EventExplanation`, serialization, and `export_ai_response_schema()`. |
| `manual_ai_director/context_builder.py` | Selected-range-only context builder (neutral speaker aliases, zero local paths), lightweight FFmpeg 8 kHz mono PCM + NumPy audio features, deterministic keyword/tag asset shortlisting, permission-gated PyAV `<=480p` frame sampling, revision hashes, and pre-run token estimation. |
| `manual_ai_director/prompts.py` | Versioned Indonesian + English gaming comedy system prompt, `<MEDIA_DATA>` untrusted-data isolation, compact schema hint, and bounded 1-attempt repair prompt. |
| `manual_ai_director/provider_adapter.py` | `discover_provider_capabilities()`, `LiveDirectorProvider` reusing `SettingsStore.resolve_provider_config()` + `AIProvider.complete_with_meta()`, and `MockDirectorProvider` for deterministic testing. |
| `manual_ai_director/parser_validator.py` | Strict JSON parser (`<=256 KiB`, depth `<=12`, rejects NaN/Inf/eval) and Stage A validator rejecting URLs, paths, shell/FFmpeg instructions, unknown fields, fake evidence, unregistered assets, and unapproved off-center focal anchors. |
| `manual_ai_director/compiler.py` | Translates validated decisions into Phase 3 events (`origin="ai"`, `locked=False`) + non-destructive Phase 2 `SubtitleEvent` overrides (`original_text` never mutated), enforces per-intensity budgets & flash safety outside the LLM, protects manual/locked events, deduplicates, supports partial regeneration, and runs Stage B `validate_editing_plan()`. |
| `manual_ai_director/cache.py` | Bounded local LRU cache (`CACHE_DIR/manual-director`, max 100 files / 20 MiB, registered in `storage.py`). Stores validated parsed responses only (never API keys or raw image bytes). |
| `manual_ai_director/service.py` | `AIComedyDirectorService`: clip-boundary chunking, token/request caps, bounded repair, stale-snapshot rejection, `approve_candidate_plan()`, and `reject_candidate_plan()`. |
