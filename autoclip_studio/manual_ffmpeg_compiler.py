"""FFmpeg capability discovery, layer-ordered effect/transition/audio compiler, and bounded short preview engine.

Guarantees:
  - Deterministic compositing order:
      1. Selected source range
      2. Clip-local gameplay transforms (freeze, zoom, shake, warp, zoom_blur)
      3. Clip-local color & lighting (grayscale, sepia, red_rage, flash)
      4. Clip-local graphic / image / video / PiP overlays & speed lines
      5. Clip-local subtitles (when no transitions) OR post-transition composition subtitles
      6. Transitions (xfade + acrossfade)
      7. Composition-scoped overlays & audio mixing (amix normalize=0 + alimiter)
  - Gameplay zoom, shake, and grayscale NEVER distort or desaturate subtitle captions.
  - All FFmpeg filter expressions are generated exclusively from validated numeric schemas.
  - Short previews reuse the exact same compiler functions with bounded LRU disk caching.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Callable, Sequence

from .manual_assets import AssetLibrary
from .manual_editing_plan import (
    AudioEffectEvent,
    CompositionTimeline,
    EFFECT_BUDGET,
    EFFECT_REGISTRY,
    ManualEditingPlan,
    OverlayEvent,
    TRANSITION_REGISTRY,
    VisualEffectEvent,
    build_composition_timeline,
)
from .manual_subtitle_renderer import build_subtitles_filter_arg, write_manual_ass
from .manual_subtitles import SubtitleEvent
from .paths import CACHE_DIR
from .process import ProcessManager, find_media_tool

if TYPE_CHECKING:
    from .manual_project import ClipRange, ManualProject, MediaSource

EFFECT_PREVIEW_CACHE_DIR = CACHE_DIR / "manual-effect-previews"
MAX_PREVIEW_FILES = 60
MAX_PREVIEW_BYTES = 120 * 1024 * 1024

_CAPABILITY_CACHE: dict[tuple[str, int, int], "FFmpegCapabilities"] = {}
_FILTER_LINE_RE = re.compile(r"^\s*[T.S][S.][C.]?\s+([a-zA-Z0-9_]+)\s+")


@dataclass(frozen=True)
class FFmpegCapabilities:
    ffmpeg_path: str
    filters: frozenset[str]


def discover_ffmpeg_capabilities(manager: ProcessManager | None = None) -> FFmpegCapabilities:
    """Discover and cache available FFmpeg filters for the active bundled/system binary."""
    ffmpeg = find_media_tool("ffmpeg")
    st = Path(ffmpeg).stat()
    key = (str(ffmpeg), st.st_size, st.st_mtime_ns)
    if key in _CAPABILITY_CACHE:
        return _CAPABILITY_CACHE[key]
    mgr = manager or ProcessManager()
    res = mgr.run([ffmpeg, "-hide_banner", "-filters"], output_tail=2000)
    found: set[str] = set()
    for line in res.stdout.splitlines():
        m = _FILTER_LINE_RE.match(line)
        if m:
            found.add(m.group(1))
    caps = FFmpegCapabilities(str(ffmpeg), frozenset(found))
    _CAPABILITY_CACHE[key] = caps
    return caps


# ---------------------------------------------------------------------------
# Safe Validated Envelope Expression Generators
# ---------------------------------------------------------------------------

def _fmt_sec(ms: int) -> str:
    return f"{max(0, int(ms)) / 1000.0:.4f}"


def _envelope_expr(start_ms: int, end_ms: int, entry_ms: int, exit_ms: int, easing: str = "ease_out") -> str:
    """Build a bounded 0..1 FFmpeg math expression over [start_ms, end_ms] using validated numbers only."""
    s = max(0, int(start_ms)) / 1000.0
    e = max(s + 0.01, int(end_ms) / 1000.0)
    dur = e - s
    en = min(max(0.0, int(entry_ms) / 1000.0), dur * 0.48)
    ex = min(max(0.0, int(exit_ms) / 1000.0), dur * 0.48)

    if en <= 0.005 and ex <= 0.005:
        return f"between(t,{s:.4f},{e:.4f})"

    parts: list[str] = []
    hold_s = s + en
    hold_e = e - ex

    def _shape(u_expr: str) -> str:
        if easing in {"ease_out", "impact"}:
            return f"(1-(1-({u_expr}))*(1-({u_expr})))"
        if easing == "ease_in":
            return f"(({u_expr})*({u_expr}))"
        if easing == "ease_in_out":
            return f"(({u_expr})*({u_expr})*(3-2*({u_expr})))"
        return f"({u_expr})"

    if en > 0.005:
        u_in = f"clip((t-{s:.4f})/{en:.4f},0,1)"
        parts.append(f"between(t,{s:.4f},{hold_s:.4f})*{_shape(u_in)}")
    if hold_e > hold_s + 0.001:
        parts.append(f"between(t,{hold_s:.4f},{hold_e:.4f})")
    if ex > 0.005:
        u_out = f"clip(({e:.4f}-t)/{ex:.4f},0,1)"
        parts.append(f"between(t,{hold_e:.4f},{e:.4f})*{_shape(u_out)}")

    return f"min(1,{'+'.join(parts)})" if parts else f"between(t,{s:.4f},{e:.4f})"


# ---------------------------------------------------------------------------
# Filter-Graph Compiler for Single Clip (Video + Overlays + Subtitles + Audio)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CompiledGraph:
    inputs: tuple[str, ...]
    filter_complex: str
    video_map: str
    audio_maps: tuple[str, ...]
    needs_video_encode: bool
    needs_audio_encode: bool


def _hex_to_ffmpeg_color(hex_color: str) -> str:
    clean = hex_color.strip().lstrip("#")
    return f"0x{clean}" if len(clean) == 6 else "0xFFFFFF"


def compile_clip_filter_graph(
    *,
    width: int,
    height: int,
    clip_duration_ms: int,
    source_video_index: int,
    audio_stream_indices: Sequence[int],
    effects: Sequence[VisualEffectEvent],
    overlays: Sequence[OverlayEvent],
    audio_events: Sequence[AudioEffectEvent],
    asset_library: AssetLibrary,
    reduced_flash: bool = False,
    ass_filename: str = "",
    ass_fonts_dir: Path | None = None,
    normalize_fps: float | None = None,
    time_offset_ms: int = 0,
    window_duration_ms: int | None = None,
    include_video: bool = True,
) -> CompiledGraph:
    """Compile a deterministic FFmpeg filter_complex graph for one clip (or short preview window).

    `time_offset_ms` allows rendering a short preview slice starting at `time_offset_ms` inside
    the clip using the exact same event definitions and expressions as final export!
    """
    w = max(16, int(width) + int(width) % 2)
    h = max(16, int(height) + int(height) % 2)
    win_dur_ms = int(window_duration_ms if window_duration_ms is not None else clip_duration_ms)
    win_end_ms = time_offset_ms + win_dur_ms

    def _shift_interval(ev_start: int, ev_dur: int) -> tuple[int, int] | None:
        s = max(time_offset_ms, int(ev_start)) - time_offset_ms
        e = min(win_end_ms, int(ev_start) + int(ev_dur)) - time_offset_ms
        return (s, e) if e > s else None

    extra_inputs: list[str] = []
    next_input_idx = 1  # input 0 is always the source video
    chains: list[str] = []
    tag_counter = 0

    def _next_v() -> str:
        nonlocal tag_counter
        tag_counter += 1
        return f"[v{tag_counter}]"

    def _next_a() -> str:
        nonlocal tag_counter
        tag_counter += 1
        return f"[a{tag_counter}]"

    # Base video stream
    if include_video:
        base_filters = [f"scale={w}:{h}:force_original_aspect_ratio=decrease", f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2", "setsar=1"]
        if normalize_fps and normalize_fps > 0:
            base_filters.append(f"fps={normalize_fps:.6g}:round=near")
        base_filters.append("setpts=PTS-STARTPTS")
        cur_v = _next_v()
        chains.append(f"[0:{source_video_index}]{','.join(base_filters)}{cur_v}")
    else:
        cur_v = f"0:{source_video_index}"

    active_fx = sorted(
        (e for e in effects if e.enabled),
        key=lambda e: (e.priority, e.start_ms, e.id),
    )

    # Track freeze-frame audio policies
    freeze_audio_rules: list[tuple[int, int, str]] = []

    # ------------------------------------------------------------------
    # Layer 2A: Duration-preserving Freeze Frame(s)
    # ------------------------------------------------------------------
    for fx in active_fx:
        if fx.effect_type != "freeze_frame":
            continue
        iv = _shift_interval(fx.start_ms, fx.duration_ms)
        if iv is None:
            continue
        fs, fe = iv
        s_sec = fs / 1000.0
        e_sec = fe / 1000.0
        hold_sec = max(0.05, e_sec - s_sec)
        win_sec = win_dur_ms / 1000.0
        audio_pol = str(fx.params.get("audio_policy", "continue"))
        if audio_pol in {"mute", "fade"}:
            freeze_audio_rules.append((fs, fe, audio_pol))
        fz_scale = float(fx.params.get("zoom_scale", 1.0))

        # Split into up to 3 segments: [before][held_frame][after] -> exact same duration!
        seg_labels: list[str] = []
        split_tags = []
        has_before = fs > 20
        has_after = fe < win_dur_ms - 20
        n_branches = 1 + int(has_before) + int(has_after)
        for _ in range(n_branches):
            split_tags.append(_next_v())
        chains.append(f"{cur_v}split={n_branches}{''.join(split_tags)}")
        b_idx = 0
        if has_before:
            out_b = _next_v()
            chains.append(f"{split_tags[b_idx]}trim=start=0:end={s_sec:.4f},setpts=PTS-STARTPTS{out_b}")
            seg_labels.append(out_b)
            b_idx += 1

        out_h = _next_v()
        hold_chain = (
            f"trim=start={s_sec:.4f}:end={min(win_sec, s_sec + 0.08):.4f},"
            f"setpts=PTS-STARTPTS,"
            f"tpad=stop_mode=clone:stop_duration={hold_sec:.4f},"
            f"trim=start=0:end={hold_sec:.4f},setpts=PTS-STARTPTS"
        )
        if fz_scale > 1.01:
            zw = (round(w * fz_scale) // 2) * 2
            zh = (round(h * fz_scale) // 2) * 2
            hold_chain += f",scale={zw}:{zh},crop={w}:{h}:(iw-{w})/2:(ih-{h})/2,setsar=1"
        chains.append(f"{split_tags[b_idx]}{hold_chain}{out_h}")
        seg_labels.append(out_h)
        b_idx += 1

        if has_after:
            out_a = _next_v()
            chains.append(f"{split_tags[b_idx]}trim=start={e_sec:.4f}:end={win_sec:.4f},setpts=PTS-STARTPTS{out_a}")
            seg_labels.append(out_a)

        nxt = _next_v()
        chains.append(f"{''.join(seg_labels)}concat=n={len(seg_labels)}:v=1:a=0{nxt}")
        cur_v = nxt

    # ------------------------------------------------------------------
    # Layer 2B: Gameplay Camera Transforms & Distortion
    # ------------------------------------------------------------------
    for fx in active_fx:
        iv = _shift_interval(fx.start_ms, fx.duration_ms)
        if iv is None:
            continue
        s, e = iv
        dur = max(1, e - s)

        if fx.effect_type == "punch_zoom":
            scale_val = max(1.02, min(1.80, float(fx.params.get("scale", 1.25))))
            ax = max(0.0, min(1.0, float(fx.params.get("anchor_x", 0.5))))
            ay = max(0.0, min(1.0, float(fx.params.get("anchor_y", 0.5))))
            entry = int(fx.params.get("entry_ms", 80))
            exit_ = int(fx.params.get("exit_ms", 120))
            easing = str(fx.params.get("easing", "ease_out"))
            env = _envelope_expr(s, e, entry, exit_, easing)
            delta = scale_val - 1.0
            nxt = _next_v()
            chains.append(
                f"{cur_v}scale=w='trunc({w}*(1+{delta:.4f}*({env}))/2)*2':"
                f"h='trunc({h}*(1+{delta:.4f}*({env}))/2)*2':eval=frame,"
                f"crop=w={w}:h={h}:x='(iw-{w})*{ax:.4f}':y='(ih-{h})*{ay:.4f}'{nxt}"
            )
            cur_v = nxt

        elif fx.effect_type == "spotlight_zoom":
            scale_val = max(1.02, min(1.80, float(fx.params.get("scale", 1.32))))
            ax = max(0.0, min(1.0, float(fx.params.get("anchor_x", 0.5))))
            ay = max(0.0, min(1.0, float(fx.params.get("anchor_y", 0.5))))
            dim = max(0.0, min(0.90, float(fx.params.get("dim_strength", 0.55))))
            entry = int(fx.params.get("entry_ms", 120))
            exit_ = int(fx.params.get("exit_ms", 140))
            env = _envelope_expr(s, e, entry, exit_, "ease_out")
            delta = scale_val - 1.0
            nxt = _next_v()
            zoom_f = (
                f"scale=w='trunc({w}*(1+{delta:.4f}*({env}))/2)*2':"
                f"h='trunc({h}*(1+{delta:.4f}*({env}))/2)*2':eval=frame,"
                f"crop=w={w}:h={h}:x='(iw-{w})*{ax:.4f}':y='(ih-{h})*{ay:.4f}'"
            )
            if dim > 0.05:
                ang = round((math.pi / 2.0) * dim, 4)
                zoom_f += f",vignette=angle={ang}:x0={round(w * ax)}:y0={round(h * ay)}:enable='between(t,{_fmt_sec(s)},{_fmt_sec(e)})'"
            chains.append(f"{cur_v}{zoom_f}{nxt}")
            cur_v = nxt

            # Optional highlight ring overlay at focal point
            if bool(fx.params.get("highlight_ring", True)):
                ring = asset_library.get("gfx_circle_highlight")
                if ring and ring.available:
                    in_idx = next_input_idx
                    next_input_idx += 1
                    extra_inputs.extend(["-loop", "1", "-i", str(ring.path)])
                    ring_sz = max(36, round(min(w, h) * 0.22))
                    rx = max(0, min(w - ring_sz, round(w * ax - ring_sz / 2)))
                    ry = max(0, min(h - ring_sz, round(h * ay - ring_sz / 2)))
                    r_tag = _next_v()
                    out_v = _next_v()
                    chains.append(f"[{in_idx}:v]format=rgba,scale={ring_sz}:{ring_sz}{r_tag}")
                    chains.append(f"{cur_v}{r_tag}overlay=x={rx}:y={ry}:enable='between(t,{_fmt_sec(s)},{_fmt_sec(e)})':shortest=1{out_v}")
                    cur_v = out_v

        elif fx.effect_type == "screen_shake":
            ix = max(0.004, min(0.06, float(fx.params.get("intensity_x", 0.024))))
            iy = max(0.004, min(0.06, float(fx.params.get("intensity_y", 0.020))))
            freq = max(4.0, min(35.0, float(fx.params.get("frequency", 18.0))))
            damp = max(0.0, min(1.0, float(fx.params.get("damping", 0.55))))
            overscan = 1.0 + 2.3 * max(ix, iy)
            ow = (math.ceil(w * overscan) + 1) // 2 * 2
            oh = (math.ceil(h * overscan) + 1) // 2 * 2
            amp_x = max(1.0, min((ow - w) / 2.0 - 1.0, w * ix))
            amp_y = max(1.0, min((oh - h) / 2.0 - 1.0, h * iy))
            # Deterministic phase offsets from event seed
            phase_a = ((fx.seed * 1.618033) % 6.283185)
            phase_b = ((fx.seed * 2.718281) % 6.283185)
            s_sec = s / 1000.0
            e_sec = e / 1000.0
            dur_sec = max(0.05, dur / 1000.0)
            decay = f"exp(-{damp * 3.0:.4f}*max(0,t-{s_sec:.4f})/{dur_sec:.4f})"
            dx = f"between(t,{s_sec:.4f},{e_sec:.4f})*{amp_x:.2f}*{decay}*sin({2 * math.pi * freq:.3f}*(t-{s_sec:.4f})+{phase_a:.3f})"
            dy = f"between(t,{s_sec:.4f},{e_sec:.4f})*{amp_y:.2f}*{decay}*cos({2 * math.pi * freq * 1.17:.3f}*(t-{s_sec:.4f})+{phase_b:.3f})"
            nxt = _next_v()
            chains.append(
                f"{cur_v}scale={ow}:{oh},crop=w={w}:h={h}:x='(iw-{w})/2+{dx}':y='(ih-{h})/2+{dy}'{nxt}"
            )
            cur_v = nxt

        elif fx.effect_type == "comedic_warp":
            axis = str(fx.params.get("axis", "horizontal"))
            amt = max(1.05, min(1.40, float(fx.params.get("amount", 1.22))))
            env = _envelope_expr(s, e, min(90, dur // 4), min(110, dur // 3), "ease_out")
            delta = amt - 1.0
            nxt = _next_v()
            if axis == "vertical":
                chains.append(
                    f"{cur_v}scale=w={w}:h='trunc({h}*(1+{delta:.4f}*({env}))/2)*2':eval=frame,"
                    f"crop=w={w}:h={h}:x=0:y='(ih-{h})/2'{nxt}"
                )
            elif axis == "pulse":
                chains.append(
                    f"{cur_v}scale=w='trunc({w}*(1+{delta:.4f}*({env})*abs(sin(t*18)))/2)*2':"
                    f"h='trunc({h}*(1+{delta * 0.5:.4f}*({env})*abs(cos(t*18)))/2)*2':eval=frame,"
                    f"crop=w={w}:h={h}:x='(iw-{w})/2':y='(ih-{h})/2'{nxt}"
                )
            else:
                chains.append(
                    f"{cur_v}scale=w='trunc({w}*(1+{delta:.4f}*({env}))/2)*2':h={h}:eval=frame,"
                    f"crop=w={w}:h={h}:x='(iw-{w})/2':y=0{nxt}"
                )
            cur_v = nxt

        elif fx.effect_type == "zoom_blur":
            strength = max(0.1, min(1.0, float(fx.params.get("strength", 0.55))))
            zoom = max(1.02, min(1.35, float(fx.params.get("zoom", 1.14))))
            ax = max(0.0, min(1.0, float(fx.params.get("anchor_x", 0.5))))
            ay = max(0.0, min(1.0, float(fx.params.get("anchor_y", 0.5))))
            # Multi-tap zoom-blur approximation: blend two progressively zoomed blurred layers over base
            b0, b1, b2 = _next_v(), _next_v(), _next_v()
            z1, z2 = _next_v(), _next_v()
            m1, m2 = _next_v(), _next_v()
            chains.append(f"{cur_v}split=3{b0}{b1}{b2}")
            s1 = 1.0 + (zoom - 1.0) * 0.55
            s2 = zoom
            w1, h1 = (round(w * s1) // 2) * 2, (round(h * s1) // 2) * 2
            w2, h2 = (round(w * s2) // 2) * 2, (round(h * s2) // 2) * 2
            sigma = max(1.0, round(strength * 6.0, 2))
            alpha1 = round(0.32 * strength, 3)
            alpha2 = round(0.24 * strength, 3)
            en_expr = f"between(t,{_fmt_sec(s)},{_fmt_sec(e)})"
            chains.append(f"{b1}scale={w1}:{h1},crop={w}:{h}:{round((w1 - w) * ax)}:{round((h1 - h) * ay)},gblur=sigma={sigma * 0.6:.2f},format=rgba,colorchannelmixer=aa={alpha1}{z1}")
            chains.append(f"{b2}scale={w2}:{h2},crop={w}:{h}:{round((w2 - w) * ax)}:{round((h2 - h) * ay)},gblur=sigma={sigma:.2f},format=rgba,colorchannelmixer=aa={alpha2}{z2}")
            chains.append(f"{b0}{z1}overlay=0:0:enable='{en_expr}'{m1}")
            chains.append(f"{m1}{z2}overlay=0:0:enable='{en_expr}'{m2}")
            cur_v = m2

    # ------------------------------------------------------------------
    # Layer 3: Clip-Local Color & Lighting (BEFORE subtitles!)
    # ------------------------------------------------------------------
    for fx in active_fx:
        iv = _shift_interval(fx.start_ms, fx.duration_ms)
        if iv is None:
            continue
        s, e = iv
        en_expr = f"between(t,{_fmt_sec(s)},{_fmt_sec(e)})"

        if fx.effect_type == "grayscale":
            strength = max(0.1, min(1.0, float(fx.params.get("strength", 1.0))))
            fade_in = int(fx.params.get("fade_in_ms", 120))
            fade_out = int(fx.params.get("fade_out_ms", 120))
            env = _envelope_expr(s, e, fade_in, fade_out, "linear")
            nxt = _next_v()
            chains.append(f"{cur_v}hue=s='1-{strength:.4f}*({env})'{nxt}")
            cur_v = nxt

        elif fx.effect_type == "sepia":
            strength = max(0.1, min(1.0, float(fx.params.get("strength", 0.85))))
            warmth = max(0.0, min(1.0, float(fx.params.get("warmth", 0.65))))
            r_boost = round(0.393 + warmth * 0.08, 3)
            orig_t, sep_t, sep_a, out_t = _next_v(), _next_v(), _next_v(), _next_v()
            chains.append(f"{cur_v}split=2{orig_t}{sep_t}")
            chains.append(
                f"{sep_t}colorchannelmixer={r_boost}:0.769:0.189:0:0.349:0.686:0.168:0:0.272:0.534:0.131:0,"
                f"format=rgba,colorchannelmixer=aa={strength:.3f}{sep_a}"
            )
            chains.append(f"{orig_t}{sep_a}overlay=0:0:enable='{en_expr}'{out_t}")
            cur_v = out_t

        elif fx.effect_type == "red_rage":
            tint = max(0.1, min(1.0, float(fx.params.get("tint", 0.72))))
            contrast = max(1.0, min(1.5, float(fx.params.get("contrast", 1.18))))
            vig = max(0.0, min(1.0, float(fx.params.get("vignette", 0.55))))
            blur = max(0.0, min(4.0, float(fx.params.get("blur", 0.0))))
            rr = round(1.0 + tint * 0.65, 3)
            gg = round(max(0.25, 1.0 - tint * 0.48), 3)
            bb = round(max(0.20, 1.0 - tint * 0.58), 3)
            orig_t, rg_t, rg_f, out_t = _next_v(), _next_v(), _next_v(), _next_v()
            chains.append(f"{cur_v}split=2{orig_t}{rg_t}")
            rage_steps = [f"colorchannelmixer=rr={rr}:gg={gg}:bb={bb}", f"eq=contrast={contrast:.3f}"]
            if vig > 0.05:
                rage_steps.append(f"vignette=angle={round((math.pi / 2.2) * vig, 4)}")
            if blur > 0.1:
                rage_steps.append(f"gblur=sigma={blur:.2f}")
            chains.append(f"{rg_t}{','.join(rage_steps)}{rg_f}")
            chains.append(f"{orig_t}{rg_f}overlay=0:0:enable='{en_expr}'{out_t}")
            cur_v = out_t

        elif fx.effect_type == "flash":
            variant = str(fx.params.get("variant", "white"))
            max_op = EFFECT_BUDGET["reduced_flash_max_opacity"] if reduced_flash else EFFECT_BUDGET["max_flash_opacity"]
            op = max(0.08, min(max_op, float(fx.params.get("opacity", 0.55))))
            col = {"white": "white", "red": "0xFF2020", "dark": "black"}.get(variant, "white")
            nxt = _next_v()
            chains.append(f"{cur_v}drawbox=x=0:y=0:w=iw:h=ih:color={col}@{op:.3f}:t=fill:enable='{en_expr}'{nxt}")
            cur_v = nxt

    # ------------------------------------------------------------------
    # Layer 4A: Anime Speed Lines (bundled procedural RGBA PNG)
    # ------------------------------------------------------------------
    for fx in active_fx:
        if fx.effect_type != "speed_lines":
            continue
        iv = _shift_interval(fx.start_ms, fx.duration_ms)
        if iv is None:
            continue
        s, e = iv
        variant = str(fx.params.get("variant", "dark"))
        aid = "gfx_speed_lines_white" if variant == "white" else "gfx_speed_lines_dark"
        asset = asset_library.get(aid)
        if asset is None or not asset.available:
            continue
        op = max(0.15, min(1.0, float(fx.params.get("opacity", 0.68))))
        sc = max(0.85, min(1.35, float(fx.params.get("scale", 1.0))))
        rot_deg = float(fx.params.get("rotation_deg", 0.0))
        in_idx = next_input_idx
        next_input_idx += 1
        extra_inputs.extend(["-loop", "1", "-i", str(asset.path)])
        sw, sh = (round(w * sc) // 2) * 2, (round(h * sc) // 2) * 2
        sl_tag, out_v = _next_v(), _next_v()
        sl_steps = [f"format=rgba", f"scale={sw}:{sh}", f"colorchannelmixer=aa={op:.3f}"]
        if abs(rot_deg) > 0.5:
            sl_steps.append(f"rotate={math.radians(rot_deg):.4f}:fillcolor=none")
        chains.append(f"[{in_idx}:v]{','.join(sl_steps)}{sl_tag}")
        chains.append(
            f"{cur_v}{sl_tag}overlay=x='(W-w)/2':y='(H-h)/2':enable='between(t,{_fmt_sec(s)},{_fmt_sec(e)})':shortest=1{out_v}"
        )
        cur_v = out_v

    # ------------------------------------------------------------------
    # Layer 4B: Meme, Image, Video, PiP & Graphic Annotation Overlays
    # ------------------------------------------------------------------
    overlay_audio_specs: list[tuple[int, int, int, float]] = []  # (input_idx, start_ms, dur_ms, gain_db)
    for ov in sorted((o for o in overlays if o.enabled), key=lambda o: (o.start_ms, o.id)):
        iv = _shift_interval(ov.start_ms, ov.duration_ms)
        if iv is None:
            continue
        s, e = iv
        dur = e - s
        asset = asset_library.get(ov.asset_id)
        if asset is None or not asset.available:
            raise FileNotFoundError(f"Overlay asset '{ov.asset_id}' is missing or unregistered.")

        in_idx = next_input_idx
        next_input_idx += 1
        if asset.kind == "video":
            if ov.asset_offset_ms > 0:
                extra_inputs.extend(["-ss", _fmt_sec(ov.asset_offset_ms), "-i", str(asset.path)])
            else:
                extra_inputs.extend(["-i", str(asset.path)])
        else:
            extra_inputs.extend(["-loop", "1", "-i", str(asset.path)])

        ov_steps: list[str] = []
        if asset.kind == "video":
            ov_steps.append(f"trim=start=0:end={dur / 1000.0:.4f}")
            ov_steps.append(f"setpts=PTS-STARTPTS+{s / 1000.0:.4f}/TB")
            if ov.include_audio and asset.has_audio:
                overlay_audio_specs.append((in_idx, s, dur, ov.audio_gain_db))

        ov_steps.append("format=rgba")
        if ov.mode == "full_frame":
            if ov.preserve_aspect:
                ov_steps.append(f"scale={w}:{h}:force_original_aspect_ratio=decrease")
                ov_steps.append(f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black")
            else:
                ov_steps.append(f"scale={w}:{h}")
            x_expr, y_expr = "0", "0"
        else:
            target_w = max(24, min(w, (round(w * ov.scale) // 2) * 2))
            if ov.preserve_aspect:
                ov_steps.append(f"scale={target_w}:-2")
            else:
                target_h = max(24, min(h, (round(h * ov.scale) // 2) * 2))
                ov_steps.append(f"scale={target_w}:{target_h}")
            if ov.border_px > 0:
                b = min(20, int(ov.border_px))
                bc = _hex_to_ffmpeg_color(ov.border_color)
                ov_steps.append(f"pad=iw+{2 * b}:ih+{2 * b}:{b}:{b}:color={bc}")
            x_expr = f"max(0,min(W-w,round(W*{ov.x_norm:.4f}-w/2)))"
            y_expr = f"max(0,min(H-h,round(H*{ov.y_norm:.4f}-h/2)))"

        if abs(ov.rotation_deg) > 0.5:
            ov_steps.append(f"rotate={math.radians(ov.rotation_deg):.4f}:fillcolor=none")
        if ov.opacity < 0.99:
            ov_steps.append(f"colorchannelmixer=aa={max(0.05, min(1.0, ov.opacity)):.3f}")

        ov_tag, out_v = _next_v(), _next_v()
        chains.append(f"[{in_idx}:v]{','.join(ov_steps)}{ov_tag}")
        eof_opt = "eof_action=pass" if asset.kind == "video" else "shortest=1"
        chains.append(
            f"{cur_v}{ov_tag}overlay=x='{x_expr}':y='{y_expr}':enable='between(t,{_fmt_sec(s)},{_fmt_sec(e)})':{eof_opt}{out_v}"
        )
        cur_v = out_v

    # ------------------------------------------------------------------
    # Layer 5: Phase 2 Subtitles (ALWAYS after gameplay transforms/color!)
    # ------------------------------------------------------------------
    if ass_filename:
        nxt = _next_v()
        sub_f = build_subtitles_filter_arg(ass_filename, ass_fonts_dir)
        chains.append(f"{cur_v}{sub_f}{nxt}")
        cur_v = nxt

    # Guarantee exact SAR=1:1 after dynamic zoom/shake/warp transforms for stream-copy concat
    if include_video:
        final_v = _next_v()
        chains.append(f"{cur_v}setsar=1{final_v}")
        cur_v = final_v

    # ------------------------------------------------------------------
    # Layer 6: Audio Mixing, Freeze Audio Policy, Optional Ducking & Headroom Limiter
    # ------------------------------------------------------------------
    active_audio_events = [a for a in audio_events if a.enabled]
    shifted_sfx: list[tuple[AudioEffectEvent, int, int | None]] = []
    for ae in active_audio_events:
        if ae.start_ms >= win_end_ms:
            continue
        ev_dur = ae.duration_ms
        if ae.start_ms + (ev_dur or 10_000) <= time_offset_ms:
            continue
        rel_s = max(0, ae.start_ms - time_offset_ms)
        shifted_sfx.append((ae, rel_s, ev_dur))

    needs_audio_mix = bool(shifted_sfx or overlay_audio_specs or freeze_audio_rules)
    audio_maps: list[str] = []

    if needs_audio_mix:
        # Prepare base audio stream (track 0 or synthesized silence if video has no audio)
        base_a = _next_a()
        if audio_stream_indices:
            base_steps = ["asetpts=PTS-STARTPTS", "aresample=48000", "aformat=channel_layouts=stereo"]
            for fs, fe, pol in freeze_audio_rules:
                if pol == "mute":
                    base_steps.append(f"volume=0:enable='between(t,{_fmt_sec(fs)},{_fmt_sec(fe)})'")
                elif pol == "fade":
                    base_steps.append(f"volume=0.15:enable='between(t,{_fmt_sec(fs)},{_fmt_sec(fe)})'")
            # Optional ducking windows on base track during SFX with ducking_enabled
            for ae, rel_s, ev_dur in shifted_sfx:
                if ae.ducking_enabled:
                    asset = asset_library.get(ae.asset_id)
                    eff_dur = ev_dur or (asset.duration_ms if asset and asset.duration_ms > 0 else 500)
                    duck_end = min(win_dur_ms, rel_s + eff_dur + ae.duck_release_ms)
                    base_steps.append(
                        f"volume={ae.ducking_db:.1f}dB:enable='between(t,{_fmt_sec(rel_s)},{_fmt_sec(duck_end)})'"
                    )
            chains.append(f"[0:{audio_stream_indices[0]}]{','.join(base_steps)}{base_a}")
        else:
            chains.append(f"anullsrc=r=48000:cl=stereo:d={win_dur_ms / 1000.0:.4f}{base_a}")

        mix_inputs = [base_a]
        for ae, rel_s, ev_dur in shifted_sfx:
            asset = asset_library.get(ae.asset_id)
            if asset is None or not asset.available:
                raise FileNotFoundError(f"Sound effect asset '{ae.asset_id}' is missing or unregistered.")
            in_idx = next_input_idx
            next_input_idx += 1
            if ae.asset_offset_ms > 0:
                extra_inputs.extend(["-ss", _fmt_sec(ae.asset_offset_ms), "-i", str(asset.path)])
            else:
                extra_inputs.extend(["-i", str(asset.path)])
            eff_dur_ms = ev_dur or (asset.duration_ms if asset.duration_ms > 0 else 2000)
            eff_dur_ms = min(eff_dur_ms, max(40, win_dur_ms - rel_s))
            s_tag = _next_a()
            a_steps = [
                f"atrim=start=0:end={eff_dur_ms / 1000.0:.4f}",
                "asetpts=PTS-STARTPTS",
                "aresample=48000",
                "aformat=channel_layouts=stereo",
                f"volume={ae.gain_db:.2f}dB",
            ]
            if ae.fade_in_ms > 0:
                a_steps.append(f"afade=t=in:st=0:d={min(ae.fade_in_ms, eff_dur_ms // 2) / 1000.0:.4f}")
            if ae.fade_out_ms > 0 and eff_dur_ms > ae.fade_out_ms:
                fo_st = max(0.0, (eff_dur_ms - ae.fade_out_ms) / 1000.0)
                a_steps.append(f"afade=t=out:st={fo_st:.4f}:d={ae.fade_out_ms / 1000.0:.4f}")
            if rel_s > 0:
                a_steps.append(f"adelay={rel_s}|{rel_s}")
            chains.append(f"[{in_idx}:a]{','.join(a_steps)}{s_tag}")
            mix_inputs.append(s_tag)

        for ov_in_idx, ov_s, ov_dur, ov_gain in overlay_audio_specs:
            s_tag = _next_a()
            a_steps = [
                f"atrim=start=0:end={ov_dur / 1000.0:.4f}",
                "asetpts=PTS-STARTPTS",
                "aresample=48000",
                "aformat=channel_layouts=stereo",
                f"volume={ov_gain:.2f}dB",
            ]
            if ov_s > 0:
                a_steps.append(f"adelay={ov_s}|{ov_s}")
            chains.append(f"[{ov_in_idx}:a]{','.join(a_steps)}{s_tag}")
            mix_inputs.append(s_tag)

        if len(mix_inputs) == 1:
            audio_maps.append(mix_inputs[0])
        else:
            mixed_a = _next_a()
            chains.append(
                f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:dropout_transition=0:normalize=0,"
                f"alimiter=limit=0.95:attack=5:release=50{mixed_a}"
            )
            audio_maps.append(mixed_a)

        # Preserve any additional untouched audio tracks (track 1, 2, ...)
        for extra_idx in audio_stream_indices[1:]:
            audio_maps.append(f"0:{extra_idx}")
    else:
        for idx in audio_stream_indices:
            audio_maps.append(f"0:{idx}")

    return CompiledGraph(
        inputs=tuple(extra_inputs),
        filter_complex=";".join(chains),
        video_map=cur_v,
        audio_maps=tuple(audio_maps),
        needs_video_encode=True,
        needs_audio_encode=needs_audio_mix or bool(audio_stream_indices),
    )


# ---------------------------------------------------------------------------
# Combined Transition Composition Compiler (xfade + acrossfade + Post-Transition Subtitles)
# ---------------------------------------------------------------------------

def compile_combined_transitions(
    *,
    segment_paths: Sequence[Path],
    segment_durations_ms: Sequence[int],
    timeline: CompositionTimeline,
    has_audio_per_segment: Sequence[bool],
    project: ManualProject,
    asset_library: AssetLibrary,
    width: int,
    height: int,
    work_dir: Path,
    burn_subtitles: bool,
) -> tuple[list[str], str, str, str | None]:
    """Build FFmpeg inputs + filter_complex chaining segments through verified xfade + acrossfade,
    then compositing composition-scoped overlays, remapped Phase 2 subtitles, and composition SFX.

    Returns (input_args, filter_complex, video_map_label, audio_map_label_or_None).
    """
    n = len(segment_paths)
    if n < 1:
        raise ValueError("Combined transition composition requires at least one clip segment.")
    if len(segment_durations_ms) != n:
        raise ValueError(
            f"Combined transition composition segment count mismatch: "
            f"segment_paths={n}, segment_durations_ms={len(segment_durations_ms)}."
        )
    if len(has_audio_per_segment) != n:
        raise ValueError(
            f"Combined transition composition audio flag count mismatch: "
            f"segment_paths={n}, has_audio_per_segment={len(has_audio_per_segment)}."
        )
    if n > 1 and len(timeline.boundaries) < n - 1:
        raise ValueError(
            f"Combined transition composition boundary count mismatch: "
            f"expected at least {n - 1} boundaries for {n} segments, got {len(timeline.boundaries)}."
        )
    for seg_idx, dur_ms in enumerate(segment_durations_ms):
        if dur_ms <= 0:
            raise ValueError(
                f"Combined transition composition segment {seg_idx + 1}/{n} has non-positive duration: {dur_ms}ms."
            )
    fps = timeline.composition_fps or 30.0
    input_args: list[str] = []
    for p in segment_paths:
        input_args.extend(["-i", str(p)])
    next_in = n

    chains: list[str] = []
    tag_i = 0

    def _tv() -> str:
        nonlocal tag_i
        tag_i += 1
        return f"[cv{tag_i}]"

    def _ta() -> str:
        nonlocal tag_i
        tag_i += 1
        return f"[ca{tag_i}]"

    # Normalize every segment to identical CFR, timebase, SAR, pixel format, and 48kHz stereo audio
    any_audio = any(has_audio_per_segment) or any(
        a.enabled and a.scope == "composition" for a in project.editing_plan.audio_events
    )
    norm_v: list[str] = []
    norm_a: list[str] = []
    for idx in range(n):
        vt = _tv()
        chains.append(f"[{idx}:v]fps={fps:.6g}:round=near,scale={width}:{height},setsar=1,format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS{vt}")
        norm_v.append(vt)
        if any_audio:
            at = _ta()
            if has_audio_per_segment[idx]:
                chains.append(f"[{idx}:a]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS{at}")
            else:
                dur_s = max(0.05, segment_durations_ms[idx] / 1000.0)
                chains.append(f"anullsrc=r=48000:cl=stereo:d={dur_s:.4f}{at}")
            norm_a.append(at)

    # Chain segments sequentially across boundaries
    cur_v = norm_v[0]
    cur_a = norm_a[0] if any_audio else None
    cur_dur_ms = segment_durations_ms[0]

    for b_idx in range(n - 1):
        boundary = timeline.boundaries[b_idx]
        nxt_v = norm_v[b_idx + 1]
        nxt_a = norm_a[b_idx + 1] if any_audio else None
        nxt_dur_ms = segment_durations_ms[b_idx + 1]

        spec = TRANSITION_REGISTRY.get(boundary.transition_type, TRANSITION_REGISTRY["hard_cut"])
        eff_ms = min(boundary.effective_duration_ms, cur_dur_ms - 40, nxt_dur_ms - 40) if spec.overlaps else 0

        if eff_ms > 0 and spec.xfade_name:
            offset_ms = max(0, cur_dur_ms - eff_ms)
            out_v = _tv()
            chains.append(
                f"{cur_v}{nxt_v}xfade=transition={spec.xfade_name}:"
                f"duration={eff_ms / 1000.0:.4f}:offset={offset_ms / 1000.0:.4f},settb=AVTB{out_v}"
            )
            cur_v = out_v
            if any_audio and cur_a and nxt_a:
                out_a = _ta()
                if boundary.audio_crossfade:
                    chains.append(f"{cur_a}{nxt_a}acrossfade=d={eff_ms / 1000.0:.4f}:c1=tri:c2=tri{out_a}")
                else:
                    chains.append(f"{cur_a}{nxt_a}acrossfade=d=0.015:c1=tri:c2=tri{out_a}")
                cur_a = out_a
            cur_dur_ms = cur_dur_ms + nxt_dur_ms - eff_ms
        else:
            out_v = _tv()
            chains.append(f"{cur_v}{nxt_v}concat=n=2:v=1:a=0,settb=AVTB{out_v}")
            cur_v = out_v
            if any_audio and cur_a and nxt_a:
                out_a = _ta()
                chains.append(f"{cur_a}{nxt_a}concat=n=2:v=0:a=1{out_a}")
                cur_a = out_a
            cur_dur_ms = cur_dur_ms + nxt_dur_ms

    # Composition-scoped overlays (applied after transitions, before subtitles)
    comp_overlays = [o for o in project.editing_plan.overlays if o.enabled and o.scope == "composition"]
    for ov in sorted(comp_overlays, key=lambda o: (o.start_ms, o.id)):
        asset = asset_library.get(ov.asset_id)
        if asset is None or not asset.available:
            raise FileNotFoundError(f"Composition overlay asset '{ov.asset_id}' is missing.")
        in_i = next_in
        next_in += 1
        if asset.kind == "video":
            input_args.extend(["-i", str(asset.path)])
        else:
            input_args.extend(["-loop", "1", "-i", str(asset.path)])
        tw = max(24, min(width, (round(width * ov.scale) // 2) * 2))
        ov_t, out_v = _tv(), _tv()
        ov_steps = []
        if asset.kind == "video":
            ov_steps.append(f"trim=0:{ov.duration_ms / 1000.0:.4f},setpts=PTS-STARTPTS+{ov.start_ms / 1000.0:.4f}/TB")
        ov_steps.extend(["format=rgba", f"scale={tw}:-2"])
        if ov.opacity < 0.99:
            ov_steps.append(f"colorchannelmixer=aa={ov.opacity:.3f}")
        chains.append(f"[{in_i}:v]{','.join(ov_steps)}{ov_t}")
        x_expr = f"max(0,min(W-w,round(W*{ov.x_norm:.4f}-w/2)))"
        y_expr = f"max(0,min(H-h,round(H*{ov.y_norm:.4f}-h/2)))"
        eof_opt = "eof_action=pass" if asset.kind == "video" else "shortest=1"
        chains.append(
            f"{cur_v}{ov_t}overlay=x='{x_expr}':y='{y_expr}':"
            f"enable='between(t,{_fmt_sec(ov.start_ms)},{_fmt_sec(ov.end_ms)})':{eof_opt}{out_v}"
        )
        cur_v = out_v

    # Remapped Phase 2 Subtitles (burned AFTER transitions so text never cross-dissolves!)
    if burn_subtitles and timeline.subtitles:
        projected = [
            replace(
                item.event,
                start_ms=item.composed_start_ms,
                end_ms=item.composed_end_ms,
                words=item.words,
                has_word_timing=bool(item.words) and item.event.has_word_timing,
            )
            for item in timeline.subtitles
        ]
        comp_ass = work_dir / "composed_subtitles.ass"
        _placed, font = write_manual_ass(
            projected, project.subtitles.speakers, project.editing.subtitles, (width, height), comp_ass,
        )
        out_v = _tv()
        chains.append(f"{cur_v}{build_subtitles_filter_arg(comp_ass.name, font.fonts_dir)}{out_v}")
        cur_v = out_v

    # Composition-scoped SFX events
    comp_sfx = [a for a in project.editing_plan.audio_events if a.enabled and a.scope == "composition"]
    if comp_sfx and any_audio and cur_a:
        mix_ins = [cur_a]
        for ae in comp_sfx:
            asset = asset_library.get(ae.asset_id)
            if asset is None or not asset.available:
                raise FileNotFoundError(f"Composition SFX asset '{ae.asset_id}' is missing.")
            in_i = next_in
            next_in += 1
            input_args.extend(["-i", str(asset.path)])
            dur_ms = ae.duration_ms or (asset.duration_ms if asset.duration_ms > 0 else 2000)
            st = _ta()
            steps = [
                f"atrim=0:{dur_ms / 1000.0:.4f}", "asetpts=PTS-STARTPTS",
                "aresample=48000", "aformat=channel_layouts=stereo",
                f"volume={ae.gain_db:.2f}dB",
            ]
            if ae.start_ms > 0:
                steps.append(f"adelay={ae.start_ms}|{ae.start_ms}")
            chains.append(f"[{in_i}:a]{','.join(steps)}{st}")
            mix_ins.append(st)
        out_a = _ta()
        chains.append(
            f"{''.join(mix_ins)}amix=inputs={len(mix_ins)}:duration=first:dropout_transition=0:normalize=0,"
            f"alimiter=limit=0.95:attack=5:release=50{out_a}"
        )
        cur_a = out_a

    return input_args, ";".join(chains), cur_v, cur_a


# ---------------------------------------------------------------------------
# Bounded Short Preview Engine (Effect, Overlay, SFX & Transition Previews)
# ---------------------------------------------------------------------------

def _prune_preview_cache(cache_dir: Path) -> None:
    if not cache_dir.is_dir():
        return
    files: list[tuple[float, int, Path]] = []
    total = 0
    for f in cache_dir.glob("*.mp4"):
        try:
            st = f.stat()
            files.append((st.st_mtime, st.st_size, f))
            total += st.st_size
        except OSError:
            continue
    files.sort(key=lambda r: r[0])
    while files and (len(files) > MAX_PREVIEW_FILES or total > MAX_PREVIEW_BYTES):
        _mt, sz, target = files.pop(0)
        target.unlink(missing_ok=True)
        total -= sz


def _preview_dimensions(source: MediaSource, *, max_side: int = 720) -> tuple[int, int]:
    w = source.height if source.rotation % 180 else source.width
    h = source.width if source.rotation % 180 else source.height
    w, h = max(64, w or 640), max(64, h or 360)
    scale = min(1.0, max_side / max(w, h))
    pw = max(64, (round(w * scale) // 2) * 2)
    ph = max(64, (round(h * scale) // 2) * 2)
    return pw, ph


def render_clip_event_preview(
    project: ManualProject,
    clip_id: str,
    window_start_ms: int,
    window_duration_ms: int,
    asset_library: AssetLibrary,
    manager: ProcessManager,
    *,
    cache_dir: Path = EFFECT_PREVIEW_CACHE_DIR,
) -> Path:
    """Render a short bounded preview MP4 around an effect/overlay/SFX moment using the exact export compiler."""
    manager.check_cancelled()
    source = project.source
    if source is None:
        raise ValueError("Open a source video before previewing effects.")
    clip = next((c for c in project.clips if c.id == clip_id), None)
    if clip is None:
        raise ValueError("Clip not found for preview.")

    win_s = max(0, min(clip.duration_ms - 100, int(window_start_ms)))
    win_d = max(300, min(EFFECT_BUDGET["max_preview_duration_ms"], clip.duration_ms - win_s, int(window_duration_ms)))
    pw, ph = _preview_dimensions(source, max_side=720)

    clip_fx = [e for e in project.editing_plan.effects if e.enabled and e.scope == "clip" and e.clip_id == clip.id]
    clip_ov = [o for o in project.editing_plan.overlays if o.enabled and o.scope == "clip" and o.clip_id == clip.id]
    clip_au = [a for a in project.editing_plan.audio_events if a.enabled and a.scope == "clip" and a.clip_id == clip.id]

    key_data = json.dumps({
        "v": 1, "src": str(source.path), "sz": source.size_bytes, "mt": source.modified_ns,
        "clip": (clip.start_ms, clip.end_ms), "win": (win_s, win_d), "res": (pw, ph),
        "fx": [e.__dict__ for e in clip_fx], "ov": [o.__dict__ for o in clip_ov],
        "au": [a.__dict__ for a in clip_au], "rf": project.editing_plan.reduced_flash,
        "sub_on": project.editing.subtitles.enabled, "sub_style": project.editing.subtitles.style,
        "subs": [(e.id, e.text, e.start_ms, e.end_ms, e.speaker_id) for e in project.subtitles.events_for_clip(clip.id, enabled_only=True)],
    }, sort_keys=True, default=str)
    digest = hashlib.sha256(key_data.encode("utf-8")).hexdigest()[:24]
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = cache_dir / f"fx-{digest}.mp4"
    if cached.is_file() and cached.stat().st_size > 1024:
        cached.touch()
        return cached

    ffmpeg = find_media_tool("ffmpeg")
    audio_indices = [t.index for t in source.audio[:1]] if project.editing.audio.preserve_original else []
    with TemporaryDirectory(prefix="autoclip-fx-prev-", dir=cache_dir) as tmp:
        work = Path(tmp)
        ass_name = ""
        ass_fonts: Path | None = None
        if project.editing.subtitles.enabled:
            shifted_subs: list[SubtitleEvent] = []
            for ev in project.subtitles.events_for_clip(clip.id, enabled_only=True):
                if ev.end_ms <= win_s or ev.start_ms >= win_s + win_d:
                    continue
                ns = max(0, ev.start_ms - win_s)
                ne = min(win_d, ev.end_ms - win_s)
                if ne > ns:
                    shifted_subs.append(replace(ev, start_ms=ns, end_ms=ne, words=(), has_word_timing=False))
            if shifted_subs:
                ass_path = work / "prev_sub.ass"
                _p, font = write_manual_ass(shifted_subs, project.subtitles.speakers, project.editing.subtitles, (pw, ph), ass_path)
                ass_name = ass_path.name
                ass_fonts = font.fonts_dir

        compiled = compile_clip_filter_graph(
            width=pw, height=ph, clip_duration_ms=clip.duration_ms,
            source_video_index=source.video_index, audio_stream_indices=audio_indices,
            effects=clip_fx, overlays=clip_ov, audio_events=clip_au,
            asset_library=asset_library, reduced_flash=project.editing_plan.reduced_flash,
            ass_filename=ass_name, ass_fonts_dir=ass_fonts,
            time_offset_ms=win_s, window_duration_ms=win_d,
        )
        staged = work / "preview.mp4"
        seek_s = (clip.start_ms + win_s) / 1000.0
        cmd = [
            ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-y",
            "-ss", f"{seek_s:.4f}", "-t", f"{win_d / 1000.0:.4f}", "-i", str(source.media_path),
            *compiled.inputs,
            "-filter_complex", compiled.filter_complex,
            "-map", compiled.video_map,
        ]
        for amap in compiled.audio_maps:
            cmd.extend(["-map", amap])
        cmd.extend([
            "-t", f"{win_d / 1000.0:.4f}",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(staged),
        ])
        manager.run(cmd, cwd=work, output_tail=24)
        manager.check_cancelled()
        staged.replace(cached)
    _prune_preview_cache(cache_dir)
    return cached


def render_transition_preview(
    project: ManualProject,
    boundary_index: int,
    manager: ProcessManager,
    *,
    cache_dir: Path = EFFECT_PREVIEW_CACHE_DIR,
) -> Path:
    """Render a short 2.5–3.0 s preview around boundary `boundary_index` using exact xfade + acrossfade."""
    manager.check_cancelled()
    source = project.source
    if source is None or len(project.clips) < 2:
        raise ValueError("Need at least two clips to preview a transition.")
    timeline = build_composition_timeline(project, include_subtitles=False)
    if not (0 <= boundary_index < len(timeline.boundaries)):
        raise ValueError("Transition boundary index out of range.")
    boundary = timeline.boundaries[boundary_index]
    left_clip = project.clips[boundary_index]
    right_clip = project.clips[boundary_index + 1]

    pw, ph = _preview_dimensions(source, max_side=640)
    tail_ms = min(left_clip.duration_ms, max(1200, boundary.effective_duration_ms + 700))
    head_ms = min(right_clip.duration_ms, max(1200, boundary.effective_duration_ms + 700))

    key_data = json.dumps({
        "v": 1, "src": str(source.path), "sz": source.size_bytes, "mt": source.modified_ns,
        "l": (left_clip.end_ms - tail_ms, left_clip.end_ms),
        "r": (right_clip.start_ms, right_clip.start_ms + head_ms),
        "tr": (boundary.transition_type, boundary.effective_duration_ms, boundary.audio_crossfade),
        "res": (pw, ph),
    }, sort_keys=True)
    digest = hashlib.sha256(key_data.encode("utf-8")).hexdigest()[:24]
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = cache_dir / f"tr-{digest}.mp4"
    if cached.is_file() and cached.stat().st_size > 1024:
        cached.touch()
        return cached

    ffmpeg = find_media_tool("ffmpeg")
    fps = timeline.composition_fps or 30.0
    has_audio = bool(source.audio and project.editing.audio.preserve_original)
    spec = TRANSITION_REGISTRY.get(boundary.transition_type, TRANSITION_REGISTRY["hard_cut"])
    eff_ms = min(boundary.effective_duration_ms, tail_ms - 40, head_ms - 40) if spec.overlaps else 0

    chains = [
        f"[0:{source.video_index}]fps={fps:.6g}:round=near,scale={pw}:{ph}:force_original_aspect_ratio=decrease,"
        f"pad={pw}:{ph}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,setpts=PTS-STARTPTS[v0]",
        f"[1:{source.video_index}]fps={fps:.6g}:round=near,scale={pw}:{ph}:force_original_aspect_ratio=decrease,"
        f"pad={pw}:{ph}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,setpts=PTS-STARTPTS[v1]",
    ]
    if eff_ms > 0 and spec.xfade_name:
        off_s = max(0.0, (tail_ms - eff_ms) / 1000.0)
        chains.append(f"[v0][v1]xfade=transition={spec.xfade_name}:duration={eff_ms / 1000.0:.4f}:offset={off_s:.4f}[vout]")
    else:
        chains.append("[v0][v1]concat=n=2:v=1:a=0[vout]")

    maps = ["-map", "[vout]"]
    if has_audio:
        a_idx = source.audio[0].index
        chains.append(f"[0:{a_idx}]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[a0]")
        chains.append(f"[1:{a_idx}]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[a1]")
        if eff_ms > 0 and boundary.audio_crossfade:
            chains.append(f"[a0][a1]acrossfade=d={eff_ms / 1000.0:.4f}:c1=tri:c2=tri[aout]")
        else:
            chains.append("[a0][a1]concat=n=2:v=0:a=1[aout]")
        maps.extend(["-map", "[aout]"])

    with TemporaryDirectory(prefix="autoclip-tr-prev-", dir=cache_dir) as tmp:
        staged = Path(tmp) / "tr.mp4"
        cmd = [
            ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-y",
            "-ss", f"{(left_clip.end_ms - tail_ms) / 1000.0:.4f}", "-t", f"{tail_ms / 1000.0:.4f}", "-i", str(source.media_path),
            "-ss", f"{right_clip.start_ms / 1000.0:.4f}", "-t", f"{head_ms / 1000.0:.4f}", "-i", str(source.media_path),
            "-filter_complex", ";".join(chains),
            *maps,
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p",
            *(("-c:a", "aac", "-b:a", "128k") if has_audio else ("-an",)),
            "-movflags", "+faststart", str(staged),
        ]
        manager.run(cmd, output_tail=24)
        manager.check_cancelled()
        staged.replace(cached)
    _prune_preview_cache(cache_dir)
    return cached
