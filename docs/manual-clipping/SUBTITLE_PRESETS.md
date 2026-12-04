# Subtitle Presets, Typography & Animations (Phase 2)

All gaming subtitle presets and fonts are strictly scoped to the Manual Clipping workflow (`manual_subtitle_renderer.py`). Global application UI typography (`Poppins` via `theme.py` / `vector_text.py`) and AI Auto Clipping podcast presets (`captions.py`) are unchanged.

## Presets (`PRESET_SPECS`)

| Preset | Stable ID | Primary Look | Default Animation | Default Density | Speaker Outlines |
| --- | --- | --- | --- | --- | --- |
| `Clean` | `clean_v1` | Poppins Bold, `#F8FAFC` text, thin `#111827` outline (3.0 px @ 1080p), subtle shadow, no glow | `Fade` | `Standard Phrase` | Off (opt-in) |
| `Gaming Comedy` | `gaming_comedy_v1` | Heavy display (`Arial Black` → `Impact` → `Segoe UI Black` → `Poppins`), `#FFFFFF` text, thick speaker-colored outline (6.5 px @ 1080p), matching soft outer glow (65%), drop shadow, uppercase | `Pop-In` | `Short Phrase` | On |
| `Gaming Minimal` | `gaming_minimal_v1` | Compact Poppins Bold (52 px @ 1080p), `#F8FAFC` text, restrained speaker outline (3.2 px), low glow (15%) | `Fade` | `Standard Phrase` | On |
| `Custom` | `custom_v1` | User-configured font, size, colors, outline, glow, shadow, alignment, position, max width, uppercase, animation | User-defined | User-defined | Configurable |

## Video subtitle font assets & licensing

- **Bundled font reused**: `autoclip_studio/assets/fonts/poppins/` (`Poppins-Regular.ttf`, `Poppins-Medium.ttf`, `Poppins-SemiBold.ttf`, `Poppins-Bold.ttf`), licensed under **SIL Open Font License 1.1** (`OFL.txt` bundled in repository and PyInstaller spec). Passed to FFmpeg/libass via `fontsdir` only when rendering video subtitles; never alters global Qt UI font settings.
- **System display fonts**: `Arial Black`, `Impact`, `Segoe UI Black`, `Trebuchet MS`, `Segoe UI`, `Helvetica Neue`, `Arial`, `Verdana`, `Georgia`, `Comic Sans MS` — discovered read-only via `_installed_fonts()`.
- **No external untrusted font downloads**.
- **Explicit fallback disclosure**: `resolve_subtitle_font()` reports `fallback_used` and `fallback_reason` in validation warnings whenever a requested font is unavailable on the host.

## Multi-speaker dynamic layout & safe margins

- Resolution-independent normalized coordinates for 8 safe lanes: `lower_center`, `upper_center`, `lower_left`, `lower_right`, `upper_left`, `upper_right`, `middle_left`, `middle_right` (separate safe anchor sets for landscape/square vs portrait).
- Active overlapping captions are automatically assigned non-colliding lanes based on estimated normalized bounding boxes; if >2 captions overlap simultaneously, text scale is bounded between `0.78×` and `1.0×` so captions remain readable.
- Supports per-caption `SubtitlePositionOverride` (named lane or normalized `(x_norm, y_norm)`).

## Supported animations & fallbacks (verified in bundled FFmpeg/libass)

- `None` (Static): crisp appear/disappear.
- `Fade`: `\fad(in_ms, out_ms)` clamped to caption duration.
- `Pop-In`: `\fscx78\fscy78\t(0,t1,\fscx112\fscy112)\t(t1,t2,\fscx100\fscy100)`.
- `Bounce`: restrained overshoot settle (`72% → 116% → 95% → 100%`).
- `Progressive Reveal`: word-by-word progressive reveal using verified `WordTiming`; falls back cleanly to `Pop-In` when `has_word_timing=False`.
- `Word Highlight`: highlights active spoken word using verified `WordTiming` (`\1c`, `\fscy114`, `\b1`); falls back to `Fade` when `has_word_timing=False`.
- `Emphasis Punch`: emphasizes `EmphasisSpan` words or active word; falls back to `Pop-In`.
- `Text Shake`: bounded local caption micro-shake via short `\pos(x+dx, y+dy)` steps over the first ~240 ms (caption text ONLY; gameplay video is untouched).

## Rendering & preview limitations

- Glow is rendered via a synchronized ASS Layer 0 (`\bord`, `\blur`, `\3c`, `\1a&HFF&`, `\3a`) beneath Layer 1 main text + colored outline + shadow.
- All user and ASR text passes through `escape_ass_text()` (`\`, `{`, `}`, `\r\n`, `\n`) to prevent ASS tag injection.
- `Interactive Approximation` in `SubtitlePreviewCanvas` uses Qt `QPainter` with shared layout coordinates and resolved font for instant feedback, while `Exact FFmpeg/libass Render` renders the exact frame through libass on demand (or debounced 400 ms). SRT export preserves text and timing only (not expressive colors, glow, lanes, or animations).
