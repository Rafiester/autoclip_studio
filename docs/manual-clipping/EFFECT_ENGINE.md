# Visual Effects Engine (`manual_editing_plan.py` & `manual_ffmpeg_compiler.py`)

Phase 3 implements a deterministic, schema-validated visual effects engine for Manual Clipping built directly on bundled FFmpeg filters (verified on FFmpeg 9.1 on Windows).

## Design Principles

- **Structured, declarative events only**: No raw FFmpeg filter strings, shell commands, or arbitrary expressions are accepted in editing plans. All filter expressions are generated from validated numeric parameters (`ParameterSpec`).
- **Deterministic compositing order**:
  1. Selected source range (`scale` + `pad` + `setsar=1`, optional CFR normalization)
  2. Duration-preserving `freeze_frame` (split → clone hold → concat with `setsar=1`)
  3. Gameplay camera transforms & distortion (`punch_zoom`, `spotlight_zoom`, `screen_shake`, `comedic_warp`, `zoom_blur`)
  4. Color & lighting (`grayscale`, `sepia`, `red_rage`, `flash`)
  5. Graphic, image, reaction, video PiP, full-frame, and `speed_lines` overlays
  6. Phase 2 ASS subtitles (strictly **after** gameplay transforms and color effects so zoom, shake, and grayscale never distort or desaturate colorful gaming captions)
  7. Final `setsar=1` normalization so mixed-effect clips remain stream-copy-concat compatible
- **Zero drift**: Every effect returns cleanly to normal framing, aspect ratio, color, and duration at `start_ms + duration_ms`.

## Supported Visual Effects (`EFFECT_REGISTRY` — 11 effects)

| ID | Category | Conflict Group | Required Filters | Key Parameters & Bounds |
| --- | --- | --- | --- | --- |
| `punch_zoom` | Camera & Motion | `camera_transform` | `scale`, `crop` | `scale` [1.05, 1.80], `anchor_x/y` [0, 1], `entry_ms`, `exit_ms`, `easing` |
| `screen_shake` | Camera & Motion | `camera_shake` | `scale`, `crop` | `intensity_x/y` [0.004, 0.06], `frequency` [4, 35] Hz, `damping` [0, 1] (overscan-compensated, zero black borders) |
| `spotlight_zoom` | Focus & Emphasis | `camera_transform` | `scale`, `crop`, `vignette` | `scale` [1.05, 1.80], `anchor_x/y`, `dim_strength` [0, 0.90], `highlight_ring` (bool), `entry_ms`, `exit_ms` |
| `freeze_frame` | Frame Manipulation | `freeze_frame` | `trim`, `tpad`, `setpts` | `audio_policy` (`continue` \| `mute` \| `fade`), `zoom_scale` [1.0, 1.5] (duration-preserving) |
| `grayscale` | Color & Lighting | `color_grade` | `hue` | `strength` [0.1, 1.0], `fade_in_ms`, `fade_out_ms` |
| `sepia` | Color & Lighting | `color_grade` | `colorchannelmixer` | `strength` [0.1, 1.0], `warmth` [0, 1], `fade_in_ms`, `fade_out_ms` |
| `red_rage` | Reaction Effects | `color_grade` | `colorchannelmixer`, `eq`, `vignette` | `tint` [0.1, 1.0], `contrast` [1.0, 1.5], `vignette` [0, 1], `blur` [0, 4.0], `entry_ms`, `exit_ms` |
| `flash` | Color & Lighting | `flash` | `drawbox` | `variant` (`white` \| `red` \| `dark`), `opacity` [0.1, 0.85] (capped at `<= 0.30` when `reduced_flash=True`) |
| `zoom_blur` | Distortion | `blur` | `scale`, `crop`, `overlay`, `gblur` | `strength` [0.1, 1.0], `zoom` [1.02, 1.35], `anchor_x/y` (honest multi-tap concentric approximation) |
| `comedic_warp` | Distortion | `camera_transform` | `scale`, `crop` | `axis` (`horizontal` \| `vertical` \| `pulse`), `amount` [1.05, 1.40] |
| `speed_lines` | Graphic Overlays | *(stackable)* | `overlay`, `scale` | `variant` (`dark` \| `white`), `opacity` [0.15, 1.0], `scale` [0.85, 1.35], `rotation_deg` [-180, 180] |

## Safety, Budgets & Conflict Rules (`EFFECT_BUDGET`)

- Maximum **4** simultaneous visual effects, **3** simultaneous overlays, and **4** simultaneous audio events per scope (project cap: **200** events).
- Exclusive conflict groups prevent overlapping incompatible transforms (e.g., `punch_zoom` + `spotlight_zoom`, `grayscale` + `sepia`, overlapping `freeze_frame`, competing `full_frame` overlays).
- **Flash safety**: Consecutive `flash` events must be separated by at least **600 ms** (`min_flash_spacing_ms`), preventing rapid strobe patterns. Enabling `reduced_flash` caps flash opacity at **30%**.
- **Runtime capability check**: `discover_ffmpeg_capabilities()` probes available filters once per FFmpeg binary and `validate_editing_plan()` rejects any event requiring an unavailable filter before rendering begins.

## Intensity Presets (`INTENSITY_PRESETS`)

- **Subtle**: `zoom_scale=1.12`, `shake_intensity=0.012`, `color_strength=0.65`, `flash_opacity=0.30`, `sfx_gain_db=-10.0`.
- **Balanced**: `zoom_scale=1.25`, `shake_intensity=0.024`, `color_strength=0.85`, `flash_opacity=0.55`, `sfx_gain_db=-6.0`.
- **Energetic**: `zoom_scale=1.38`, `shake_intensity=0.040`, `color_strength=1.0`, `flash_opacity=0.72`, `sfx_gain_db=-3.0`.
