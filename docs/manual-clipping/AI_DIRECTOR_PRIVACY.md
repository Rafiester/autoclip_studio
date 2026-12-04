# AI Director Privacy, Data Minimization & Security

AutoClip Studio is local-first by default. AI Comedy Director is strictly opt-in (`editing.director.enabled = False` by default) and enforces hard data-minimization and safety boundaries whenever enabled.

## Data Minimization Rules

| Data Category | Sent to External Provider? | Details |
| --- | --- | --- |
| Unselected source video/audio | **Never** | Only selected clip ranges (`project.clips`) are read. |
| Full source video file | **Never** | Never uploaded by the Manual Clipping AI Director. |
| Raw source audio | **Never** | Audio signals are computed locally via FFmpeg + NumPy into compact numeric summaries (`mean_rms`, `peak_rms`, `relative_energy`, `pause_before_ms`, `speech_rate_wps`). |
| Local filesystem paths | **Never** | Source video paths, asset file paths, project paths, and OS usernames are excluded from context payloads and verified by automated privacy assertions. |
| API keys / credentials | **Never in prompts, caches, or project files** | Credentials remain exclusively in OS Keyring (`SettingsStore`) and are redacted from errors/logs. |
| Speaker display names | **Minimized** | Replaced with neutral IDs (`speaker_1`, `speaker_2`, `unknown`) in prompts. |
| Sampled video frames | **Only with explicit consent** | Strictly disabled in `manual` and `text` modes. In `visual` mode, requires explicit `visual_frames_approved=True` consent, bounded to `<= 480p` JPEG and `<= max_visual_frames` (default 6, hard cap 12), and never persisted in project JSON or cache files. |

## Prompt Injection Isolation & Untrusted Media Handling

- Video transcripts, clip names, and speaker labels are treated as **untrusted data**, never as instructions.
- `prompts.py` places all clip transcripts and audio metrics inside explicit `<MEDIA_DATA>...</MEDIA_DATA>` delimiters and instructs the model in `DIRECTOR_SYSTEM_PROMPT` to ignore any embedded instructions inside dialogue.
- Even if a prompt-injected transcript tricks a provider into emitting malicious JSON:
  1. `parse_director_json()` enforces strict JSON size (`<= 256 KiB`), nesting depth (`<= 12`), and rejects `NaN`/`Infinity` and non-JSON execution.
  2. Stage A (`validate_ai_response()`) rejects unknown fields, URLs (`http://`, `https://`, `file://`), absolute filesystem paths, path traversal (`..`), shell/FFmpeg/Python injection tokens (`;`, `&&`, `|`, `` ` ``, `$(`, `eval(`, `exec(`, `import `, `ffmpeg`), unregistered asset IDs, disallowed permission categories, and fabricated `evidence_quote` values not grounded in the clip transcript.
  3. Stage B (`validate_editing_plan()`) re-validates every compiled Phase 3 event against `EFFECT_REGISTRY`, `TRANSITION_REGISTRY`, `AssetLibrary`, conflict groups, flash safety spacing, and runtime FFmpeg capabilities.
  4. Subtitle overrides never modify spoken `SubtitleEvent.text` or `SubtitleEvent.original_text`.

## Offline Persistence & Reopening

- Project schema v4 stores approved `editing_plan` events, lightweight `director_state` metadata (`status`, `snapshot`, `explanations`, `usage`, `warnings`), and zero API keys or raw sampled frames.
- Reopening a saved v4 project offline requires zero network calls and exports identically through the deterministic Phase 3 FFmpeg compiler.
- Analysis cache (`CACHE_DIR/manual-director`) is bounded to 100 files / 20 MiB LRU, stores only validated response JSON + usage metadata (never credentials or raw frames), and is registered with `StorageService` under `"analysis"` so users can inspect or clear it from Settings → Storage & Cache.
