"""Safe JSON response parser & Stage A structural/security validator for AI Comedy Director."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import re
from typing import Any, Mapping, Sequence

from ..manual_assets import AssetLibrary
from ..manual_editing_plan import (
    EFFECT_REGISTRY,
    OVERLAY_MODES,
    TRANSITION_REGISTRY,
)
from .policies import (
    AI_RESPONSE_SCHEMA_VERSION,
    DirectorPermissions,
    MOMENT_CATEGORIES,
    QUALITY_LABELS,
)

MAX_RESPONSE_BYTES = 256 * 1024  # 256 KiB hard response size cap
MAX_JSON_DEPTH = 12

_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
_EXTERNAL_URL_RE = re.compile(r"(?i)\b(?:https?|ftp|file)://")
_ABS_PATH_RE = re.compile(r"(?:^[A-Za-z]:[\\/]|^/(?:Users|home|etc|var|tmp|Windows|Program)|\\\\|\.\.[/\\])")
_EXEC_INJECTION_RE = re.compile(
    r"(?i)(?:\$\(|`|&&|\|\||;\s*(?:rm|del|curl|wget|powershell|cmd|bash|sh)\b|"
    r"\b(?:__import__|eval|exec|subprocess|os\.system|ffmpeg\s+-)\b)"
)

_ALLOWED_TOP_KEYS = frozenset({
    "schema_version", "composition_revision", "analysis_status", "moments", "transitions", "warnings",
})
_ALLOWED_MOMENT_KEYS = frozenset({
    "id", "clip_id", "category", "quality_label", "uncertain",
    "evidence_segment_ids", "evidence_frame_ids", "reason", "editing_decisions",
})
_ALLOWED_DECISION_KEYS = frozenset({
    "type", "effect_id", "asset_id", "caption_id", "anchor_segment_id", "offset_ms",
    "start_ms", "duration_ms", "mode", "x_norm", "y_norm", "scale", "opacity",
    "gain_db", "ducking_enabled", "params", "animation", "emphasis_words",
    "uppercase", "scale_override", "glow_override",
})
_ALLOWED_TRANSITION_KEYS = frozenset({
    "from_clip_id", "to_clip_id", "transition_type", "duration_ms", "reason",
})


@dataclass(frozen=True)
class ParsedDirectorResponse:
    analysis_status: str
    moments: tuple[dict[str, Any], ...]
    transitions: tuple[dict[str, Any], ...]
    warnings: tuple[str, ...]
    rejected_errors: tuple[str, ...]
    repairs: tuple[str, ...]


def _check_depth(obj: Any, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise ValueError(f"JSON nesting depth exceeds safe limit ({MAX_JSON_DEPTH}).")
    if isinstance(obj, dict):
        for v in obj.values():
            _check_depth(v, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            _check_depth(v, depth + 1)


def _is_finite_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _is_unsafe_str(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    if "\x00" in value:
        return "Null byte in string value"
    if _EXTERNAL_URL_RE.search(value):
        return "External URL disallowed in editing plan"
    if _ABS_PATH_RE.search(value.strip()):
        return "Local filesystem path disallowed in editing plan"
    if _EXEC_INJECTION_RE.search(value):
        return "Executable/shell/FFmpeg instruction disallowed"
    return None


def _scan_strings_safe(obj: Any, path: str = "") -> str | None:
    if isinstance(obj, str):
        err = _is_unsafe_str(obj)
        return f"{path}: {err}" if err else None
    if isinstance(obj, dict):
        for k, v in obj.items():
            err = _scan_strings_safe(v, f"{path}.{k}" if path else str(k))
            if err:
                return err
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            err = _scan_strings_safe(v, f"{path}[{idx}]")
            if err:
                return err
    return None


def parse_director_json(raw_text: str) -> dict[str, Any]:
    """Strictly parse raw provider text (JSON or single ```json fence) without eval/exec."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise ValueError("Provider returned an empty response.")
    encoded = raw_text.encode("utf-8", errors="replace")
    if len(encoded) > MAX_RESPONSE_BYTES:
        raise ValueError(f"Provider response exceeds safe size limit ({MAX_RESPONSE_BYTES} bytes).")

    cleaned = raw_text.strip()
    if cleaned.startswith("{"):
        candidate = cleaned
    else:
        fence = _FENCE_RE.search(cleaned)
        if fence:
            candidate = fence.group(1).strip()
        else:
            # Extract outermost JSON object braces if wrapped by brief text
            first = cleaned.find("{")
            last = cleaned.rfind("}")
            if first < 0 or last <= first:
                raise ValueError("Provider response does not contain a valid JSON object.")
            candidate = cleaned[first : last + 1]

    def _reject_constants(tok: str) -> Any:
        raise ValueError(f"Non-finite JSON constant '{tok}' rejected.")

    try:
        parsed = json.loads(candidate, parse_constant=_reject_constants)
    except json.JSONDecodeError as err:
        raise ValueError(f"Invalid or truncated JSON response: {err.msg} (pos {err.pos}).") from None

    if not isinstance(parsed, dict):
        raise ValueError("AI Director response root must be a JSON object.")
    _check_depth(parsed)
    return parsed


def validate_ai_response(
    raw_obj: Mapping[str, Any],
    *,
    allowed_clip_ids: set[str],
    clip_durations_ms: Mapping[str, int],
    valid_segments_by_clip: Mapping[str, set[str]],
    valid_frame_ids: set[str],
    adjacent_pairs: set[tuple[str, str]],
    asset_library: AssetLibrary | None,
    permissions: DirectorPermissions,
    available_effects: set[str] | None = None,
    available_transitions: set[str] | None = None,
    allow_visual_coords: bool = False,
) -> ParsedDirectorResponse:
    """Stage A validation: validates schema, security, evidence IDs, permissions, and bounded defaults."""
    from ..manual_subtitles import SUBTITLE_ANIMATIONS

    errors: list[str] = []
    repairs: list[str] = []
    warnings: list[str] = []

    unknown_top = set(raw_obj.keys()) - _ALLOWED_TOP_KEYS
    if unknown_top:
        errors.append(f"Disallowed top-level field(s): {', '.join(sorted(unknown_top))}")

    if raw_obj.get("schema_version") != AI_RESPONSE_SCHEMA_VERSION:
        errors.append(f"Unsupported or missing schema_version (expected {AI_RESPONSE_SCHEMA_VERSION}).")

    status = str(raw_obj.get("analysis_status") or "complete").strip()
    if status not in {"complete", "no_edits", "partial"}:
        errors.append(f"Invalid analysis_status '{status}'.")
        status = "partial"

    raw_warnings = raw_obj.get("warnings") or []
    if isinstance(raw_warnings, list):
        for w in raw_warnings[:10]:
            if isinstance(w, str) and not _is_unsafe_str(w):
                warnings.append(w.strip()[:240])

    eff_allow = available_effects if available_effects is not None else set(EFFECT_REGISTRY.keys())
    tr_allow = available_transitions if available_transitions is not None else set(TRANSITION_REGISTRY.keys())

    raw_moments = raw_obj.get("moments")
    if raw_moments is None:
        raw_moments = []
    if not isinstance(raw_moments, list):
        errors.append("'moments' must be a JSON array.")
        raw_moments = []

    valid_moments: list[dict[str, Any]] = []
    seen_moment_ids: set[str] = set()

    for m_idx, moment in enumerate(raw_moments[:80]):
        if not isinstance(moment, dict):
            errors.append(f"Moment #{m_idx} is not an object.")
            continue
        # Scan moment header strings (id, clip_id, reason, category, evidence IDs) for injection/URLs/paths
        moment_header = {k: v for k, v in moment.items() if k != "editing_decisions"}
        unsafe_m = _scan_strings_safe(moment_header, f"moments[{m_idx}]")
        if unsafe_m:
            errors.append(unsafe_m)
            continue
        extra_m = set(moment.keys()) - _ALLOWED_MOMENT_KEYS
        if extra_m:
            errors.append(f"Moment #{m_idx} has unknown field(s): {', '.join(sorted(extra_m))}")
            continue

        mid = str(moment.get("id") or f"moment_{m_idx + 1:03d}").strip()
        if mid in seen_moment_ids:
            errors.append(f"Duplicate moment ID '{mid}' skipped.")
            continue
        seen_moment_ids.add(mid)

        cid = str(moment.get("clip_id") or "").strip()
        if cid not in allowed_clip_ids:
            errors.append(f"Moment '{mid}' references unknown clip_id '{cid}'.")
            continue
        clip_dur = int(clip_durations_ms.get(cid, 0))
        clip_seg_ids = valid_segments_by_clip.get(cid, set())

        cat = str(moment.get("category") or "neutral").strip()
        if cat not in MOMENT_CATEGORIES:
            repairs.append(f"Normalized unknown category '{cat}' on '{mid}' to 'neutral'.")
            cat = "neutral"

        q_label = str(moment.get("quality_label") or "moderate_match").strip()
        if q_label not in QUALITY_LABELS:
            q_label = "moderate_match"

        raw_ev_ids = moment.get("evidence_segment_ids") or []
        if not isinstance(raw_ev_ids, list):
            errors.append(f"Moment '{mid}' evidence_segment_ids must be a list.")
            continue
        ev_ids = [str(x).strip() for x in raw_ev_ids if isinstance(x, str) and str(x).strip()]
        bad_ev = [eid for eid in ev_ids if eid not in clip_seg_ids]
        if bad_ev:
            errors.append(f"Moment '{mid}' cites unknown evidence_segment_ids: {', '.join(bad_ev)}.")
            continue

        raw_frm_ids = moment.get("evidence_frame_ids") or []
        frm_ids = [str(x).strip() for x in raw_frm_ids if isinstance(x, str) and str(x).strip()] if isinstance(raw_frm_ids, list) else []
        bad_frm = [fid for fid in frm_ids if fid not in valid_frame_ids]
        if bad_frm:
            errors.append(f"Moment '{mid}' cites unknown evidence_frame_ids: {', '.join(bad_frm)}.")
            continue

        raw_decs = moment.get("editing_decisions") or []
        if not isinstance(raw_decs, list):
            errors.append(f"Moment '{mid}' editing_decisions must be a list.")
            continue

        accepted_decs: list[dict[str, Any]] = []
        for d_idx, dec in enumerate(raw_decs[:12]):
            if not isinstance(dec, dict):
                errors.append(f"Moment '{mid}' decision #{d_idx} is not an object.")
                continue
            unsafe_d = _scan_strings_safe(dec, f"moments[{m_idx}].editing_decisions[{d_idx}]")
            if unsafe_d:
                errors.append(unsafe_d)
                continue
            extra_d = set(dec.keys()) - _ALLOWED_DECISION_KEYS
            if extra_d:
                errors.append(f"Moment '{mid}' decision #{d_idx} has disallowed field(s): {', '.join(sorted(extra_d))}.")
                continue

            dtype = str(dec.get("type") or "").strip()
            if dtype == "visual_effect":
                if not permissions.visual_effects:
                    errors.append(f"Visual effect on '{mid}' skipped (visual effects permission disabled).")
                    continue
                fx_id = str(dec.get("effect_id") or "").strip()
                if fx_id not in eff_allow or fx_id not in EFFECT_REGISTRY:
                    errors.append(f"Unsupported visual effect '{fx_id}' on '{mid}'.")
                    continue
                spec = EFFECT_REGISTRY[fx_id]
                start_ms = dec.get("start_ms")
                anchor_seg = str(dec.get("anchor_segment_id") or "").strip()
                if start_ms is not None and not _is_finite_num(start_ms):
                    errors.append(f"Non-finite start_ms on '{mid}' effect '{fx_id}'.")
                    continue
                if start_ms is None and anchor_seg not in clip_seg_ids:
                    errors.append(f"Effect '{fx_id}' on '{mid}' has neither valid start_ms nor valid anchor_segment_id.")
                    continue
                if start_ms is not None and (int(start_ms) < 0 or int(start_ms) >= clip_dur):
                    errors.append(f"Effect '{fx_id}' start_ms ({start_ms}) outside clip duration ({clip_dur} ms).")
                    continue
                dur_ms = dec.get("duration_ms", spec.default_duration_ms)
                if not _is_finite_num(dur_ms) or int(dur_ms) < spec.min_duration_ms or int(dur_ms) > spec.max_duration_ms:
                    errors.append(f"Effect '{fx_id}' duration_ms ({dur_ms}) outside [{spec.min_duration_ms}, {spec.max_duration_ms}].")
                    continue
                params = dict(dec.get("params") or {}) if isinstance(dec.get("params"), dict) else {}
                declared = {p.name: p for p in spec.params}
                bad_param = False
                for pk, pv in list(params.items()):
                    if pk not in declared:
                        errors.append(f"Unknown parameter '{pk}' on effect '{fx_id}'.")
                        bad_param = True
                        break
                    ps = declared[pk]
                    if ps.kind in {"float", "int"}:
                        if not _is_finite_num(pv):
                            errors.append(f"Non-finite param '{pk}' on '{fx_id}'.")
                            bad_param = True
                            break
                        if (ps.minimum is not None and float(pv) < ps.minimum) or (ps.maximum is not None and float(pv) > ps.maximum):
                            errors.append(f"Param '{pk}' ({pv}) out of bounds on '{fx_id}'.")
                            bad_param = True
                            break
                    elif ps.kind == "enum" and str(pv) not in ps.choices:
                        errors.append(f"Invalid enum value '{pv}' for '{pk}' on '{fx_id}'.")
                        bad_param = True
                        break
                if bad_param:
                    continue
                # Section 25: Never allow invented off-center focal coordinates in text-only mode!
                if not allow_visual_coords and fx_id in {"punch_zoom", "spotlight_zoom"}:
                    ax = float(params.get("anchor_x", 0.5))
                    ay = float(params.get("anchor_y", 0.5))
                    if abs(ax - 0.5) > 0.05 or abs(ay - 0.5) > 0.05:
                        params["anchor_x"] = 0.5
                        params["anchor_y"] = 0.5
                        repairs.append(f"Reset focal anchor on '{fx_id}' ({mid}) to center (0.5, 0.5) because visual context was not used.")
                clean_dec = dict(dec)
                clean_dec["params"] = params
                clean_dec["duration_ms"] = int(dur_ms)
                accepted_decs.append(clean_dec)

            elif dtype == "overlay":
                if not permissions.overlays:
                    errors.append(f"Overlay on '{mid}' skipped (overlays permission disabled).")
                    continue
                aid = str(dec.get("asset_id") or "").strip()
                asset = asset_library.get(aid) if asset_library else None
                if asset is None or asset.kind not in {"graphic", "image", "video"} or not asset.available:
                    errors.append(f"Unknown or unavailable visual asset '{aid}' on '{mid}'.")
                    continue
                start_ms = dec.get("start_ms")
                if not _is_finite_num(start_ms) or int(start_ms) < 0 or int(start_ms) >= clip_dur:
                    errors.append(f"Overlay '{aid}' start_ms ({start_ms}) outside clip duration ({clip_dur} ms).")
                    continue
                dur_ms = int(dec.get("duration_ms", 900)) if _is_finite_num(dec.get("duration_ms", 900)) else -1
                if dur_ms < 80 or dur_ms > 10_000:
                    errors.append(f"Overlay '{aid}' duration_ms ({dur_ms}) outside [80, 10000].")
                    continue
                mode = str(dec.get("mode") or "reaction").strip()
                if mode not in OVERLAY_MODES:
                    errors.append(f"Unsupported overlay mode '{mode}' on '{mid}'.")
                    continue
                for fld, lo, hi in (("x_norm", 0.0, 1.0), ("y_norm", 0.0, 1.0), ("scale", 0.05, 1.5), ("opacity", 0.1, 1.0)):
                    if fld in dec and (not _is_finite_num(dec[fld]) or not (lo <= float(dec[fld]) <= hi)):
                        errors.append(f"Overlay '{aid}' field '{fld}' out of range [{lo}, {hi}].")
                        break
                else:
                    accepted_decs.append(dict(dec))

            elif dtype == "audio_effect":
                if not permissions.sound_effects:
                    errors.append(f"SFX on '{mid}' skipped (sound effects permission disabled).")
                    continue
                aid = str(dec.get("asset_id") or "").strip()
                asset = asset_library.get(aid) if asset_library else None
                if asset is None or asset.kind != "audio" or not asset.available:
                    errors.append(f"Unknown or unavailable audio asset '{aid}' on '{mid}'.")
                    continue
                start_ms = dec.get("start_ms")
                if not _is_finite_num(start_ms) or int(start_ms) < 0 or int(start_ms) >= clip_dur:
                    errors.append(f"Audio effect '{aid}' start_ms ({start_ms}) outside clip duration ({clip_dur} ms).")
                    continue
                gain = dec.get("gain_db", -6.0)
                if not _is_finite_num(gain) or not (-40.0 <= float(gain) <= 12.0):
                    errors.append(f"Audio effect '{aid}' gain_db ({gain}) outside [-40, 12].")
                    continue
                accepted_decs.append(dict(dec))

            elif dtype == "caption_override":
                if not permissions.subtitle_enhancements:
                    errors.append(f"Caption override on '{mid}' skipped (subtitle enhancement disabled).")
                    continue
                cap_id = str(dec.get("caption_id") or "").strip()
                if cap_id not in clip_seg_ids:
                    errors.append(f"Caption override on '{mid}' references unknown caption_id '{cap_id}'.")
                    continue
                anim = dec.get("animation")
                if anim is not None and str(anim) not in SUBTITLE_ANIMATIONS:
                    errors.append(f"Unsupported subtitle animation '{anim}' on '{mid}'.")
                    continue
                if "scale_override" in dec and (not _is_finite_num(dec["scale_override"]) or not (0.85 <= float(dec["scale_override"]) <= 1.45)):
                    errors.append(f"Invalid caption scale_override on '{mid}'.")
                    continue
                if "glow_override" in dec and (not _is_finite_num(dec["glow_override"]) or not (0.0 <= float(dec["glow_override"]) <= 1.0)):
                    errors.append(f"Invalid caption glow_override on '{mid}'.")
                    continue
                accepted_decs.append(dict(dec))

            else:
                errors.append(f"Unsupported decision type '{dtype}' on '{mid}'.")

        valid_moments.append({
            "id": mid,
            "clip_id": cid,
            "category": cat,
            "quality_label": q_label,
            "uncertain": bool(moment.get("uncertain", False)),
            "evidence_segment_ids": ev_ids,
            "evidence_frame_ids": frm_ids,
            "reason": str(moment.get("reason") or "").strip()[:300],
            "editing_decisions": accepted_decs,
        })

    # Validate transitions
    raw_trs = raw_obj.get("transitions") or []
    if not isinstance(raw_trs, list):
        errors.append("'transitions' must be a JSON array.")
        raw_trs = []

    valid_transitions: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for t_idx, tr in enumerate(raw_trs[:40]):
        if not isinstance(tr, dict):
            continue
        unsafe_t = _scan_strings_safe(tr, f"transitions[{t_idx}]")
        if unsafe_t:
            errors.append(unsafe_t)
            continue
        extra_t = set(tr.keys()) - _ALLOWED_TRANSITION_KEYS
        if extra_t:
            errors.append(f"Transition #{t_idx} has disallowed field(s): {', '.join(sorted(extra_t))}.")
            continue
        if not permissions.transitions:
            errors.append("Transition skipped (transitions permission disabled).")
            continue
        fc = str(tr.get("from_clip_id") or "").strip()
        tc = str(tr.get("to_clip_id") or "").strip()
        if (fc, tc) not in adjacent_pairs:
            errors.append(f"Transition ({fc} -> {tc}) is not an adjacent clip boundary.")
            continue
        if (fc, tc) in seen_pairs:
            repairs.append(f"Deduplicated repeated transition ({fc} -> {tc}).")
            continue
        ttype = str(tr.get("transition_type") or "hard_cut").strip()
        if ttype not in tr_allow or ttype not in TRANSITION_REGISTRY:
            errors.append(f"Unsupported transition_type '{ttype}'.")
            continue
        spec = TRANSITION_REGISTRY[ttype]
        dur = int(tr.get("duration_ms", spec.default_duration_ms)) if _is_finite_num(tr.get("duration_ms", spec.default_duration_ms)) else -1
        if spec.overlaps and not (spec.min_duration_ms <= dur <= spec.max_duration_ms):
            errors.append(f"Transition '{ttype}' duration_ms ({dur}) outside [{spec.min_duration_ms}, {spec.max_duration_ms}].")
            continue
        seen_pairs.add((fc, tc))
        valid_transitions.append({
            "from_clip_id": fc,
            "to_clip_id": tc,
            "transition_type": ttype,
            "duration_ms": 0 if not spec.overlaps else dur,
            "reason": str(tr.get("reason") or "").strip()[:240],
        })

    return ParsedDirectorResponse(
        analysis_status=status,
        moments=tuple(valid_moments),
        transitions=tuple(valid_transitions),
        warnings=tuple(warnings),
        rejected_errors=tuple(errors),
        repairs=tuple(repairs),
    )
