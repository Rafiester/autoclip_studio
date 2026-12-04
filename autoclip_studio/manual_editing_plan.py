"""Structured Phase 3 Editing Plan, Effect/Transition Registries, Composition Builder, Validator, and Phase 4 Capability Catalog.

Separates editing decisions from rendering execution:
  - Authoritative timing unit: integer milliseconds (`time_unit: "ms"`), matching Phase 1 & Phase 2.
  - Clip-scoped events stay attached to their `clip_id` across clip reordering.
  - Transition boundaries are keyed by stable `(from_clip_id, to_clip_id)` adjacency.
  - No executable code, arbitrary FFmpeg expressions, or shell commands are permitted in plan data.
  - `export_capability_catalog()` derives the machine-readable Phase 4 AI catalog directly from the
    exact same registries enforced by the validator and compiler.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import math
from typing import Any, Mapping, Sequence
from uuid import uuid4

from .manual_subtitles import ComposedSubtitleEvent, is_valid_hex_color, map_events_to_composition

EDITING_PLAN_SCHEMA_VERSION = 1

EVENT_ORIGINS: tuple[str, ...] = ("manual", "preset", "rule", "ai")
INTENSITY_LEVELS: tuple[str, ...] = ("subtle", "balanced", "energetic", "custom")
EASING_STYLES: tuple[str, ...] = ("linear", "ease_in", "ease_out", "ease_in_out", "impact", "damped")
EFFECT_LAYERS: tuple[str, ...] = ("gameplay", "overlay", "composed")
OVERLAY_MODES: tuple[str, ...] = ("reaction", "corner", "center", "pip", "full_frame", "annotation")
OVERLAY_LAYERS: tuple[str, ...] = ("clip_overlay", "composition_overlay", "foreground")
FREEZE_AUDIO_POLICIES: tuple[str, ...] = ("continue", "mute", "fade")

# Conservative default editing budget (enforced by validator and exposed to Phase 4 AI Director)
EFFECT_BUDGET: dict[str, Any] = {
    "max_concurrent_visual_effects": 4,
    "max_concurrent_overlays": 3,
    "max_concurrent_audio_events": 4,
    "max_events_per_project": 200,
    "max_event_duration_ms": 15_000,
    "min_event_duration_ms": 80,
    "max_zoom_scale": 1.80,
    "max_shake_intensity": 0.06,
    "min_flash_spacing_ms": 600,
    "max_flash_opacity": 0.85,
    "reduced_flash_max_opacity": 0.30,
    "max_overlay_video_duration_ms": 30_000,
    "max_preview_duration_ms": 8_000,
}

# Machine-readable intensity level mappings (Phase 3 defaults + Phase 4 bounds)
INTENSITY_PRESETS: dict[str, dict[str, Any]] = {
    "subtle": {
        "label": "Subtle",
        "description": "Small camera moves, brief color accents, and restrained SFX gain.",
        "zoom_scale": 1.12,
        "shake_intensity": 0.012,
        "color_strength": 0.65,
        "flash_opacity": 0.30,
        "sfx_gain_db": -10.0,
        "speed_lines_opacity": 0.45,
        "max_zoom_scale": 1.25,
    },
    "balanced": {
        "label": "Balanced",
        "description": "Controlled punch-in zooms, moderate shake, clear dramatic accents, and balanced SFX.",
        "zoom_scale": 1.25,
        "shake_intensity": 0.024,
        "color_strength": 0.85,
        "flash_opacity": 0.55,
        "sfx_gain_db": -6.0,
        "speed_lines_opacity": 0.65,
        "max_zoom_scale": 1.50,
    },
    "energetic": {
        "label": "Energetic",
        "description": "Stronger bounded camera emphasis, richer overlays, and punchier SFX.",
        "zoom_scale": 1.38,
        "shake_intensity": 0.040,
        "color_strength": 1.0,
        "flash_opacity": 0.72,
        "sfx_gain_db": -3.0,
        "speed_lines_opacity": 0.82,
        "max_zoom_scale": 1.80,
    },
}


# ---------------------------------------------------------------------------
# Parameter Schema, Transition Registry & Visual Effect Registry
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ParameterSpec:
    name: str
    kind: str  # "float" | "int" | "bool" | "enum" | "color"
    default: Any
    minimum: float | int | None = None
    maximum: float | int | None = None
    choices: tuple[str, ...] = ()
    label: str = ""
    description: str = ""


@dataclass(frozen=True)
class TransitionSpec:
    id: str
    name: str
    description: str
    xfade_name: str  # "" for hard_cut
    default_duration_ms: int
    min_duration_ms: int
    max_duration_ms: int
    overlaps: bool
    audio_behavior: str  # "hard_cut" | "acrossfade"
    required_filters: tuple[str, ...]
    lossless_compatible: bool = False
    flash_sensitive: bool = False


TRANSITION_REGISTRY: dict[str, TransitionSpec] = {
    "hard_cut": TransitionSpec(
        id="hard_cut",
        name="Hard Cut",
        description="Immediate switch between adjacent clips with zero overlap (lossless-compatible).",
        xfade_name="",
        default_duration_ms=0,
        min_duration_ms=0,
        max_duration_ms=0,
        overlaps=False,
        audio_behavior="hard_cut",
        required_filters=(),
        lossless_compatible=True,
    ),
    "crossfade": TransitionSpec(
        id="crossfade",
        name="Crossfade",
        description="Smooth visual blend and synchronized audio crossfade between clips.",
        xfade_name="fade",
        default_duration_ms=300,
        min_duration_ms=100,
        max_duration_ms=2000,
        overlaps=True,
        audio_behavior="acrossfade",
        required_filters=("xfade", "acrossfade"),
    ),
    "fade_black": TransitionSpec(
        id="fade_black",
        name="Fade Through Black",
        description="Overlapping dip through black between outgoing and incoming clips.",
        xfade_name="fadeblack",
        default_duration_ms=400,
        min_duration_ms=150,
        max_duration_ms=2000,
        overlaps=True,
        audio_behavior="acrossfade",
        required_filters=("xfade", "acrossfade"),
    ),
    "fade_white": TransitionSpec(
        id="fade_white",
        name="Flash Transition",
        description="Short energetic fade through white between adjacent clips (bounded for safety).",
        xfade_name="fadewhite",
        default_duration_ms=250,
        min_duration_ms=100,
        max_duration_ms=800,
        overlaps=True,
        audio_behavior="acrossfade",
        required_filters=("xfade", "acrossfade"),
        flash_sensitive=True,
    ),
    "slide_left": TransitionSpec(
        id="slide_left",
        name="Slide Left",
        description="Directional slide bringing the next clip in from the right.",
        xfade_name="slideleft",
        default_duration_ms=300,
        min_duration_ms=150,
        max_duration_ms=1200,
        overlaps=True,
        audio_behavior="acrossfade",
        required_filters=("xfade", "acrossfade"),
    ),
    "slide_right": TransitionSpec(
        id="slide_right",
        name="Slide Right",
        description="Directional slide bringing the next clip in from the left.",
        xfade_name="slideright",
        default_duration_ms=300,
        min_duration_ms=150,
        max_duration_ms=1200,
        overlaps=True,
        audio_behavior="acrossfade",
        required_filters=("xfade", "acrossfade"),
    ),
    "zoom_in": TransitionSpec(
        id="zoom_in",
        name="Zoom Transition",
        description="Energetic zoom blend into the incoming clip while preserving output bounds.",
        xfade_name="zoomin",
        default_duration_ms=300,
        min_duration_ms=150,
        max_duration_ms=1000,
        overlaps=True,
        audio_behavior="acrossfade",
        required_filters=("xfade", "acrossfade"),
    ),
}

# Map legacy Phase 0/1 display names cleanly to stable Phase 3 IDs
LEGACY_TRANSITION_MAP: dict[str, str] = {
    "Hard Cut": "hard_cut",
    "Crossfade": "crossfade",
    "Fade Black": "fade_black",
    "Fade Through Black": "fade_black",
    "Flash": "fade_white",
    "Slide Left": "slide_left",
    "Slide Right": "slide_right",
    "Zoom": "zoom_in",
}


@dataclass(frozen=True)
class EffectSpec:
    id: str
    name: str
    category: str
    description: str
    use_cases: tuple[str, ...]
    default_duration_ms: int
    min_duration_ms: int
    max_duration_ms: int
    supported_layers: tuple[str, ...]
    default_layer: str
    conflict_group: str  # "" = stackable freely; non-empty = exclusive within overlapping window
    relative_cost: str  # "low" | "medium" | "high"
    required_filters: tuple[str, ...]
    params: tuple[ParameterSpec, ...]

    def default_params(self) -> dict[str, Any]:
        return {p.name: p.default for p in self.params}


EFFECT_REGISTRY: dict[str, EffectSpec] = {
    "punch_zoom": EffectSpec(
        id="punch_zoom",
        name="Punch-in Zoom",
        category="Camera & Motion",
        description="Briefly zooms toward a normalized focal point and returns smoothly to normal framing.",
        use_cases=("sudden reaction", "punchline emphasis", "gameplay mistake"),
        default_duration_ms=450,
        min_duration_ms=120,
        max_duration_ms=6000,
        supported_layers=("gameplay", "composed"),
        default_layer="gameplay",
        conflict_group="camera_transform",
        relative_cost="medium",
        required_filters=("scale", "crop"),
        params=(
            ParameterSpec("scale", "float", 1.25, 1.05, 1.80, label="Zoom scale"),
            ParameterSpec("anchor_x", "float", 0.50, 0.0, 1.0, label="Anchor X"),
            ParameterSpec("anchor_y", "float", 0.50, 0.0, 1.0, label="Anchor Y"),
            ParameterSpec("entry_ms", "int", 80, 0, 1500, label="Entry (ms)"),
            ParameterSpec("exit_ms", "int", 120, 0, 1500, label="Exit (ms)"),
            ParameterSpec("easing", "enum", "ease_out", choices=EASING_STYLES, label="Easing"),
        ),
    ),
    "screen_shake": EffectSpec(
        id="screen_shake",
        name="Screen Shake",
        category="Camera & Motion",
        description="Deterministic bounded gameplay camera shake with overscan compensation (no black edges).",
        use_cases=("explosion", "rage shout", "shock reaction", "comic impact"),
        default_duration_ms=400,
        min_duration_ms=100,
        max_duration_ms=4000,
        supported_layers=("gameplay", "composed"),
        default_layer="gameplay",
        conflict_group="camera_shake",
        relative_cost="medium",
        required_filters=("scale", "crop"),
        params=(
            ParameterSpec("intensity_x", "float", 0.024, 0.004, 0.06, label="Horizontal intensity"),
            ParameterSpec("intensity_y", "float", 0.020, 0.004, 0.06, label="Vertical intensity"),
            ParameterSpec("frequency", "float", 18.0, 4.0, 35.0, label="Frequency (Hz)"),
            ParameterSpec("damping", "float", 0.55, 0.0, 1.0, label="Damping"),
        ),
    ),
    "spotlight_zoom": EffectSpec(
        id="spotlight_zoom",
        name="Spotlight Zoom",
        category="Focus & Emphasis",
        description="Zooms toward an explicit focal point while dimming surrounding gameplay.",
        use_cases=("highlight HUD element", "highlight item", "highlight player mistake"),
        default_duration_ms=900,
        min_duration_ms=200,
        max_duration_ms=6000,
        supported_layers=("gameplay",),
        default_layer="gameplay",
        conflict_group="camera_transform",
        relative_cost="medium",
        required_filters=("scale", "crop", "vignette"),
        params=(
            ParameterSpec("scale", "float", 1.32, 1.05, 1.80, label="Zoom scale"),
            ParameterSpec("anchor_x", "float", 0.50, 0.0, 1.0, label="Anchor X"),
            ParameterSpec("anchor_y", "float", 0.50, 0.0, 1.0, label="Anchor Y"),
            ParameterSpec("dim_strength", "float", 0.55, 0.0, 0.90, label="Surround dim"),
            ParameterSpec("highlight_ring", "bool", True, label="Show highlight ring"),
            ParameterSpec("entry_ms", "int", 120, 0, 1500, label="Entry (ms)"),
            ParameterSpec("exit_ms", "int", 140, 0, 1500, label="Exit (ms)"),
        ),
    ),
    "freeze_frame": EffectSpec(
        id="freeze_frame",
        name="Freeze Frame",
        category="Frame Manipulation",
        description="Duration-preserving held frame over the selected interval without shifting clip/subtitle timing.",
        use_cases=("awkward pause", " comedic realization", "mid-air fail"),
        default_duration_ms=800,
        min_duration_ms=150,
        max_duration_ms=5000,
        supported_layers=("gameplay",),
        default_layer="gameplay",
        conflict_group="freeze_frame",
        relative_cost="low",
        required_filters=("trim", "tpad", "setpts"),
        params=(
            ParameterSpec("audio_policy", "enum", "continue", choices=FREEZE_AUDIO_POLICIES, label="Audio during freeze"),
            ParameterSpec("zoom_scale", "float", 1.0, 1.0, 1.5, label="Optional freeze zoom"),
        ),
    ),
    "grayscale": EffectSpec(
        id="grayscale",
        name="Grayscale",
        category="Color & Lighting",
        description="Desaturates gameplay while keeping colorful gaming captions vibrant.",
        use_cases=("failure", "awkward silence", "disappointment"),
        default_duration_ms=1200,
        min_duration_ms=150,
        max_duration_ms=12000,
        supported_layers=("gameplay", "composed"),
        default_layer="gameplay",
        conflict_group="color_grade",
        relative_cost="low",
        required_filters=("hue",),
        params=(
            ParameterSpec("strength", "float", 1.0, 0.1, 1.0, label="Desaturation"),
            ParameterSpec("fade_in_ms", "int", 120, 0, 1000, label="Fade in (ms)"),
            ParameterSpec("fade_out_ms", "int", 120, 0, 1000, label="Fade out (ms)"),
        ),
    ),
    "sepia": EffectSpec(
        id="sepia",
        name="Sepia",
        category="Color & Lighting",
        description="Warm flashback-style sepia color treatment applied to gameplay.",
        use_cases=("nostalgia", "flashback joke", "mock dramatic story"),
        default_duration_ms=1400,
        min_duration_ms=150,
        max_duration_ms=12000,
        supported_layers=("gameplay", "composed"),
        default_layer="gameplay",
        conflict_group="color_grade",
        relative_cost="low",
        required_filters=("colorchannelmixer",),
        params=(
            ParameterSpec("strength", "float", 0.85, 0.1, 1.0, label="Strength"),
            ParameterSpec("warmth", "float", 0.65, 0.0, 1.0, label="Warmth"),
            ParameterSpec("fade_in_ms", "int", 120, 0, 1000, label="Fade in (ms)"),
            ParameterSpec("fade_out_ms", "int", 120, 0, 1000, label="Fade out (ms)"),
        ),
    ),
    "red_rage": EffectSpec(
        id="red_rage",
        name="Red Rage",
        category="Reaction Effects",
        description="Composite intense red tint, contrast boost, dark vignette, and optional subtle blur.",
        use_cases=("angry outburst", "intense panic", "exaggerated reaction"),
        default_duration_ms=900,
        min_duration_ms=150,
        max_duration_ms=8000,
        supported_layers=("gameplay", "composed"),
        default_layer="gameplay",
        conflict_group="color_grade",
        relative_cost="medium",
        required_filters=("colorchannelmixer", "eq", "vignette"),
        params=(
            ParameterSpec("tint", "float", 0.72, 0.1, 1.0, label="Red tint"),
            ParameterSpec("contrast", "float", 1.18, 1.0, 1.5, label="Contrast"),
            ParameterSpec("vignette", "float", 0.55, 0.0, 1.0, label="Vignette"),
            ParameterSpec("blur", "float", 0.0, 0.0, 4.0, label="Subtle blur"),
            ParameterSpec("entry_ms", "int", 80, 0, 1000, label="Entry (ms)"),
            ParameterSpec("exit_ms", "int", 120, 0, 1000, label="Exit (ms)"),
        ),
    ),
    "flash": EffectSpec(
        id="flash",
        name="Flash",
        category="Color & Lighting",
        description="Short controlled white, red, or dark flash with safety spacing and reduced-flash limits.",
        use_cases=("impact hit", "sudden realization", "scene punctuation"),
        default_duration_ms=180,
        min_duration_ms=80,
        max_duration_ms=500,
        supported_layers=("gameplay", "composed"),
        default_layer="gameplay",
        conflict_group="flash",
        relative_cost="low",
        required_filters=("drawbox",),
        params=(
            ParameterSpec("variant", "enum", "white", choices=("white", "red", "dark"), label="Variant"),
            ParameterSpec("opacity", "float", 0.55, 0.1, 0.85, label="Opacity"),
        ),
    ),
    "zoom_blur": EffectSpec(
        id="zoom_blur",
        name="Zoom Blur (Approximation)",
        category="Distortion",
        description="Multi-tap concentric zoom-blur approximation with optional zoom for dramatic reactions.",
        use_cases=("shocked realization", "dramatic rush", "exaggerated speed"),
        default_duration_ms=550,
        min_duration_ms=120,
        max_duration_ms=4000,
        supported_layers=("gameplay",),
        default_layer="gameplay",
        conflict_group="blur",
        relative_cost="high",
        required_filters=("scale", "crop", "overlay", "gblur"),
        params=(
            ParameterSpec("strength", "float", 0.55, 0.1, 1.0, label="Blur strength"),
            ParameterSpec("zoom", "float", 1.14, 1.02, 1.35, label="Zoom spread"),
            ParameterSpec("anchor_x", "float", 0.50, 0.0, 1.0, label="Anchor X"),
            ParameterSpec("anchor_y", "float", 0.50, 0.0, 1.0, label="Anchor Y"),
        ),
    ),
    "comedic_warp": EffectSpec(
        id="comedic_warp",
        name="Comedic Warp",
        category="Distortion",
        description="Bounded elastic horizontal or vertical stretch returning cleanly to normal aspect.",
        use_cases=("goofy reaction", "mock shock", "comedic exaggeration"),
        default_duration_ms=420,
        min_duration_ms=120,
        max_duration_ms=3000,
        supported_layers=("gameplay",),
        default_layer="gameplay",
        conflict_group="camera_transform",
        relative_cost="medium",
        required_filters=("scale", "crop"),
        params=(
            ParameterSpec("axis", "enum", "horizontal", choices=("horizontal", "vertical", "pulse"), label="Warp axis"),
            ParameterSpec("amount", "float", 1.22, 1.05, 1.40, label="Stretch amount"),
        ),
    ),
    "speed_lines": EffectSpec(
        id="speed_lines",
        name="Anime Speed Lines",
        category="Graphic Overlays",
        description="Original procedural radial speed-line overlay that keeps the center readable.",
        use_cases=("sudden action", "surprise shout", "intense rush"),
        default_duration_ms=700,
        min_duration_ms=150,
        max_duration_ms=6000,
        supported_layers=("gameplay", "overlay"),
        default_layer="overlay",
        conflict_group="",
        relative_cost="low",
        required_filters=("overlay", "scale"),
        params=(
            ParameterSpec("variant", "enum", "dark", choices=("dark", "white"), label="Line style"),
            ParameterSpec("opacity", "float", 0.68, 0.15, 1.0, label="Opacity"),
            ParameterSpec("scale", "float", 1.0, 0.85, 1.35, label="Scale"),
            ParameterSpec("rotation_deg", "float", 0.0, -180.0, 180.0, label="Rotation (deg)"),
        ),
    ),
}


@dataclass(frozen=True)
class EditingPresetSpec:
    name: str
    id: str
    description: str
    subtitle_style: str
    subtitles_enabled: bool
    default_transition: str
    default_transition_ms: int
    intensity: str
    allowed_effect_categories: tuple[str, ...]
    lossless_when_clean: bool = False


EDITING_PRESET_CATALOG: dict[str, EditingPresetSpec] = {
    "Original / Clean Cut": EditingPresetSpec(
        name="Original / Clean Cut",
        id="clean_cut",
        description="Hard cuts, no gameplay effects or SFX, optional subtitles, lossless stream copy preserved.",
        subtitle_style="Clean",
        subtitles_enabled=False,
        default_transition="hard_cut",
        default_transition_ms=0,
        intensity="subtle",
        allowed_effect_categories=(),
        lossless_when_clean=True,
    ),
    "Gaming Comedy": EditingPresetSpec(
        name="Gaming Comedy",
        id="gaming_comedy",
        description="Expressive gaming subtitles, short transitions, punch zoom, shake, dramatic colors, overlays, and SFX.",
        subtitle_style="Gaming Comedy",
        subtitles_enabled=True,
        default_transition="hard_cut",
        default_transition_ms=250,
        intensity="balanced",
        allowed_effect_categories=(
            "Camera & Motion", "Focus & Emphasis", "Frame Manipulation",
            "Color & Lighting", "Reaction Effects", "Distortion", "Graphic Overlays",
        ),
    ),
    "Gaming Minimal": EditingPresetSpec(
        name="Gaming Minimal",
        id="gaming_minimal",
        description="Clean hard cuts, restrained subtitles, subtle camera accents, gameplay visibility prioritized.",
        subtitle_style="Gaming Minimal",
        subtitles_enabled=True,
        default_transition="hard_cut",
        default_transition_ms=200,
        intensity="subtle",
        allowed_effect_categories=("Camera & Motion", "Color & Lighting"),
    ),
    "Dramatic Montage": EditingPresetSpec(
        name="Dramatic Montage",
        id="dramatic_montage",
        description="Smooth crossfades or fade-through-black, dramatic grayscale/sepia/red rage, restrained motion.",
        subtitle_style="Clean",
        subtitles_enabled=False,
        default_transition="crossfade",
        default_transition_ms=350,
        intensity="balanced",
        allowed_effect_categories=("Camera & Motion", "Color & Lighting", "Reaction Effects", "Frame Manipulation"),
    ),
    "Custom": EditingPresetSpec(
        name="Custom",
        id="custom",
        description="User-configured combination of transitions, visual effects, overlays, sound effects, and subtitles.",
        subtitle_style="Custom",
        subtitles_enabled=False,
        default_transition="hard_cut",
        default_transition_ms=300,
        intensity="balanced",
        allowed_effect_categories=(
            "Camera & Motion", "Focus & Emphasis", "Frame Manipulation",
            "Color & Lighting", "Reaction Effects", "Distortion", "Graphic Overlays",
        ),
    ),
}


# ---------------------------------------------------------------------------
# Editing Plan Event Models
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TransitionEvent:
    id: str
    from_clip_id: str
    to_clip_id: str
    transition_type: str = "hard_cut"
    duration_ms: int = 300
    audio_crossfade: bool = True
    enabled: bool = True
    origin: str = "manual"
    locked: bool = False
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class VisualEffectEvent:
    id: str
    effect_type: str
    clip_id: str | None
    start_ms: int
    duration_ms: int
    scope: str = "clip"  # "clip" | "composition"
    target_layer: str = "gameplay"
    intensity: str = "balanced"
    params: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    origin: str = "manual"
    priority: int = 10
    seed: int = 42
    subtitle_event_id: str | None = None
    locked: bool = False

    @property
    def end_ms(self) -> int:
        return self.start_ms + self.duration_ms


@dataclass(frozen=True)
class OverlayEvent:
    id: str
    asset_id: str
    clip_id: str | None
    start_ms: int
    duration_ms: int
    mode: str = "reaction"  # reaction | corner | center | pip | full_frame | annotation
    scope: str = "clip"  # clip | composition
    asset_offset_ms: int = 0
    x_norm: float = 0.78
    y_norm: float = 0.22
    scale: float = 0.28
    opacity: float = 1.0
    rotation_deg: float = 0.0
    preserve_aspect: bool = True
    border_px: int = 0
    border_color: str = "#FFFFFF"
    include_audio: bool = False
    audio_gain_db: float = -6.0
    entry_fade_ms: int = 80
    exit_fade_ms: int = 80
    target_layer: str = "clip_overlay"
    enabled: bool = True
    origin: str = "manual"
    locked: bool = False
    subtitle_event_id: str | None = None

    @property
    def end_ms(self) -> int:
        return self.start_ms + self.duration_ms


@dataclass(frozen=True)
class AudioEffectEvent:
    id: str
    asset_id: str
    clip_id: str | None
    start_ms: int
    duration_ms: int | None = None  # None = full asset duration
    scope: str = "clip"  # clip | composition
    asset_offset_ms: int = 0
    gain_db: float = -6.0
    fade_in_ms: int = 15
    fade_out_ms: int = 40
    ducking_enabled: bool = False
    ducking_db: float = -8.0
    duck_attack_ms: int = 30
    duck_release_ms: int = 150
    target_track_index: int = 0
    enabled: bool = True
    origin: str = "manual"
    locked: bool = False
    subtitle_event_id: str | None = None


@dataclass
class ManualEditingPlan:
    schema_version: int = EDITING_PLAN_SCHEMA_VERSION
    composition_revision: int = 1
    intensity: str = "balanced"
    default_transition: str = "hard_cut"
    default_transition_ms: int = 300
    apply_transition_to_all: bool = True
    transitions: tuple[TransitionEvent, ...] = ()
    effects: tuple[VisualEffectEvent, ...] = ()
    overlays: tuple[OverlayEvent, ...] = ()
    audio_events: tuple[AudioEffectEvent, ...] = ()
    reduced_flash: bool = False
    seed: int = 42

    def has_visual_processing(self, *, combined: bool = True) -> bool:
        if any(e.enabled for e in self.effects):
            return True
        if any(o.enabled for o in self.overlays):
            return True
        if combined and self.has_overlapping_transitions():
            return True
        return False

    def has_overlapping_transitions(self) -> bool:
        if self.apply_transition_to_all:
            spec = TRANSITION_REGISTRY.get(self.default_transition)
            if spec and spec.overlaps and self.default_transition_ms > 0:
                return True
        for tr in self.transitions:
            if tr.enabled:
                spec = TRANSITION_REGISTRY.get(tr.transition_type)
                if spec and spec.overlaps and tr.duration_ms > 0:
                    return True
        return False

    def has_audio_events(self) -> bool:
        return any(a.enabled for a in self.audio_events) or any(
            o.enabled and o.include_audio for o in self.overlays
        )

    def bump_revision(self) -> None:
        self.composition_revision += 1


class EditingPlanHistory:
    """Bounded undo/redo stack (max 100 snapshots) for Editing Plan edits."""

    def __init__(self, limit: int = 100) -> None:
        self.limit = max(10, int(limit))
        self.undo_stack: list[dict[str, Any]] = []
        self.redo_stack: list[dict[str, Any]] = []

    def push(self, plan: ManualEditingPlan) -> None:
        snap = plan_to_dict(plan)
        if self.undo_stack and self.undo_stack[-1] == snap:
            return
        self.undo_stack.append(snap)
        if len(self.undo_stack) > self.limit:
            del self.undo_stack[:-self.limit]
        self.redo_stack.clear()

    def can_undo(self) -> bool:
        return bool(self.undo_stack)

    def can_redo(self) -> bool:
        return bool(self.redo_stack)

    def undo(self, plan: ManualEditingPlan) -> bool:
        if not self.undo_stack:
            return False
        self.redo_stack.append(plan_to_dict(plan))
        restored = plan_from_dict(self.undo_stack.pop())
        _copy_plan_in_place(plan, restored)
        return True

    def redo(self, plan: ManualEditingPlan) -> bool:
        if not self.redo_stack:
            return False
        self.undo_stack.append(plan_to_dict(plan))
        restored = plan_from_dict(self.redo_stack.pop())
        _copy_plan_in_place(plan, restored)
        return True

    def clear(self) -> None:
        self.undo_stack.clear()
        self.redo_stack.clear()


def _copy_plan_in_place(target: ManualEditingPlan, source: ManualEditingPlan) -> None:
    target.schema_version = source.schema_version
    target.composition_revision = source.composition_revision
    target.intensity = source.intensity
    target.default_transition = source.default_transition
    target.default_transition_ms = source.default_transition_ms
    target.apply_transition_to_all = source.apply_transition_to_all
    target.transitions = source.transitions
    target.effects = source.effects
    target.overlays = source.overlays
    target.audio_events = source.audio_events
    target.reduced_flash = source.reduced_flash
    target.seed = source.seed


# ---------------------------------------------------------------------------
# Composition Builder with Transitions & Subtitle Remapping
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TransitionBoundarySpan:
    index: int
    from_clip_id: str
    to_clip_id: str
    from_clip_name: str
    to_clip_name: str
    transition_type: str
    requested_duration_ms: int
    effective_duration_ms: int
    audio_crossfade: bool
    comp_start_ms: int
    comp_end_ms: int
    event_id: str = ""
    clamped: bool = False


@dataclass(frozen=True)
class ComposedClipSpan:
    index: int
    clip_id: str
    clip_name: str
    source_start_ms: int
    source_end_ms: int
    duration_ms: int
    comp_start_ms: int
    comp_end_ms: int
    incoming_overlap_ms: int
    outgoing_overlap_ms: int


@dataclass(frozen=True)
class CompositionTimeline:
    clips: tuple[ComposedClipSpan, ...]
    boundaries: tuple[TransitionBoundarySpan, ...]
    total_duration_ms: int
    hard_cut_duration_ms: int
    composition_fps: float
    subtitles: tuple[ComposedSubtitleEvent, ...]

    def clip_span(self, clip_id: str) -> ComposedClipSpan | None:
        return next((c for c in self.clips if c.clip_id == clip_id), None)

    def transition_overlaps_ms(self) -> tuple[int, ...]:
        return tuple(b.effective_duration_ms for b in self.boundaries)


def quantize_ms_to_fps(ms: int, fps: float) -> int:
    """Quantize a millisecond duration consistently to composition frame intervals."""
    if ms <= 0 or not fps or not math.isfinite(fps) or fps <= 0:
        return max(0, int(ms))
    frames = max(1, round((ms / 1000.0) * fps))
    return round((frames / fps) * 1000.0)


def resolve_boundary_transition(
    plan: ManualEditingPlan,
    from_clip_id: str,
    to_clip_id: str,
) -> tuple[str, int, bool, str]:
    """Return (transition_type, requested_duration_ms, audio_crossfade, event_id) for an adjacent pair."""
    if not plan.apply_transition_to_all:
        for tr in plan.transitions:
            if tr.from_clip_id == from_clip_id and tr.to_clip_id == to_clip_id:
                if not tr.enabled:
                    return ("hard_cut", 0, False, tr.id)
                return (tr.transition_type, tr.duration_ms, tr.audio_crossfade, tr.id)
    # Default boundary rule
    t_type = plan.default_transition if plan.default_transition in TRANSITION_REGISTRY else "hard_cut"
    spec = TRANSITION_REGISTRY[t_type]
    if not spec.overlaps:
        return ("hard_cut", 0, False, "")
    dur = plan.default_transition_ms if plan.default_transition_ms > 0 else spec.default_duration_ms
    return (t_type, dur, True, "")


def build_composition_timeline(
    project: Any,
    *,
    composition_fps: float | None = None,
    include_subtitles: bool = True,
) -> CompositionTimeline:
    """Compute exact composition clip spans, transition overlaps, total duration, and remapped subtitles.

    Does NOT re-run Whisper when transitions or clip order change.
    """
    clips = project.clips
    plan: ManualEditingPlan = project.editing_plan
    fps = float(composition_fps or (project.source.nominal_fps if project.source and project.source.nominal_fps > 0 else 30.0))
    if not clips:
        return CompositionTimeline((), (), 0, 0, fps, ())

    hard_cut_total = sum(c.duration_ms for c in clips)
    boundaries: list[TransitionBoundarySpan] = []
    overlaps: list[int] = []

    for idx in range(len(clips) - 1):
        left, right = clips[idx], clips[idx + 1]
        t_type, req_ms, audio_xf, ev_id = resolve_boundary_transition(plan, left.id, right.id)
        spec = TRANSITION_REGISTRY.get(t_type, TRANSITION_REGISTRY["hard_cut"])
        if not spec.overlaps or req_ms <= 0:
            eff_ms = 0
        else:
            eff_ms = quantize_ms_to_fps(req_ms, fps)
        overlaps.append(eff_ms)

    # Project clip spans using exact cumulative overlap offsets
    clip_spans: list[ComposedClipSpan] = []
    cursor = 0
    for idx, clip in enumerate(clips):
        inc = overlaps[idx - 1] if idx > 0 else 0
        out = overlaps[idx] if idx < len(overlaps) else 0
        comp_start = max(0, cursor - inc)
        comp_end = comp_start + clip.duration_ms
        clip_spans.append(
            ComposedClipSpan(
                index=idx,
                clip_id=clip.id,
                clip_name=clip.name,
                source_start_ms=clip.start_ms,
                source_end_ms=clip.end_ms,
                duration_ms=clip.duration_ms,
                comp_start_ms=comp_start,
                comp_end_ms=comp_end,
                incoming_overlap_ms=inc,
                outgoing_overlap_ms=out,
            )
        )
        if idx > 0:
            prev_clip = clips[idx - 1]
            t_type, req_ms, audio_xf, ev_id = resolve_boundary_transition(plan, prev_clip.id, clip.id)
            eff_ms = overlaps[idx - 1]
            boundaries.append(
                TransitionBoundarySpan(
                    index=idx - 1,
                    from_clip_id=prev_clip.id,
                    to_clip_id=clip.id,
                    from_clip_name=prev_clip.name,
                    to_clip_name=clip.name,
                    transition_type=t_type if eff_ms > 0 else "hard_cut",
                    requested_duration_ms=req_ms,
                    effective_duration_ms=eff_ms,
                    audio_crossfade=bool(audio_xf and eff_ms > 0),
                    comp_start_ms=comp_start,
                    comp_end_ms=comp_start + eff_ms,
                    event_id=ev_id,
                    clamped=(eff_ms != req_ms and req_ms > 0),
                )
            )
        cursor = comp_end

    total_ms = clip_spans[-1].comp_end_ms if clip_spans else 0
    remapped_subs: tuple[ComposedSubtitleEvent, ...] = ()
    if include_subtitles and hasattr(project, "subtitles") and project.subtitles.events:
        remapped_subs = map_events_to_composition(
            project,
            enabled_only=True,
            transition_overlaps_ms=tuple(overlaps),
        )
    return CompositionTimeline(
        clips=tuple(clip_spans),
        boundaries=tuple(boundaries),
        total_duration_ms=total_ms,
        hard_cut_duration_ms=hard_cut_total,
        composition_fps=fps,
        subtitles=remapped_subs,
    )


# ---------------------------------------------------------------------------
# Central Editing Plan Validator (Section 47)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PlanValidationIssue:
    severity: str  # "error" | "warning" | "info"
    code: str
    message: str
    event_id: str = ""
    clip_id: str = ""


@dataclass(frozen=True)
class PlanValidationReport:
    issues: tuple[PlanValidationIssue, ...] = ()

    @property
    def errors(self) -> tuple[PlanValidationIssue, ...]:
        return tuple(i for i in self.issues if i.severity == "error")

    @property
    def warnings(self) -> tuple[PlanValidationIssue, ...]:
        return tuple(i for i in self.issues if i.severity == "warning")

    @property
    def valid(self) -> bool:
        return not self.errors


def _is_finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _contains_unsafe_string(value: object) -> bool:
    if not isinstance(value, str):
        return False
    lowered = value.lower()
    return any(tok in lowered for tok in ("$(", "`", "&&", "||", ";rm ", ";del ", "system(", "__import__"))


def validate_editing_plan(
    project: Any,
    *,
    asset_library: Any = None,
    capabilities: Any = None,
) -> PlanValidationReport:
    """Centrally validate every transition, visual effect, overlay, audio event, conflict, and budget limit."""
    issues: list[PlanValidationIssue] = []
    plan: ManualEditingPlan = project.editing_plan
    clips_by_id = {c.id: c for c in project.clips}
    available_filters: set[str] | None = set(capabilities.filters) if (capabilities and getattr(capabilities, "filters", None)) else None

    if plan.schema_version != EDITING_PLAN_SCHEMA_VERSION:
        issues.append(PlanValidationIssue("error", "unsupported_schema", f"Unsupported editing plan schema v{plan.schema_version}."))
    if plan.intensity not in INTENSITY_LEVELS:
        issues.append(PlanValidationIssue("error", "invalid_intensity", f"Invalid intensity level '{plan.intensity}'."))
    if plan.default_transition not in TRANSITION_REGISTRY:
        issues.append(PlanValidationIssue("error", "invalid_transition", f"Unknown default transition '{plan.default_transition}'."))

    total_events = len(plan.effects) + len(plan.overlays) + len(plan.audio_events)
    if total_events > EFFECT_BUDGET["max_events_per_project"]:
        issues.append(PlanValidationIssue(
            "error", "budget_exceeded",
            f"Editing plan has {total_events} events, exceeding the {EFFECT_BUDGET['max_events_per_project']} event budget.",
        ))

    # 1. Validate transitions & adjacent clip overlaps (prevent negative duration or 3-way overlaps!)
    timeline = build_composition_timeline(project, include_subtitles=False)
    for b in timeline.boundaries:
        spec = TRANSITION_REGISTRY.get(b.transition_type)
        if spec is None:
            issues.append(PlanValidationIssue("error", "unknown_transition", f"Unknown transition '{b.transition_type}'.", b.event_id))
            continue
        if b.effective_duration_ms > 0:
            if b.requested_duration_ms < spec.min_duration_ms or b.requested_duration_ms > spec.max_duration_ms:
                issues.append(PlanValidationIssue(
                    "error", "invalid_transition_duration",
                    f"{spec.name} between {b.from_clip_name} and {b.to_clip_name} must be {spec.min_duration_ms}–{spec.max_duration_ms} ms.",
                    b.event_id,
                ))
            left_clip = clips_by_id.get(b.from_clip_id)
            right_clip = clips_by_id.get(b.to_clip_id)
            if left_clip and b.effective_duration_ms >= left_clip.duration_ms:
                issues.append(PlanValidationIssue(
                    "error", "transition_exceeds_clip",
                    f"Transition ({b.effective_duration_ms} ms) exceeds {left_clip.name} duration ({left_clip.duration_ms} ms).",
                    b.event_id, left_clip.id,
                ))
            if right_clip and b.effective_duration_ms >= right_clip.duration_ms:
                issues.append(PlanValidationIssue(
                    "error", "transition_exceeds_clip",
                    f"Transition ({b.effective_duration_ms} ms) exceeds {right_clip.name} duration ({right_clip.duration_ms} ms).",
                    b.event_id, right_clip.id,
                ))
            if available_filters is not None:
                missing = [f for f in spec.required_filters if f not in available_filters]
                if missing:
                    issues.append(PlanValidationIssue(
                        "error", "missing_filter_capability",
                        f"Transition '{spec.name}' requires FFmpeg filter(s): {', '.join(missing)}.",
                        b.event_id,
                    ))

    # Check middle clips with BOTH incoming and outgoing overlapping transitions
    for span in timeline.clips:
        if span.incoming_overlap_ms > 0 and span.outgoing_overlap_ms > 0:
            if span.incoming_overlap_ms + span.outgoing_overlap_ms >= span.duration_ms:
                issues.append(PlanValidationIssue(
                    "error", "three_way_transition_overlap",
                    f"{span.clip_name} ({span.duration_ms} ms) is shorter than combined incoming ({span.incoming_overlap_ms} ms) "
                    f"+ outgoing ({span.outgoing_overlap_ms} ms) transitions.",
                    clip_id=span.clip_id,
                ))

    # Flag stale per-boundary transitions whose adjacency no longer exists
    valid_pairs = {(clips[i].id, clips[i + 1].id) for clips in (project.clips,) for i in range(len(clips) - 1)}
    for tr in plan.transitions:
        if tr.enabled and (tr.from_clip_id, tr.to_clip_id) not in valid_pairs:
            issues.append(PlanValidationIssue(
                "warning", "stale_transition_boundary",
                "Saved transition references clips that are no longer adjacent and will be ignored.",
                tr.id,
            ))

    # 2. Validate Visual Effects
    seen_ids: set[str] = set()
    active_by_scope: dict[str, list[VisualEffectEvent]] = {}
    flashes_by_scope: dict[str, list[VisualEffectEvent]] = {}

    for ev in plan.effects:
        if not ev.id or ev.id in seen_ids:
            issues.append(PlanValidationIssue("error", "duplicate_event_id", "Visual effect has missing or duplicate ID.", ev.id))
            continue
        seen_ids.add(ev.id)
        if not ev.enabled:
            continue
        spec = EFFECT_REGISTRY.get(ev.effect_type)
        if spec is None:
            issues.append(PlanValidationIssue("error", "unknown_effect", f"Unsupported visual effect '{ev.effect_type}'.", ev.id))
            continue
        if ev.scope not in {"clip", "composition"}:
            issues.append(PlanValidationIssue("error", "invalid_scope", f"Invalid scope '{ev.scope}'.", ev.id))
            continue
        if ev.target_layer not in spec.supported_layers:
            issues.append(PlanValidationIssue(
                "error", "invalid_layer",
                f"Effect '{spec.name}' does not support layer '{ev.target_layer}'.",
                ev.id,
            ))
        if ev.scope == "clip":
            clip = clips_by_id.get(ev.clip_id or "")
            if clip is None:
                issues.append(PlanValidationIssue("error", "missing_clip", f"Effect '{spec.name}' references a missing clip.", ev.id))
                continue
            limit_ms = clip.duration_ms
        else:
            limit_ms = timeline.total_duration_ms
        if not _is_finite_number(ev.start_ms) or not _is_finite_number(ev.duration_ms):
            issues.append(PlanValidationIssue("error", "non_finite_time", f"Effect '{spec.name}' has non-finite timing.", ev.id))
            continue
        if ev.start_ms < 0 or ev.duration_ms < spec.min_duration_ms or ev.duration_ms > spec.max_duration_ms:
            issues.append(PlanValidationIssue(
                "error", "invalid_duration",
                f"Effect '{spec.name}' duration must be {spec.min_duration_ms}–{spec.max_duration_ms} ms with start >= 0.",
                ev.id, ev.clip_id or "",
            ))
        elif ev.start_ms + ev.duration_ms > limit_ms:
            issues.append(PlanValidationIssue(
                "error", "out_of_bounds",
                f"Effect '{spec.name}' ({ev.start_ms}–{ev.end_ms} ms) exceeds target duration ({limit_ms} ms).",
                ev.id, ev.clip_id or "",
            ))

        # Parameter schema validation
        declared = {p.name: p for p in spec.params}
        for key, val in ev.params.items():
            if key not in declared:
                issues.append(PlanValidationIssue("error", "unknown_param", f"Unknown parameter '{key}' on '{spec.name}'.", ev.id))
                continue
            if _contains_unsafe_string(val):
                issues.append(PlanValidationIssue("error", "unsafe_param", f"Unsafe parameter value for '{key}'.", ev.id))
                continue
            pspec = declared[key]
            if pspec.kind in {"float", "int"}:
                if not _is_finite_number(val):
                    issues.append(PlanValidationIssue("error", "invalid_param_value", f"Parameter '{key}' must be a finite number.", ev.id))
                else:
                    num = float(val)
                    if pspec.minimum is not None and num < pspec.minimum:
                        issues.append(PlanValidationIssue("error", "param_below_min", f"'{key}' ({num}) is below minimum {pspec.minimum}.", ev.id))
                    if pspec.maximum is not None and num > pspec.maximum:
                        issues.append(PlanValidationIssue("error", "param_above_max", f"'{key}' ({num}) exceeds maximum {pspec.maximum}.", ev.id))
            elif pspec.kind == "enum" and str(val) not in pspec.choices:
                issues.append(PlanValidationIssue("error", "invalid_enum", f"'{key}' must be one of {pspec.choices}.", ev.id))
            elif pspec.kind == "bool" and not isinstance(val, bool):
                issues.append(PlanValidationIssue("error", "invalid_bool", f"'{key}' must be boolean.", ev.id))
            elif pspec.kind == "color" and not is_valid_hex_color(str(val)):
                issues.append(PlanValidationIssue("error", "invalid_color", f"'{key}' must be #RRGGBB.", ev.id))

        if available_filters is not None:
            missing = [f for f in spec.required_filters if f not in available_filters]
            if missing:
                issues.append(PlanValidationIssue("error", "missing_filter_capability", f"Effect '{spec.name}' requires FFmpeg filter(s): {', '.join(missing)}.", ev.id))

        scope_key = ev.clip_id or "__composition__"
        active_by_scope.setdefault(scope_key, []).append(ev)
        if ev.effect_type == "flash":
            flashes_by_scope.setdefault(scope_key, []).append(ev)

    # Check concurrent visual effect budget & conflict groups
    for scope_key, items in active_by_scope.items():
        items.sort(key=lambda e: (e.start_ms, e.priority, e.id))
        for i, a in enumerate(items):
            spec_a = EFFECT_REGISTRY.get(a.effect_type)
            concurrent = 1
            for b in items[i + 1:]:
                if b.start_ms >= a.end_ms:
                    break
                concurrent += 1
                spec_b = EFFECT_REGISTRY.get(b.effect_type)
                if spec_a and spec_b and spec_a.conflict_group and spec_a.conflict_group == spec_b.conflict_group:
                    issues.append(PlanValidationIssue(
                        "error", "effect_conflict",
                        f"Overlapping conflicting effects '{spec_a.name}' and '{spec_b.name}' ({spec_a.conflict_group}).",
                        b.id, a.clip_id or "",
                    ))
            if concurrent > EFFECT_BUDGET["max_concurrent_visual_effects"]:
                issues.append(PlanValidationIssue(
                    "error", "concurrent_effect_limit",
                    f"{concurrent} simultaneous visual effects exceed budget ({EFFECT_BUDGET['max_concurrent_visual_effects']}).",
                    a.id, a.clip_id or "",
                ))

    # Flash safety spacing check (prevents rapid strobe patterns!)
    for scope_key, fls in flashes_by_scope.items():
        fls.sort(key=lambda e: e.start_ms)
        for prev, curr in zip(fls, fls[1:]):
            if curr.start_ms - prev.end_ms < EFFECT_BUDGET["min_flash_spacing_ms"]:
                issues.append(PlanValidationIssue(
                    "error", "flash_safety_spacing",
                    f"Consecutive flash effects must be separated by at least {EFFECT_BUDGET['min_flash_spacing_ms']} ms.",
                    curr.id, curr.clip_id or "",
                ))

    # 3. Validate Overlays
    overlays_by_scope: dict[str, list[OverlayEvent]] = {}
    for ov in plan.overlays:
        if not ov.id or ov.id in seen_ids:
            issues.append(PlanValidationIssue("error", "duplicate_event_id", "Overlay event has missing or duplicate ID.", ov.id))
            continue
        seen_ids.add(ov.id)
        if not ov.enabled:
            continue
        if ov.mode not in OVERLAY_MODES:
            issues.append(PlanValidationIssue("error", "invalid_overlay_mode", f"Unsupported overlay mode '{ov.mode}'.", ov.id))
        if ov.target_layer not in OVERLAY_LAYERS:
            issues.append(PlanValidationIssue("error", "invalid_layer", f"Invalid overlay layer '{ov.target_layer}'.", ov.id))
        limit_ms = clips_by_id[ov.clip_id].duration_ms if (ov.scope == "clip" and ov.clip_id in clips_by_id) else (
            timeline.total_duration_ms if ov.scope == "composition" else -1
        )
        if limit_ms < 0:
            issues.append(PlanValidationIssue("error", "missing_clip", "Overlay references a missing clip.", ov.id))
            continue
        if ov.start_ms < 0 or ov.duration_ms < 80 or ov.start_ms + ov.duration_ms > limit_ms:
            issues.append(PlanValidationIssue("error", "out_of_bounds", f"Overlay timing ({ov.start_ms}–{ov.end_ms} ms) outside bounds ({limit_ms} ms).", ov.id))
        if not (_is_finite_number(ov.x_norm) and 0.0 <= ov.x_norm <= 1.0 and _is_finite_number(ov.y_norm) and 0.0 <= ov.y_norm <= 1.0):
            issues.append(PlanValidationIssue("error", "invalid_position", "Overlay normalized x/y must be within [0, 1].", ov.id))
        if not (_is_finite_number(ov.scale) and 0.05 <= ov.scale <= 2.0):
            issues.append(PlanValidationIssue("error", "invalid_scale", "Overlay scale must be within [0.05, 2.0].", ov.id))
        if not (_is_finite_number(ov.opacity) and 0.05 <= ov.opacity <= 1.0):
            issues.append(PlanValidationIssue("error", "invalid_opacity", "Overlay opacity must be within [0.05, 1.0].", ov.id))
        if not is_valid_hex_color(ov.border_color):
            issues.append(PlanValidationIssue("error", "invalid_color", f"Invalid overlay border color '{ov.border_color}'.", ov.id))
        if asset_library is not None:
            asset = asset_library.get(ov.asset_id)
            if asset is None:
                issues.append(PlanValidationIssue("error", "unknown_asset", f"Overlay asset '{ov.asset_id}' is not registered.", ov.id))
            elif asset.kind not in {"image", "video", "graphic"}:
                issues.append(PlanValidationIssue("error", "wrong_asset_type", f"Asset '{asset.name}' is '{asset.kind}', not visual.", ov.id))
            elif not asset.available:
                issues.append(PlanValidationIssue("error", "missing_asset_file", f"Asset file for '{asset.name}' is missing. Relink or remove it.", ov.id))
        overlays_by_scope.setdefault(ov.clip_id or "__composition__", []).append(ov)

    for items in overlays_by_scope.values():
        items.sort(key=lambda o: (o.start_ms, o.id))
        for i, a in enumerate(items):
            concurrent = 1
            for b in items[i + 1:]:
                if b.start_ms >= a.end_ms:
                    break
                concurrent += 1
                if a.mode == "full_frame" and b.mode == "full_frame":
                    issues.append(PlanValidationIssue("error", "full_frame_conflict", "Multiple simultaneous full-frame overlays conflict.", b.id))
            if concurrent > EFFECT_BUDGET["max_concurrent_overlays"]:
                issues.append(PlanValidationIssue("error", "concurrent_overlay_limit", f"{concurrent} concurrent overlays exceed budget.", a.id))

    # 4. Validate Audio / SFX events
    audio_by_scope: dict[str, list[AudioEffectEvent]] = {}
    for ae in plan.audio_events:
        if not ae.id or ae.id in seen_ids:
            issues.append(PlanValidationIssue("error", "duplicate_event_id", "Audio event has missing or duplicate ID.", ae.id))
            continue
        seen_ids.add(ae.id)
        if not ae.enabled:
            continue
        limit_ms = clips_by_id[ae.clip_id].duration_ms if (ae.scope == "clip" and ae.clip_id in clips_by_id) else (
            timeline.total_duration_ms if ae.scope == "composition" else -1
        )
        if limit_ms < 0:
            issues.append(PlanValidationIssue("error", "missing_clip", "Audio event references a missing clip.", ae.id))
            continue
        if ae.start_ms < 0 or ae.start_ms >= limit_ms:
            issues.append(PlanValidationIssue("error", "out_of_bounds", f"Audio event start ({ae.start_ms} ms) outside bounds ({limit_ms} ms).", ae.id))
        if ae.duration_ms is not None and (ae.duration_ms < 40 or ae.duration_ms > 30_000):
            issues.append(PlanValidationIssue("error", "invalid_duration", "Audio event duration must be 40–30000 ms.", ae.id))
        if not (_is_finite_number(ae.gain_db) and -40.0 <= ae.gain_db <= 12.0):
            issues.append(PlanValidationIssue("error", "invalid_gain", "SFX gain must be between -40 and +12 dB.", ae.id))
        if ae.ducking_enabled and not (_is_finite_number(ae.ducking_db) and -24.0 <= ae.ducking_db <= -1.0):
            issues.append(PlanValidationIssue("error", "invalid_ducking", "Ducking reduction must be between -24 and -1 dB.", ae.id))
        if asset_library is not None:
            asset = asset_library.get(ae.asset_id)
            if asset is None:
                issues.append(PlanValidationIssue("error", "unknown_asset", f"Audio asset '{ae.asset_id}' is not registered.", ae.id))
            elif asset.kind != "audio":
                issues.append(PlanValidationIssue("error", "wrong_asset_type", f"Asset '{asset.name}' is '{asset.kind}', not audio.", ae.id))
            elif not asset.available:
                issues.append(PlanValidationIssue("error", "missing_asset_file", f"Audio file for '{asset.name}' is missing. Relink or remove it.", ae.id))
        audio_by_scope.setdefault(ae.clip_id or "__composition__", []).append(ae)

    for items in audio_by_scope.values():
        items.sort(key=lambda a: (a.start_ms, a.id))
        for i, a in enumerate(items):
            a_end = a.start_ms + (a.duration_ms or 1000)
            concurrent = 1
            for b in items[i + 1:]:
                if b.start_ms >= a_end:
                    break
                concurrent += 1
            if concurrent > EFFECT_BUDGET["max_concurrent_audio_events"]:
                issues.append(PlanValidationIssue("warning", "concurrent_audio_limit", f"{concurrent} overlapping SFX events may saturate mix headroom.", a.id))

    return PlanValidationReport(tuple(issues))


# ---------------------------------------------------------------------------
# Editing Plan Mutation & Pruning Helpers
# ---------------------------------------------------------------------------

def create_effect_event(
    effect_type: str,
    clip_id: str | None,
    start_ms: int,
    *,
    duration_ms: int | None = None,
    intensity: str = "balanced",
    scope: str = "clip",
    params: Mapping[str, Any] | None = None,
    origin: str = "manual",
    subtitle_event_id: str | None = None,
    seed: int = 42,
) -> VisualEffectEvent:
    spec = EFFECT_REGISTRY[effect_type]
    merged = spec.default_params()
    lvl = INTENSITY_PRESETS.get(intensity, INTENSITY_PRESETS["balanced"])
    if effect_type == "punch_zoom":
        merged["scale"] = lvl["zoom_scale"]
    elif effect_type == "screen_shake":
        merged["intensity_x"] = lvl["shake_intensity"]
        merged["intensity_y"] = round(lvl["shake_intensity"] * 0.85, 4)
    elif effect_type in {"grayscale", "sepia"}:
        merged["strength"] = lvl["color_strength"]
    elif effect_type == "flash":
        merged["opacity"] = lvl["flash_opacity"]
    elif effect_type == "speed_lines":
        merged["opacity"] = lvl["speed_lines_opacity"]
    if params:
        merged.update(params)
    return VisualEffectEvent(
        id=f"fx_{uuid4().hex[:12]}",
        effect_type=effect_type,
        clip_id=clip_id if scope == "clip" else None,
        start_ms=max(0, int(start_ms)),
        duration_ms=int(duration_ms if duration_ms is not None else spec.default_duration_ms),
        scope=scope,
        target_layer=spec.default_layer,
        intensity=intensity,
        params=merged,
        origin=origin,
        seed=int(seed),
        subtitle_event_id=subtitle_event_id,
    )


def set_boundary_transition(
    plan: ManualEditingPlan,
    from_clip_id: str,
    to_clip_id: str,
    transition_type: str,
    duration_ms: int,
    *,
    audio_crossfade: bool = True,
) -> TransitionEvent:
    plan.apply_transition_to_all = False
    existing = next((t for t in plan.transitions if t.from_clip_id == from_clip_id and t.to_clip_id == to_clip_id), None)
    ev = TransitionEvent(
        id=existing.id if existing else f"tr_{uuid4().hex[:12]}",
        from_clip_id=from_clip_id,
        to_clip_id=to_clip_id,
        transition_type=transition_type,
        duration_ms=0 if transition_type == "hard_cut" else int(duration_ms),
        audio_crossfade=audio_crossfade,
        enabled=(transition_type != "hard_cut"),
    )
    others = [t for t in plan.transitions if not (t.from_clip_id == from_clip_id and t.to_clip_id == to_clip_id)]
    plan.transitions = (*others, ev)
    plan.bump_revision()
    return ev


def prune_stale_plan_events(plan: ManualEditingPlan, clips: Sequence[Any]) -> int:
    """Revalidate clip-scoped events when clips are deleted, trimmed, or reordered.

    Preserves clip-local events on reordered clips; removes events belonging to
    deleted clips or trims/drops events that no longer fit a shortened clip.
    """
    clip_map = {c.id: c for c in clips}
    valid_pairs = {(clips[i].id, clips[i + 1].id) for i in range(len(clips) - 1)}
    removed = 0

    kept_tr = []
    for tr in plan.transitions:
        if (tr.from_clip_id, tr.to_clip_id) in valid_pairs:
            kept_tr.append(tr)
        else:
            removed += 1
    plan.transitions = tuple(kept_tr)

    kept_fx = []
    for ev in plan.effects:
        if ev.scope == "composition":
            kept_fx.append(ev)
            continue
        clip = clip_map.get(ev.clip_id or "")
        if clip is None or ev.start_ms >= clip.duration_ms:
            removed += 1
            continue
        spec = EFFECT_REGISTRY.get(ev.effect_type)
        min_d = spec.min_duration_ms if spec else 80
        clipped_dur = min(ev.duration_ms, clip.duration_ms - ev.start_ms)
        if clipped_dur < min_d:
            removed += 1
            continue
        kept_fx.append(replace(ev, duration_ms=clipped_dur) if clipped_dur != ev.duration_ms else ev)
    plan.effects = tuple(kept_fx)

    kept_ov = []
    for ov in plan.overlays:
        if ov.scope == "composition":
            kept_ov.append(ov)
            continue
        clip = clip_map.get(ov.clip_id or "")
        if clip is None or ov.start_ms >= clip.duration_ms:
            removed += 1
            continue
        clipped_dur = min(ov.duration_ms, clip.duration_ms - ov.start_ms)
        if clipped_dur < 80:
            removed += 1
            continue
        kept_ov.append(replace(ov, duration_ms=clipped_dur) if clipped_dur != ov.duration_ms else ov)
    plan.overlays = tuple(kept_ov)

    kept_au = []
    for ae in plan.audio_events:
        if ae.scope == "composition":
            kept_au.append(ae)
            continue
        clip = clip_map.get(ae.clip_id or "")
        if clip is None or ae.start_ms >= clip.duration_ms:
            removed += 1
            continue
        kept_au.append(ae)
    plan.audio_events = tuple(kept_au)

    if removed:
        plan.bump_revision()
    return removed


# ---------------------------------------------------------------------------
# Serialization (for ManualProject v3 persistence & Queue snapshots)
# ---------------------------------------------------------------------------

def plan_to_dict(plan: ManualEditingPlan) -> dict[str, Any]:
    return {
        "schema_version": plan.schema_version,
        "time_unit": "ms",
        "composition_revision": plan.composition_revision,
        "intensity": plan.intensity,
        "default_transition": plan.default_transition,
        "default_transition_ms": plan.default_transition_ms,
        "apply_transition_to_all": plan.apply_transition_to_all,
        "reduced_flash": plan.reduced_flash,
        "seed": plan.seed,
        "transitions": [
            {
                "id": t.id, "from_clip_id": t.from_clip_id, "to_clip_id": t.to_clip_id,
                "transition_type": t.transition_type, "duration_ms": t.duration_ms,
                "audio_crossfade": t.audio_crossfade, "enabled": t.enabled,
                "origin": t.origin, "locked": t.locked, "params": dict(t.params),
            }
            for t in plan.transitions
        ],
        "effects": [
            {
                "id": e.id, "effect_type": e.effect_type, "clip_id": e.clip_id,
                "start_ms": e.start_ms, "duration_ms": e.duration_ms, "scope": e.scope,
                "target_layer": e.target_layer, "intensity": e.intensity,
                "params": dict(e.params), "enabled": e.enabled, "origin": e.origin,
                "priority": e.priority, "seed": e.seed,
                "subtitle_event_id": e.subtitle_event_id, "locked": e.locked,
            }
            for e in plan.effects
        ],
        "overlays": [
            {
                "id": o.id, "asset_id": o.asset_id, "clip_id": o.clip_id,
                "start_ms": o.start_ms, "duration_ms": o.duration_ms, "mode": o.mode,
                "scope": o.scope, "asset_offset_ms": o.asset_offset_ms,
                "x_norm": o.x_norm, "y_norm": o.y_norm, "scale": o.scale,
                "opacity": o.opacity, "rotation_deg": o.rotation_deg,
                "preserve_aspect": o.preserve_aspect, "border_px": o.border_px,
                "border_color": o.border_color, "include_audio": o.include_audio,
                "audio_gain_db": o.audio_gain_db, "entry_fade_ms": o.entry_fade_ms,
                "exit_fade_ms": o.exit_fade_ms, "target_layer": o.target_layer,
                "enabled": o.enabled, "origin": o.origin, "locked": o.locked,
                "subtitle_event_id": o.subtitle_event_id,
            }
            for o in plan.overlays
        ],
        "audio_events": [
            {
                "id": a.id, "asset_id": a.asset_id, "clip_id": a.clip_id,
                "start_ms": a.start_ms, "duration_ms": a.duration_ms, "scope": a.scope,
                "asset_offset_ms": a.asset_offset_ms, "gain_db": a.gain_db,
                "fade_in_ms": a.fade_in_ms, "fade_out_ms": a.fade_out_ms,
                "ducking_enabled": a.ducking_enabled, "ducking_db": a.ducking_db,
                "duck_attack_ms": a.duck_attack_ms, "duck_release_ms": a.duck_release_ms,
                "target_track_index": a.target_track_index, "enabled": a.enabled,
                "origin": a.origin, "locked": a.locked,
                "subtitle_event_id": a.subtitle_event_id,
            }
            for a in plan.audio_events
        ],
    }


def plan_from_dict(raw: object) -> ManualEditingPlan:
    if raw is None:
        return ManualEditingPlan()
    if not isinstance(raw, dict):
        raise ValueError("Invalid editing plan record.")
    schema = int(raw.get("schema_version", EDITING_PLAN_SCHEMA_VERSION))
    transitions = tuple(
        TransitionEvent(
            id=str(t["id"]),
            from_clip_id=str(t["from_clip_id"]),
            to_clip_id=str(t["to_clip_id"]),
            transition_type=str(t.get("transition_type") or "hard_cut"),
            duration_ms=int(t.get("duration_ms", 300)),
            audio_crossfade=bool(t.get("audio_crossfade", True)),
            enabled=bool(t.get("enabled", True)),
            origin=str(t.get("origin") or "manual"),
            locked=bool(t.get("locked", False)),
            params=dict(t.get("params") or {}),
        )
        for t in (raw.get("transitions") or ())
    )
    effects = tuple(
        VisualEffectEvent(
            id=str(e["id"]),
            effect_type=str(e["effect_type"]),
            clip_id=str(e["clip_id"]) if e.get("clip_id") is not None else None,
            start_ms=int(e["start_ms"]),
            duration_ms=int(e["duration_ms"]),
            scope=str(e.get("scope") or "clip"),
            target_layer=str(e.get("target_layer") or "gameplay"),
            intensity=str(e.get("intensity") or "balanced"),
            params=dict(e.get("params") or {}),
            enabled=bool(e.get("enabled", True)),
            origin=str(e.get("origin") or "manual"),
            priority=int(e.get("priority", 10)),
            seed=int(e.get("seed", 42)),
            subtitle_event_id=str(e["subtitle_event_id"]) if e.get("subtitle_event_id") is not None else None,
            locked=bool(e.get("locked", False)),
        )
        for e in (raw.get("effects") or ())
    )
    overlays = tuple(
        OverlayEvent(
            id=str(o["id"]),
            asset_id=str(o["asset_id"]),
            clip_id=str(o["clip_id"]) if o.get("clip_id") is not None else None,
            start_ms=int(o["start_ms"]),
            duration_ms=int(o["duration_ms"]),
            mode=str(o.get("mode") or "reaction"),
            scope=str(o.get("scope") or "clip"),
            asset_offset_ms=int(o.get("asset_offset_ms", 0)),
            x_norm=float(o.get("x_norm", 0.78)),
            y_norm=float(o.get("y_norm", 0.22)),
            scale=float(o.get("scale", 0.28)),
            opacity=float(o.get("opacity", 1.0)),
            rotation_deg=float(o.get("rotation_deg", 0.0)),
            preserve_aspect=bool(o.get("preserve_aspect", True)),
            border_px=int(o.get("border_px", 0)),
            border_color=str(o.get("border_color") or "#FFFFFF"),
            include_audio=bool(o.get("include_audio", False)),
            audio_gain_db=float(o.get("audio_gain_db", -6.0)),
            entry_fade_ms=int(o.get("entry_fade_ms", 80)),
            exit_fade_ms=int(o.get("exit_fade_ms", 80)),
            target_layer=str(o.get("target_layer") or "clip_overlay"),
            enabled=bool(o.get("enabled", True)),
            origin=str(o.get("origin") or "manual"),
            locked=bool(o.get("locked", False)),
            subtitle_event_id=str(o["subtitle_event_id"]) if o.get("subtitle_event_id") is not None else None,
        )
        for o in (raw.get("overlays") or ())
    )
    audio_events = tuple(
        AudioEffectEvent(
            id=str(a["id"]),
            asset_id=str(a["asset_id"]),
            clip_id=str(a["clip_id"]) if a.get("clip_id") is not None else None,
            start_ms=int(a["start_ms"]),
            duration_ms=int(a["duration_ms"]) if a.get("duration_ms") is not None else None,
            scope=str(a.get("scope") or "clip"),
            asset_offset_ms=int(a.get("asset_offset_ms", 0)),
            gain_db=float(a.get("gain_db", -6.0)),
            fade_in_ms=int(a.get("fade_in_ms", 15)),
            fade_out_ms=int(a.get("fade_out_ms", 40)),
            ducking_enabled=bool(a.get("ducking_enabled", False)),
            ducking_db=float(a.get("ducking_db", -8.0)),
            duck_attack_ms=int(a.get("duck_attack_ms", 30)),
            duck_release_ms=int(a.get("duck_release_ms", 150)),
            target_track_index=int(a.get("target_track_index", 0)),
            enabled=bool(a.get("enabled", True)),
            origin=str(a.get("origin") or "manual"),
            locked=bool(a.get("locked", False)),
            subtitle_event_id=str(a["subtitle_event_id"]) if a.get("subtitle_event_id") is not None else None,
        )
        for a in (raw.get("audio_events") or ())
    )
    return ManualEditingPlan(
        schema_version=schema,
        composition_revision=int(raw.get("composition_revision", 1)),
        intensity=str(raw.get("intensity") or "balanced"),
        default_transition=str(raw.get("default_transition") or "hard_cut"),
        default_transition_ms=int(raw.get("default_transition_ms", 300)),
        apply_transition_to_all=bool(raw.get("apply_transition_to_all", True)),
        transitions=transitions,
        effects=effects,
        overlays=overlays,
        audio_events=audio_events,
        reduced_flash=bool(raw.get("reduced_flash", False)),
        seed=int(raw.get("seed", 42)),
    )


# ---------------------------------------------------------------------------
# Machine-Readable Phase 4 Capability Catalog (Single Source of Truth)
# ---------------------------------------------------------------------------

def export_capability_catalog(
    *,
    asset_library: Any = None,
    capabilities: Any = None,
) -> dict[str, Any]:
    """Generate the machine-readable capability catalog consumed by Phase 4 AI Comedy Director."""
    available_filters = set(capabilities.filters) if (capabilities and getattr(capabilities, "filters", None)) else None

    def _is_available(req: tuple[str, ...]) -> bool:
        return True if available_filters is None else all(f in available_filters for f in req)

    effects_catalog = [
        {
            "id": spec.id,
            "name": spec.name,
            "category": spec.category,
            "description": spec.description,
            "use_cases": list(spec.use_cases),
            "default_duration_ms": spec.default_duration_ms,
            "min_duration_ms": spec.min_duration_ms,
            "max_duration_ms": spec.max_duration_ms,
            "supported_layers": list(spec.supported_layers),
            "default_layer": spec.default_layer,
            "conflict_group": spec.conflict_group,
            "relative_cost": spec.relative_cost,
            "required_filters": list(spec.required_filters),
            "runtime_available": _is_available(spec.required_filters),
            "parameters": [
                {
                    "name": p.name, "type": p.kind, "default": p.default,
                    "min": p.minimum, "max": p.maximum,
                    "choices": list(p.choices) if p.choices else None,
                    "label": p.label,
                }
                for p in spec.params
            ],
        }
        for spec in EFFECT_REGISTRY.values()
    ]

    transitions_catalog = [
        {
            "id": spec.id,
            "name": spec.name,
            "description": spec.description,
            "overlaps": spec.overlaps,
            "default_duration_ms": spec.default_duration_ms,
            "min_duration_ms": spec.min_duration_ms,
            "max_duration_ms": spec.max_duration_ms,
            "audio_behavior": spec.audio_behavior,
            "lossless_compatible": spec.lossless_compatible,
            "flash_sensitive": spec.flash_sensitive,
            "required_filters": list(spec.required_filters),
            "runtime_available": _is_available(spec.required_filters),
        }
        for spec in TRANSITION_REGISTRY.values()
    ]

    assets_catalog: list[dict[str, Any]] = []
    if asset_library is not None:
        for asset in asset_library.list_assets(available_only=True):
            assets_catalog.append({
                "id": asset.id,
                "type": asset.kind,
                "name": asset.name,
                "category": asset.category,
                "tags": list(asset.tags),
                "duration_ms": asset.duration_ms,
                "width": asset.width,
                "height": asset.height,
                "origin": asset.origin,
                "license": asset.license,
                "available": asset.available,
            })

    return {
        "catalog_version": 1,
        "editing_plan_schema_version": EDITING_PLAN_SCHEMA_VERSION,
        "time_unit": "ms",
        "budget": dict(EFFECT_BUDGET),
        "intensity_levels": INTENSITY_PRESETS,
        "presets": {
            spec.id: {
                "name": spec.name,
                "description": spec.description,
                "subtitle_style": spec.subtitle_style,
                "default_transition": spec.default_transition,
                "default_transition_ms": spec.default_transition_ms,
                "intensity": spec.intensity,
                "allowed_effect_categories": list(spec.allowed_effect_categories),
            }
            for spec in EDITING_PRESET_CATALOG.values()
        },
        "transitions": transitions_catalog,
        "effects": effects_catalog,
        "overlay_modes": list(OVERLAY_MODES),
        "overlay_layers": list(OVERLAY_LAYERS),
        "assets": assets_catalog,
    }
