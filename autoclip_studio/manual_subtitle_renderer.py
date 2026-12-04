"""Manual Clipping Phase 2 gaming subtitle presets, font resolver, layout, animations, and ASS/preview renderer.

Strictly scoped to Manual Clipping:
  - Leaves existing AI Auto Clipping / podcast `captions.py` untouched.
  - Never modifies global Qt application typography or system font settings.
  - Translates structured `SubtitleEvent` objects into verified libass `.ass`
    markup and provides both shared layout math for instant preview and
    pixel-exact single-frame FFmpeg/libass preview rendering.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any, Sequence

from .captions import _installed_fonts
from .manual_project import ManualProject, MediaSource, SubtitleSettings
from .manual_subtitles import (
    CAPTION_LANES,
    ComposedSubtitleEvent,
    EmphasisSpan,
    SpeakerProfile,
    SubtitleEvent,
    UNKNOWN_SPEAKER_ID,
    WordTiming,
    is_valid_hex_color,
    map_events_to_composition,
    normalize_hex_color,
)
from .paths import ASSETS_DIR
from .process import ProcessManager, find_media_tool

BUNDLED_SUBTITLE_FONTS_DIR = ASSETS_DIR / "fonts" / "poppins"

# Normalized (x_norm, y_norm, ass_alignment) anchors for 8 safe multi-speaker lanes.
_LANE_ANCHORS_LANDSCAPE: dict[str, tuple[float, float, int]] = {
    "lower_center": (0.50, 0.86, 2),
    "upper_center": (0.50, 0.12, 8),
    "lower_left": (0.14, 0.86, 1),
    "lower_right": (0.86, 0.86, 3),
    "upper_left": (0.14, 0.12, 7),
    "upper_right": (0.86, 0.12, 9),
    "middle_left": (0.12, 0.50, 4),
    "middle_right": (0.88, 0.50, 6),
}

_LANE_ANCHORS_PORTRAIT: dict[str, tuple[float, float, int]] = {
    "lower_center": (0.50, 0.80, 2),
    "upper_center": (0.50, 0.16, 8),
    "lower_left": (0.12, 0.80, 1),
    "lower_right": (0.88, 0.80, 3),
    "upper_left": (0.12, 0.16, 7),
    "upper_right": (0.88, 0.16, 9),
    "middle_left": (0.10, 0.48, 4),
    "middle_right": (0.90, 0.48, 6),
}

_LANE_PRIORITY: tuple[str, ...] = (
    "lower_center",
    "upper_center",
    "lower_left",
    "lower_right",
    "upper_left",
    "upper_right",
    "middle_left",
    "middle_right",
)


@dataclass(frozen=True)
class SubtitlePresetSpec:
    id: str
    name: str
    description: str
    font_candidates: tuple[str, ...]
    font_size_1080: int
    bold: bool
    text_color: str
    outline_color: str
    outline_width_1080: float
    glow_intensity: float  # 0.0 .. 1.0
    shadow_opacity: float  # 0.0 .. 1.0
    shadow_offset_1080: float
    uppercase: bool
    default_animation: str
    default_density: str
    use_speaker_outline: bool
    default_alignment: str = "center"
    default_vertical: str = "lower"
    default_horizontal: str = "center"
    max_width_pct: int = 84


PRESET_SPECS: dict[str, SubtitlePresetSpec] = {
    "Clean": SubtitlePresetSpec(
        id="clean_v1",
        name="Clean",
        description="Readable typography, neutral text, standard outline, minimal animation.",
        font_candidates=("Poppins", "Segoe UI", "Helvetica Neue", "Arial"),
        font_size_1080=58,
        bold=True,
        text_color="#F8FAFC",
        outline_color="#111827",
        outline_width_1080=3.0,
        glow_intensity=0.0,
        shadow_opacity=0.45,
        shadow_offset_1080=1.5,
        uppercase=False,
        default_animation="Fade",
        default_density="Standard Phrase",
        use_speaker_outline=False,
        max_width_pct=84,
    ),
    "Gaming Comedy": SubtitlePresetSpec(
        id="gaming_comedy_v1",
        name="Gaming Comedy",
        description="Heavy display typography, speaker-colored thick outlines, soft glow, pop-in phrases, multi-speaker lanes.",
        font_candidates=("Arial Black", "Impact", "Segoe UI Black", "Poppins"),
        font_size_1080=74,
        bold=True,
        text_color="#FFFFFF",
        outline_color="#00E5FF",
        outline_width_1080=6.5,
        glow_intensity=0.65,
        shadow_opacity=0.55,
        shadow_offset_1080=2.5,
        uppercase=True,
        default_animation="Pop-In",
        default_density="Short Phrase",
        use_speaker_outline=True,
        max_width_pct=78,
    ),
    "Gaming Minimal": SubtitlePresetSpec(
        id="gaming_minimal_v1",
        name="Gaming Minimal",
        description="Compact captions with restrained speaker color accents that prioritize gameplay visibility.",
        font_candidates=("Poppins", "Trebuchet MS", "Helvetica Neue", "Arial"),
        font_size_1080=52,
        bold=True,
        text_color="#F8FAFC",
        outline_color="#00E5FF",
        outline_width_1080=3.2,
        glow_intensity=0.15,
        shadow_opacity=0.40,
        shadow_offset_1080=1.5,
        uppercase=False,
        default_animation="Fade",
        default_density="Standard Phrase",
        use_speaker_outline=True,
        max_width_pct=80,
    ),
    "Custom": SubtitlePresetSpec(
        id="custom_v1",
        name="Custom",
        description="User-configured subtitle appearance, animation, and positioning.",
        font_candidates=("Arial Black", "Poppins", "Segoe UI", "Helvetica Neue", "Arial"),
        font_size_1080=68,
        bold=True,
        text_color="#FFFFFF",
        outline_color="#00E5FF",
        outline_width_1080=5.0,
        glow_intensity=0.45,
        shadow_opacity=0.50,
        shadow_offset_1080=2.0,
        uppercase=False,
        default_animation="Pop-In",
        default_density="Standard Phrase",
        use_speaker_outline=True,
        max_width_pct=82,
    ),
}


@dataclass(frozen=True)
class ResolvedFont:
    requested: str
    resolved: str
    fallback_used: bool
    fallback_reason: str
    fonts_dir: Path | None


@dataclass(frozen=True)
class ResolvedSubtitleStyle:
    preset_name: str
    font: ResolvedFont
    font_size_1080: int
    bold: bool
    text_color: str
    outline_color: str
    glow_color: str
    outline_width_1080: float
    glow_intensity: float
    shadow_opacity: float
    shadow_offset_1080: float
    uppercase: bool
    animation: str
    alignment: str
    vertical_position: str
    horizontal_position: str
    max_width_pct: int
    speaker_colors: bool
    dynamic_position: bool
    word_emphasis: bool


@dataclass(frozen=True)
class PlacedCaption:
    event_id: str
    start_ms: int
    end_ms: int
    text: str
    display_text: str
    wrapped_lines: tuple[str, ...]
    speaker_id: str
    speaker_name: str
    lane: str
    x_px: int
    y_px: int
    x_norm: float
    y_norm: float
    alignment: int
    scale_factor: float
    font_px: int
    text_color: str
    outline_color: str
    glow_color: str
    outline_px: float
    glow_intensity: float
    shadow_opacity: float
    shadow_px: float
    animation: str
    animation_fallback: str
    words: tuple[WordTiming, ...]
    has_word_timing: bool
    emphasis: tuple[EmphasisSpan, ...]
    bbox_norm: tuple[float, float, float, float]


# ---------------------------------------------------------------------------
# Font discovery & resolution (scoped strictly to video subtitles)
# ---------------------------------------------------------------------------

def available_subtitle_fonts() -> tuple[str, ...]:
    """Return available video subtitle font families (bundled + curated OS display/sans fonts)."""
    installed = _installed_fonts()
    bundled_present = BUNDLED_SUBTITLE_FONTS_DIR.is_dir() and any(BUNDLED_SUBTITLE_FONTS_DIR.glob("*.ttf"))
    candidates = [
        "Arial Black",
        "Impact",
        "Segoe UI Black",
        "Poppins",
        "Arial Rounded MT Bold",
        "Trebuchet MS",
        "Segoe UI",
        "Helvetica Neue",
        "Arial",
        "Verdana",
        "Georgia",
        "Comic Sans MS",
    ]
    found: list[str] = []
    for name in candidates:
        if name == "Poppins" and bundled_present:
            found.append(name)
        elif name.casefold() in installed:
            found.append(name)
    if not found:
        found.append("Poppins" if bundled_present else ("Helvetica Neue" if os.name != "nt" else "Arial"))
    return tuple(dict.fromkeys(found))


def resolve_subtitle_font(
    requested: str,
    fallback_chain: Sequence[str] = ("Poppins", "Arial", "Helvetica Neue"),
) -> ResolvedFont:
    """Resolve a subtitle font reliably and disclose any fallback explicitly."""
    installed = _installed_fonts()
    bundled_dir = BUNDLED_SUBTITLE_FONTS_DIR if BUNDLED_SUBTITLE_FONTS_DIR.is_dir() else None
    bundled_ok = bool(bundled_dir and any(bundled_dir.glob("*.ttf")))

    def _is_available(family: str) -> bool:
        if not family.strip():
            return False
        if family.casefold() == "poppins" and bundled_ok:
            return True
        return family.casefold() in installed

    clean_req = (requested or "").strip()
    if clean_req and _is_available(clean_req):
        return ResolvedFont(
            requested=clean_req,
            resolved=clean_req,
            fallback_used=False,
            fallback_reason="",
            fonts_dir=bundled_dir if clean_req.casefold() == "poppins" else None,
        )

    for candidate in fallback_chain:
        if _is_available(candidate):
            reason = (
                f"Requested subtitle font '{clean_req}' is unavailable; using '{candidate}' fallback."
                if clean_req else ""
            )
            return ResolvedFont(
                requested=clean_req or candidate,
                resolved=candidate,
                fallback_used=bool(clean_req),
                fallback_reason=reason,
                fonts_dir=bundled_dir if candidate.casefold() == "poppins" else None,
            )

    last_resort = "Poppins" if bundled_ok else ("Helvetica Neue" if os.name != "nt" else "Arial")
    reason = f"Requested subtitle font '{clean_req}' is unavailable; falling back to '{last_resort}'."
    return ResolvedFont(
        requested=clean_req or last_resort,
        resolved=last_resort,
        fallback_used=bool(clean_req and clean_req.casefold() != last_resort.casefold()),
        fallback_reason=reason if clean_req else "",
        fonts_dir=bundled_dir if last_resort == "Poppins" else None,
    )


def resolve_subtitle_style(
    settings: SubtitleSettings,
    *,
    preset_override: str = "",
) -> ResolvedSubtitleStyle:
    """Resolve effective style properties by merging preset defaults with validated overrides."""
    preset_name = preset_override or settings.style
    spec = PRESET_SPECS.get(preset_name, PRESET_SPECS["Clean"])

    req_font = settings.font_family.strip()
    font = resolve_subtitle_font(req_font, spec.font_candidates) if req_font else resolve_subtitle_font(
        spec.font_candidates[0], spec.font_candidates[1:] + ("Poppins", "Arial"),
    )

    font_size = max(24, min(140, int(settings.font_size))) if settings.font_size > 0 else spec.font_size_1080
    text_color = normalize_hex_color(settings.text_color, spec.text_color) if settings.text_color else spec.text_color
    outline_color = normalize_hex_color(settings.outline_color, spec.outline_color) if settings.outline_color else spec.outline_color
    outline_w = max(0.0, min(16.0, float(settings.outline_width))) if settings.outline_width >= 0 else spec.outline_width_1080
    glow = max(0.0, min(1.0, float(settings.glow_intensity))) if settings.glow_intensity >= 0 else spec.glow_intensity
    shadow_op = max(0.0, min(1.0, float(settings.shadow_opacity))) if settings.shadow_opacity >= 0 else spec.shadow_opacity
    shadow_off = max(0.0, min(12.0, float(settings.shadow_offset))) if settings.shadow_offset >= 0 else spec.shadow_offset_1080
    uppercase = spec.uppercase if settings.uppercase is None else bool(settings.uppercase)
    animation = settings.animation if settings.animation else spec.default_animation
    alignment = settings.alignment if settings.alignment in {"left", "center", "right"} else spec.default_alignment
    vertical = settings.vertical_position if settings.vertical_position in {"lower", "middle", "upper"} else spec.default_vertical
    horizontal = settings.horizontal_position if settings.horizontal_position in {"left", "center", "right"} else spec.default_horizontal
    max_w_pct = max(40, min(94, int(settings.max_width_pct))) if settings.max_width_pct > 0 else spec.max_width_pct

    return ResolvedSubtitleStyle(
        preset_name=spec.name,
        font=font,
        font_size_1080=font_size,
        bold=spec.bold,
        text_color=text_color,
        outline_color=outline_color,
        glow_color=outline_color,
        outline_width_1080=outline_w,
        glow_intensity=glow,
        shadow_opacity=shadow_op,
        shadow_offset_1080=shadow_off,
        uppercase=uppercase,
        animation=animation,
        alignment=alignment,
        vertical_position=vertical,
        horizontal_position=horizontal,
        max_width_pct=max_w_pct,
        speaker_colors=bool(settings.speaker_colors or spec.use_speaker_outline),
        dynamic_position=bool(settings.dynamic_position),
        word_emphasis=bool(settings.word_emphasis),
    )


# ---------------------------------------------------------------------------
# ASS text escaping, colors, and wrapping
# ---------------------------------------------------------------------------

def escape_ass_text(text: str) -> str:
    """Safely escape user- or ASR-provided text so it cannot inject ASS control tags."""
    return (
        text.replace("\\", "\\\u200b")
        .replace("{", "\\{")
        .replace("}", "\\}")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", r"\N")
    )


def _ass_color(hex_color: str, alpha_hex: str = "") -> str:
    clean = normalize_hex_color(hex_color, "#FFFFFF").lstrip("#")
    return f"&H{alpha_hex}{clean[4:6]}{clean[2:4]}{clean[0:2]}&"


def _opacity_to_ass_alpha(opacity: float) -> str:
    clamped = max(0.0, min(1.0, float(opacity)))
    # ASS alpha: 00 = fully opaque, FF = fully transparent
    alpha_byte = round((1.0 - clamped) * 255)
    return f"{alpha_byte:02X}"


def _ass_time(ms: int) -> str:
    cs = round(max(0, int(ms)) / 10)
    minutes, hundredths = divmod(cs, 6000)
    hours, minutes = divmod(minutes, 60)
    whole, frac = divmod(hundredths, 100)
    return f"{hours}:{minutes:02d}:{whole:02d}.{frac:02d}"


def _font_advance_factor(font_name: str) -> float:
    low = font_name.casefold()
    if "impact" in low:
        return 0.50
    if "black" in low:
        return 0.64
    if "poppins" in low:
        return 0.58
    return 0.56


def _wrap_text(text: str, font_px: int, font_name: str, max_width_px: float) -> tuple[str, ...]:
    char_w = max(4.0, font_px * _font_advance_factor(font_name))
    lines: list[str] = []
    for raw_line in (text or " ").splitlines():
        cur = ""
        for token in raw_line.split():
            candidate = token if not cur else f"{cur} {token}"
            if cur and len(candidate) * char_w > max_width_px:
                lines.append(cur)
                cur = token
            else:
                cur = candidate
        if cur or not lines:
            lines.append(cur)
    return tuple(lines)


def _estimate_bbox_norm(
    lines: Sequence[str],
    font_px: int,
    font_name: str,
    outline_px: float,
    x_norm: float,
    y_norm: float,
    alignment: int,
    width: int,
    height: int,
) -> tuple[float, float, float, float]:
    char_w = font_px * _font_advance_factor(font_name)
    max_line_px = max((len(line) * char_w for line in lines), default=char_w) + outline_px * 2.4
    box_h_px = max(1, len(lines)) * font_px * 1.24 + outline_px * 2.4
    bw = min(0.92, max(0.06, max_line_px / max(1, width)))
    bh = min(0.45, max(0.04, box_h_px / max(1, height)))

    col = (alignment - 1) % 3  # 0=left, 1=center, 2=right
    row = (alignment - 1) // 3  # 0=bottom, 1=middle, 2=top
    if col == 0:
        x0, x1 = x_norm, min(0.97, x_norm + bw)
    elif col == 2:
        x0, x1 = max(0.03, x_norm - bw), x_norm
    else:
        x0, x1 = max(0.03, x_norm - bw / 2), min(0.97, x_norm + bw / 2)

    if row == 0:  # bottom anchored
        y0, y1 = max(0.04, y_norm - bh), y_norm
    elif row == 2:  # top anchored
        y0, y1 = y_norm, min(0.96, y_norm + bh)
    else:  # middle anchored
        y0, y1 = max(0.04, y_norm - bh / 2), min(0.96, y_norm + bh / 2)
    return (x0, y0, x1, y1)


def _rects_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    pad = 0.012
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])


def _default_lane_from_style(style: ResolvedSubtitleStyle) -> str:
    v = style.vertical_position
    h = style.horizontal_position
    if v == "middle":
        return "middle_left" if h == "left" else ("middle_right" if h == "right" else "lower_center")
    candidate = f"{v}_{h}"
    return candidate if candidate in CAPTION_LANES else "lower_center"


# ---------------------------------------------------------------------------
# Multi-speaker dynamic layout & collision avoidance
# ---------------------------------------------------------------------------

def layout_subtitle_events(
    events: Sequence[SubtitleEvent],
    speakers: Sequence[SpeakerProfile],
    settings: SubtitleSettings,
    width: int,
    height: int,
) -> tuple[PlacedCaption, ...]:
    """Resolve visual styles, speaker colors, safe coordinates, and multi-speaker lane placements."""
    w = max(64, int(width))
    h = max(64, int(height))
    base_scale = min(w / 1080.0, h / 1080.0)
    is_portrait = h > w
    lane_anchors = _LANE_ANCHORS_PORTRAIT if is_portrait else _LANE_ANCHORS_LANDSCAPE
    speaker_map = {spk.id: spk for spk in speakers}

    enabled_events = sorted(
        (ev for ev in events if ev.enabled and ev.text.strip() and ev.end_ms > ev.start_ms),
        key=lambda ev: (ev.start_ms, ev.end_ms, ev.id),
    )
    if not enabled_events:
        return ()

    base_style = resolve_subtitle_style(settings)
    placed: list[PlacedCaption] = []
    # Track active placements for collision avoidance: (end_ms, lane, bbox_norm, speaker_id)
    active: list[tuple[int, str, tuple[float, float, float, float], str]] = []

    for ev in enabled_events:
        # Expire ended captions
        active = [item for item in active if item[0] > ev.start_ms]

        ev_style = resolve_subtitle_style(settings, preset_override=ev.style_preset) if ev.style_preset else base_style
        spk = speaker_map.get(ev.speaker_id)
        spk_name = spk.name if spk else "Unknown Speaker"

        # Resolve colors (speaker outline/glow when speaker_colors active and speaker is known)
        text_color = ev_style.text_color
        outline_color = ev_style.outline_color
        glow_color = ev_style.glow_color
        if ev_style.speaker_colors and spk is not None and spk.id != UNKNOWN_SPEAKER_ID:
            if spk.text_color and is_valid_hex_color(spk.text_color):
                text_color = normalize_hex_color(spk.text_color, text_color)
            outline_color = spk.effective_outline_color
            glow_color = spk.effective_glow_color
        if ev.local_overrides:
            if is_valid_hex_color(str(ev.local_overrides.get("text_color", ""))):
                text_color = normalize_hex_color(str(ev.local_overrides["text_color"]), text_color)
            if is_valid_hex_color(str(ev.local_overrides.get("outline_color", ""))):
                outline_color = normalize_hex_color(str(ev.local_overrides["outline_color"]), outline_color)
                glow_color = outline_color

        # Compute concurrent count to bound scale gracefully when crowded (min 0.78x)
        concurrent = len(active) + 1
        crowd_scale = 1.0 if concurrent <= 2 else (0.88 if concurrent == 3 else 0.78)
        local_scale = float(ev.local_overrides.get("scale", 1.0)) if isinstance(ev.local_overrides.get("scale"), (int, float)) else 1.0
        scale_factor = max(0.75, min(1.35, crowd_scale * local_scale))

        display_text = ev.text.upper() if ev_style.uppercase else ev.text
        font_px = max(14, round(ev_style.font_size_1080 * base_scale * scale_factor))
        outline_px = round(ev_style.outline_width_1080 * base_scale * scale_factor, 2)
        shadow_px = round(ev_style.shadow_offset_1080 * base_scale * scale_factor, 2)

        # Pick lane / normalized coordinates
        if ev.position is not None and ev.position.x_norm is not None and ev.position.y_norm is not None:
            lane = ev.position.lane or "custom"
            x_norm = max(0.06, min(0.94, ev.position.x_norm))
            y_norm = max(0.08, min(0.92, ev.position.y_norm))
            alignment = 5
            max_w_px = w * (ev_style.max_width_pct / 100.0)
            lines = _wrap_text(display_text, font_px, ev_style.font.resolved, max_w_px)
            bbox = _estimate_bbox_norm(lines, font_px, ev_style.font.resolved, outline_px, x_norm, y_norm, alignment, w, h)
        else:
            preferred_lane = (
                (ev.position.lane if ev.position and ev.position.lane in CAPTION_LANES else "")
                or (spk.default_lane if (ev_style.dynamic_position and spk and spk.default_lane in CAPTION_LANES) else "")
                or _default_lane_from_style(ev_style)
            )
            # Determine candidate lane order
            if ev_style.dynamic_position or active:
                candidates = [preferred_lane] + [ln for ln in _LANE_PRIORITY if ln != preferred_lane]
            else:
                candidates = [preferred_lane]

            chosen_lane = preferred_lane
            chosen_anchor = lane_anchors[preferred_lane]
            chosen_lines: tuple[str, ...] = ()
            chosen_bbox = (0.0, 0.0, 0.0, 0.0)
            for cand in candidates:
                cx, cy, align = lane_anchors[cand]
                # Side lanes get narrower wrap box so left/right speakers don't cross center
                side_narrow = 0.56 if ("left" in cand or "right" in cand) else (ev_style.max_width_pct / 100.0)
                max_w_px = w * min(ev_style.max_width_pct / 100.0, side_narrow if active else ev_style.max_width_pct / 100.0)
                lines = _wrap_text(display_text, font_px, ev_style.font.resolved, max_w_px)
                bbox = _estimate_bbox_norm(lines, font_px, ev_style.font.resolved, outline_px, cx, cy, align, w, h)
                collides = any(
                    item_lane == cand or _rects_overlap(bbox, item_bbox)
                    for _end, item_lane, item_bbox, _sid in active
                )
                if not collides:
                    chosen_lane = cand
                    chosen_anchor = (cx, cy, align)
                    chosen_lines = lines
                    chosen_bbox = bbox
                    break
            else:
                # Predictable fallback when all 8 lanes are occupied: stack upward safely inside frame
                cx, cy, align = lane_anchors[preferred_lane]
                cy = max(0.14, min(0.86, cy - 0.12 * (len(active) % 4)))
                max_w_px = w * (ev_style.max_width_pct / 100.0)
                chosen_lines = _wrap_text(display_text, font_px, ev_style.font.resolved, max_w_px)
                chosen_bbox = _estimate_bbox_norm(chosen_lines, font_px, ev_style.font.resolved, outline_px, cx, cy, align, w, h)
                chosen_anchor = (cx, cy, align)

            lane = chosen_lane
            x_norm, y_norm, alignment = chosen_anchor
            lines = chosen_lines
            bbox = chosen_bbox

        x_px = max(12, min(w - 12, round(x_norm * w)))
        y_px = max(12, min(h - 12, round(y_norm * h)))

        req_anim = ev.animation or ev_style.animation
        anim = req_anim
        anim_fallback = ""
        if req_anim == "Progressive Reveal" and not (ev.has_word_timing and ev.words):
            anim = "Pop-In"
            anim_fallback = "Word timestamps unavailable; using Pop-In phrase fallback."
        elif req_anim == "Word Highlight" and not (ev.has_word_timing and ev.words):
            anim = "Fade"
            anim_fallback = "Word timestamps unavailable; using Fade phrase fallback."
        elif req_anim == "Emphasis Punch" and not ev.emphasis and not (ev.has_word_timing and ev.words):
            anim = "Pop-In"
            anim_fallback = "No word emphasis or word timing; using Pop-In fallback."

        placed.append(
            PlacedCaption(
                event_id=ev.id,
                start_ms=ev.start_ms,
                end_ms=ev.end_ms,
                text=ev.text,
                display_text=display_text,
                wrapped_lines=lines,
                speaker_id=ev.speaker_id,
                speaker_name=spk_name,
                lane=lane,
                x_px=x_px,
                y_px=y_px,
                x_norm=x_norm,
                y_norm=y_norm,
                alignment=alignment,
                scale_factor=scale_factor,
                font_px=font_px,
                text_color=text_color,
                outline_color=outline_color,
                glow_color=glow_color,
                outline_px=outline_px,
                glow_intensity=ev_style.glow_intensity,
                shadow_opacity=ev_style.shadow_opacity,
                shadow_px=shadow_px,
                animation=anim,
                animation_fallback=anim_fallback,
                words=ev.words,
                has_word_timing=ev.has_word_timing,
                emphasis=ev.emphasis if ev_style.word_emphasis else (),
                bbox_norm=bbox,
            )
        )
        active.append((ev.end_ms, lane, bbox, ev.speaker_id))

    return tuple(placed)


# ---------------------------------------------------------------------------
# ASS compilation (glow layer, colored outlines, animations, emphasis spans)
# ---------------------------------------------------------------------------

def _apply_emphasis_markup(
    lines: Sequence[str],
    emphasis: Sequence[EmphasisSpan],
    base_outline_px: float,
    default_accent: str,
) -> str:
    """Format wrapped lines with optional per-word EmphasisSpan ASS overrides."""
    if not emphasis:
        return r"\N".join(escape_ass_text(line) for line in lines)

    word_idx = 0
    formatted_lines: list[str] = []
    for line in lines:
        tokens = line.split(" ")
        out_tokens: list[str] = []
        for tok in tokens:
            span = next((sp for sp in emphasis if sp.start_word <= word_idx < sp.end_word), None)
            escaped = escape_ass_text(tok)
            if span is not None:
                tags: list[str] = []
                if span.color and is_valid_hex_color(span.color):
                    tags.append(rf"\1c{_ass_color(span.color)}")
                elif default_accent:
                    tags.append(rf"\1c{_ass_color(default_accent)}")
                pct = max(85, min(160, round(span.scale * 100)))
                if pct != 100:
                    tags.append(rf"\fscx{pct}\fscy{pct}")
                if span.bold is not None:
                    tags.append(rf"\b{1 if span.bold else 0}")
                if span.italic is not None:
                    tags.append(rf"\i{1 if span.italic else 0}")
                if span.outline_boost > 0:
                    tags.append(rf"\bord{base_outline_px + span.outline_boost:.1f}")
                if span.glow:
                    tags.append(r"\blur3")
                reset = r"\rDefault"
                # Restore base line styling after emphasized token by resetting only modified attributes
                reset_tags: list[str] = []
                if span.color or default_accent:
                    reset_tags.append(r"\1c")
                if pct != 100:
                    reset_tags.append(r"\fscx100\fscy100")
                if span.bold is not None:
                    reset_tags.append(r"\b")
                if span.italic is not None:
                    reset_tags.append(r"\i")
                if span.outline_boost > 0:
                    reset_tags.append(rf"\bord{base_outline_px:.1f}")
                if span.glow:
                    reset_tags.append(r"\blur0")
                _ = reset
                out_tokens.append("{" + "".join(tags) + "}" + escaped + "{" + "".join(reset_tags) + "}")
            else:
                out_tokens.append(escaped)
            word_idx += 1
        formatted_lines.append(" ".join(out_tokens))
    return r"\N".join(formatted_lines)


def _animation_tags(anim: str, duration_ms: int) -> str:
    dur = max(1, int(duration_ms))
    if anim == "None" or anim == "Static":
        return ""
    if anim == "Fade":
        fade_in = min(140, max(25, dur // 4))
        fade_out = min(120, max(20, dur // 5))
        return rf"\fad({fade_in},{fade_out})"
    if anim == "Pop-In":
        t1 = min(95, max(30, dur // 4))
        t2 = min(195, max(t1 + 35, dur // 2))
        return rf"\fscx78\fscy78\t(0,{t1},\fscx112\fscy112)\t({t1},{t2},\fscx100\fscy100)"
    if anim == "Bounce":
        t1 = min(85, max(25, dur // 5))
        t2 = min(165, max(t1 + 30, dur // 3))
        t3 = min(245, max(t2 + 30, dur // 2))
        return (
            rf"\fscx72\fscy72\t(0,{t1},\fscx116\fscy116)"
            rf"\t({t1},{t2},\fscx95\fscy95)\t({t2},{t3},\fscx100\fscy100)"
        )
    if anim == "Emphasis Punch":
        t1 = min(100, max(30, dur // 4))
        t2 = min(220, max(t1 + 40, dur // 2))
        return rf"\fscx90\fscy90\t(0,{t1},\fscx118\fscy118)\t({t1},{t2},\fscx100\fscy100)"
    return ""


def _build_dialogue_rows(
    cap: PlacedCaption,
    *,
    base_scale: float,
    uppercase: bool,
) -> list[tuple[int, int, int, str]]:
    """Generate ASS Dialogue rows (layer, start_ms, end_ms, row_text) for one PlacedCaption."""
    rows: list[tuple[int, int, int, str]] = []
    shadow_alpha = _opacity_to_ass_alpha(cap.shadow_opacity)
    base_style_tags = (
        rf"\an{cap.alignment}"
        rf"\fs{cap.font_px}"
        rf"\1c{_ass_color(cap.text_color)}"
        rf"\3c{_ass_color(cap.outline_color)}"
        rf"\4c&H{shadow_alpha}000000&"
        rf"\bord{cap.outline_px:.1f}"
        rf"\shad{cap.shadow_px:.1f}"
    )

    def _emit_pair(start_ms: int, end_ms: int, body: str, extra_tags: str, x_px: int, y_px: int) -> None:
        if end_ms <= start_ms:
            return
        pos_tag = rf"\pos({x_px},{y_px})"
        if cap.glow_intensity > 0.01:
            glow_bord = cap.outline_px + max(2.0, round(10.0 * base_scale * cap.glow_intensity, 1))
            glow_blur = max(2.0, round(10.0 * base_scale * cap.glow_intensity, 1))
            glow_alpha = _opacity_to_ass_alpha(min(0.85, 0.25 + cap.glow_intensity * 0.55))
            glow_tags = (
                rf"\an{cap.alignment}{pos_tag}\fs{cap.font_px}"
                rf"\1a&HFF&\4a&HFF&\3a&H{glow_alpha}&"
                rf"\3c{_ass_color(cap.glow_color)}"
                rf"\bord{glow_bord:.1f}\blur{glow_blur:.1f}\shad0"
                + extra_tags
            )
            rows.append((
                0, start_ms, end_ms,
                f"Dialogue: 0,{_ass_time(start_ms)},{_ass_time(end_ms)},Default,{escape_ass_text(cap.speaker_name)},0,0,0,,{{{glow_tags}}}{body}",
            ))
        main_tags = base_style_tags + pos_tag + extra_tags
        rows.append((
            1, start_ms, end_ms,
            f"Dialogue: 1,{_ass_time(start_ms)},{_ass_time(end_ms)},Default,{escape_ass_text(cap.speaker_name)},0,0,0,,{{{main_tags}}}{body}",
        ))

    dur = cap.end_ms - cap.start_ms

    # Word-synchronized Progressive Reveal
    if cap.animation == "Progressive Reveal" and cap.has_word_timing and cap.words:
        words = cap.words
        for idx, word in enumerate(words):
            w_start = max(cap.start_ms, word.start_ms)
            w_end = words[idx + 1].start_ms if idx + 1 < len(words) else cap.end_ms
            w_end = min(cap.end_ms, max(w_start + 30, w_end))
            partial = " ".join(w.text for w in words[: idx + 1])
            if uppercase:
                partial = partial.upper()
            pop = r"\fscx92\fscy92\t(0,65,\fscx100\fscy100)" if idx == 0 else ""
            _emit_pair(w_start, w_end, escape_ass_text(partial), pop, cap.x_px, cap.y_px)
        return rows

    # Word-synchronized Highlight
    if cap.animation == "Word Highlight" and cap.has_word_timing and cap.words:
        words = cap.words
        accent = "#FFD60A" if cap.outline_color.upper() != "#FFD60A" else "#00E5FF"
        plain = [escape_ass_text(w.text.upper() if uppercase else w.text) for w in words]
        for idx, word in enumerate(words):
            w_start = max(cap.start_ms, word.start_ms)
            w_end = words[idx + 1].start_ms if idx + 1 < len(words) else cap.end_ms
            w_end = min(cap.end_ms, max(w_start + 30, w_end))
            tokens = plain.copy()
            tokens[idx] = (
                rf"{{\1c{_ass_color(accent)}\fscy114\b1}}"
                + plain[idx]
                + rf"{{\1c{_ass_color(cap.text_color)}\fscy100}}"
            )
            _emit_pair(w_start, w_end, " ".join(tokens), "", cap.x_px, cap.y_px)
        return rows

    # Local Text Shake (bounded caption jitter only — never gameplay video!)
    if cap.animation == "Text Shake":
        body = _apply_emphasis_markup(cap.wrapped_lines, cap.emphasis, cap.outline_px, "#FFD60A")
        amp = max(2, round(4.0 * base_scale))
        offsets = ((amp, -amp), (-amp, amp), (amp, amp), (-amp, -amp), (max(1, amp // 2), 0))
        step_ms = min(45, max(25, dur // 10))
        cursor = cap.start_ms
        for dx, dy in offsets:
            nxt = min(cap.end_ms, cursor + step_ms)
            if nxt > cursor:
                _emit_pair(cursor, nxt, body, "", cap.x_px + dx, cap.y_px + dy)
            cursor = nxt
            if cursor >= cap.end_ms:
                break
        if cursor < cap.end_ms:
            _emit_pair(cursor, cap.end_ms, body, "", cap.x_px, cap.y_px)
        return rows

    # Standard phrase animations (None, Fade, Pop-In, Bounce, Emphasis Punch)
    accent = "#FFD60A" if cap.outline_color.upper() != "#FFD60A" else "#00E5FF"
    body = _apply_emphasis_markup(cap.wrapped_lines, cap.emphasis, cap.outline_px, accent)
    anim_tags = _animation_tags(cap.animation, dur)
    _emit_pair(cap.start_ms, cap.end_ms, body, anim_tags, cap.x_px, cap.y_px)
    return rows


def write_manual_ass(
    events: Sequence[SubtitleEvent],
    speakers: Sequence[SpeakerProfile],
    settings: SubtitleSettings,
    resolution: tuple[int, int],
    output: Path,
) -> tuple[tuple[PlacedCaption, ...], ResolvedFont]:
    """Compile structured SubtitleEvents into a verified libass `.ass` file."""
    width, height = max(64, int(resolution[0])), max(64, int(resolution[1]))
    base_scale = min(width / 1080.0, height / 1080.0)
    style = resolve_subtitle_style(settings)
    placed = layout_subtitle_events(events, speakers, settings, width, height)

    shadow_alpha = _opacity_to_ass_alpha(style.shadow_opacity)
    margin_x = max(12, round(width * 0.05))
    margin_y = max(12, round(height * 0.06))
    font_px = max(14, round(style.font_size_1080 * base_scale))
    outline_px = round(style.outline_width_1080 * base_scale, 1)
    shadow_px = round(style.shadow_offset_1080 * base_scale, 1)

    style_row = (
        f"Default,{style.font.resolved},{font_px},"
        f"{_ass_color(style.text_color, '00')},{_ass_color(style.outline_color, '00')},"
        f"{_ass_color(style.outline_color, '00')},&H{shadow_alpha}000000,"
        f"{-int(style.bold)},0,0,0,100,100,0,0,1,"
        f"{outline_px},{shadow_px},2,{margin_x},{margin_x},{margin_y},-1"
    )
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "ScaledBorderAndShadow: yes\n"
        "WrapStyle: 0\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: {style_row}\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    rows: list[tuple[int, int, int, str]] = []
    for cap in placed:
        rows.extend(_build_dialogue_rows(cap, base_scale=base_scale, uppercase=style.uppercase))
    rows.sort(key=lambda item: (item[0], item[1], item[2]))

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(header + "\n".join(row for _, _, _, row in rows) + "\n", encoding="utf-8-sig")
    return placed, style.font


def write_composed_ass(
    project: ManualProject,
    resolution: tuple[int, int],
    output: Path,
) -> tuple[tuple[PlacedCaption, ...], ResolvedFont]:
    """Write a composition-timed ASS file for Combined export or external ASS sidecar."""
    composed: tuple[ComposedSubtitleEvent, ...] = map_events_to_composition(project, enabled_only=True)
    projected_events = [
        replace(
            item.event,
            start_ms=item.composed_start_ms,
            end_ms=item.composed_end_ms,
            words=item.words,
            has_word_timing=bool(item.words) and item.event.has_word_timing,
        )
        for item in composed
    ]
    return write_manual_ass(
        projected_events,
        project.subtitles.speakers,
        project.editing.subtitles,
        resolution,
        output,
    )


def build_subtitles_filter_arg(ass_filename: str, fonts_dir: Path | None) -> str:
    """Build a platform-safe FFmpeg libass filter string for a relative ASS filename in cwd."""
    if fonts_dir is not None and fonts_dir.is_dir():
        escaped_dir = str(fonts_dir.resolve()).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        return f"subtitles='{ass_filename}':fontsdir='{escaped_dir}'"
    return f"subtitles='{ass_filename}'"


# ---------------------------------------------------------------------------
# Accurate single-frame FFmpeg/libass preview rendering
# ---------------------------------------------------------------------------

def render_accurate_subtitle_frame(
    source: MediaSource,
    project: ManualProject,
    clip_id: str,
    clip_local_ms: int,
    output_png: Path,
    manager: ProcessManager,
    *,
    max_width: int = 960,
) -> Path:
    """Render one pixel-exact frame through bundled FFmpeg + libass for Subtitle Review preview.

    Extracts only the single requested frame (never renders the whole video) and
    burns the exact same ASS script used by final export.
    """
    manager.check_cancelled()
    clip = next((c for c in project.clips if c.id == clip_id), None)
    if clip is None:
        raise ValueError("Clip not found for accurate subtitle preview.")
    clamped_local = max(0, min(clip.duration_ms - 1, int(clip_local_ms)))
    source_ms = clip.start_ms + clamped_local

    out_w = source.height if source.rotation % 180 else source.width
    out_h = source.width if source.rotation % 180 else source.height
    out_w = max(64, out_w + out_w % 2)
    out_h = max(64, out_h + out_h % 2)

    # Shift clip-local events so `clamped_local` lands at t=0.050s in the 1-frame ASS timeline
    # (gives libass exact active caption state at the requested timestamp including animation state)
    clip_events = project.subtitles.events_for_clip(clip_id, enabled_only=True)
    # Build ASS at full clip-local time and feed FFmpeg a 1-frame clip with setpts at clamped_local!
    with TemporaryDirectory(prefix="autoclip-sub-prev-") as tmp_dir:
        work = Path(tmp_dir)
        ass_path = work / "preview.ass"
        _placed, font = write_manual_ass(
            clip_events,
            project.subtitles.speakers,
            project.editing.subtitles,
            (out_w, out_h),
            ass_path,
        )
        sub_filter = build_subtitles_filter_arg("preview.ass", font.fonts_dir)
        scale_filter = f",scale='min({max_width},iw)':-2" if out_w > max_width else ""
        # Shift single-frame PTS to the exact clip-local time so libass evaluates exact animation state!
        pts_sec = clamped_local / 1000.0
        vf = (
            f"pad=ceil(iw/2)*2:ceil(ih/2)*2,"
            f"setpts=PTS-STARTPTS+{pts_sec:.3f}/TB,"
            f"{sub_filter}{scale_filter}"
        )
        ffmpeg = find_media_tool("ffmpeg")
        output_png.parent.mkdir(parents=True, exist_ok=True)
        seek_str = f"{source_ms // 1000}.{source_ms % 1000:03d}"
        command = [
            ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-y",
            "-ss", seek_str, "-i", str(source.path),
            "-map", f"0:{source.video_index}",
            "-frames:v", "1",
            "-vf", vf,
            str(output_png),
        ]
        manager.run(command, cwd=work, output_tail=20)
    manager.check_cancelled()
    if not output_png.is_file() or output_png.stat().st_size == 0:
        raise RuntimeError("FFmpeg did not produce an accurate subtitle preview frame.")
    return output_png
