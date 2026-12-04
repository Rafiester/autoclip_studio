"""Editing plan compiler, deterministic budget & flash-safety enforcer, deduplicator, and locked-event protector.

Guarantees:
  - Compiles validated AI decisions ONLY into authoritative Phase 3 ManualEditingPlan + Phase 2 SubtitleEvent overrides.
  - NEVER overwrites or deletes user-locked (`locked=True`) or manual (`origin="manual"`) events.
  - Independently enforces per-intensity budgets (`DIRECTOR_BUDGET_BY_INTENSITY`) and flash safety outside the LLM.
  - Runs authoritative Phase 3 `validate_editing_plan()` (Stage B) on every compiled candidate plan.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
from typing import TYPE_CHECKING, Any, Mapping
from uuid import uuid4

from ..manual_assets import AssetLibrary
from ..manual_editing_plan import (
    AudioEffectEvent,
    EFFECT_BUDGET,
    EFFECT_REGISTRY,
    ManualEditingPlan,
    OverlayEvent,
    TRANSITION_REGISTRY,
    TransitionEvent,
    VisualEffectEvent,
    create_effect_event,
    plan_from_dict,
    plan_to_dict,
    validate_editing_plan,
)
from ..manual_subtitles import EmphasisSpan
from .parser_validator import ParsedDirectorResponse
from .policies import (
    DIRECTOR_BUDGET_BY_INTENSITY,
    EventExplanation,
)

if TYPE_CHECKING:
    from ..manual_project import ManualProject


@dataclass(frozen=True)
class CompiledDirectorOutput:
    candidate_plan: ManualEditingPlan
    subtitle_overrides: dict[str, dict[str, Any]]
    explanations: dict[str, EventExplanation]
    moment_count: int
    accepted_decisions: int
    skipped_decisions: tuple[str, ...]
    repairs_applied: tuple[str, ...]
    warnings: tuple[str, ...]


def _clone_plan(plan: ManualEditingPlan) -> ManualEditingPlan:
    return plan_from_dict(plan_to_dict(plan))


def _overlaps(s1: int, e1: int, s2: int, e2: int) -> bool:
    return s1 < e2 and s2 < e1


def compile_director_plan(
    project: ManualProject,
    parsed: ParsedDirectorResponse,
    *,
    asset_library: AssetLibrary | None = None,
    capabilities: Any = None,
    target_clip_id: str | None = None,
    regen_category: str = "all",
    replace_unlocked_ai: bool = True,
) -> CompiledDirectorOutput:
    """Compile validated Stage A decisions into a Stage B-validated Phase 3 candidate plan."""
    base_plan = _clone_plan(project.editing_plan)
    intensity = base_plan.intensity if base_plan.intensity in DIRECTOR_BUDGET_BY_INTENSITY else "balanced"
    budget = DIRECTOR_BUDGET_BY_INTENSITY[intensity]

    clip_map = {c.id: c for c in project.clips}
    seg_lookup: dict[str, dict[str, Any]] = {}
    for ev in project.subtitles.events:
        seg_lookup[ev.id] = {"clip_id": ev.clip_id, "start_ms": ev.start_ms, "end_ms": ev.end_ms, "text": ev.text}
    for rec in project.subtitles.transcripts:
        for seg in rec.segments:
            seg_lookup.setdefault(seg.id, {"clip_id": rec.clip_id, "start_ms": seg.start_ms, "end_ms": seg.end_ms, "text": seg.text})

    def _keep_existing(ev: Any, cat: str) -> bool:
        # ALWAYS preserve locked events and manually authored events!
        if getattr(ev, "locked", False) or getattr(ev, "origin", "manual") != "ai":
            return True
        if not replace_unlocked_ai:
            return True
        if regen_category != "all" and regen_category != cat:
            return True
        if target_clip_id is not None and getattr(ev, "clip_id", None) != target_clip_id:
            return True
        return False

    kept_fx = [e for e in base_plan.effects if _keep_existing(e, "visual_effects")]
    kept_ov = [o for o in base_plan.overlays if _keep_existing(o, "overlays")]
    kept_au = [a for a in base_plan.audio_events if _keep_existing(a, "sound_effects")]
    kept_tr = [
        t for t in base_plan.transitions
        if t.locked or t.origin != "ai" or not replace_unlocked_ai or (regen_category not in {"all", "transitions"})
        or (target_clip_id is not None and target_clip_id not in {t.from_clip_id, t.to_clip_id})
    ]

    explanations: dict[str, EventExplanation] = {
        k: v for k, v in project.director_state.explanations.items()
        if k in {e.id for e in kept_fx} | {o.id for o in kept_ov} | {a.id for a in kept_au} | {t.id for t in kept_tr}
    }
    sub_overrides: dict[str, dict[str, Any]] = dict(project.director_state.approved_subtitle_overrides)
    if replace_unlocked_ai and regen_category in {"all", "subtitles"}:
        if target_clip_id is None:
            sub_overrides.clear()
        else:
            for cap_id in list(sub_overrides):
                if seg_lookup.get(cap_id, {}).get("clip_id") == target_clip_id:
                    sub_overrides.pop(cap_id, None)

    skipped: list[str] = list(parsed.rejected_errors)
    repairs: list[str] = list(parsed.repairs)
    warnings: list[str] = list(parsed.warnings)
    accepted = 0

    # Per-project rate budgets proportional to selected duration (at least 1 minute minimum floor)
    selected_minutes = max(0.5, sum(c.duration_ms for c in project.clips) / 60_000.0)
    max_total_fx = max(1, math.ceil(budget["visual_fx_per_min"] * selected_minutes))
    max_total_ov = max(1, math.ceil(budget["overlays_per_min"] * selected_minutes))
    max_total_au = max(1, math.ceil(budget["sfx_per_min"] * selected_minutes))

    zoom_streak = 0
    last_fx_end_by_type: dict[tuple[str, str], int] = {}
    for existing in kept_fx:
        if existing.clip_id:
            key = (existing.clip_id, existing.effect_type)
            last_fx_end_by_type[key] = max(last_fx_end_by_type.get(key, -10_000), existing.end_ms)

    # Compile moments & their editing decisions
    for moment in parsed.moments:
        mid = moment["id"]
        cid = moment["clip_id"]
        if target_clip_id is not None and cid != target_clip_id:
            continue
        clip = clip_map.get(cid)
        if clip is None:
            continue
        ev_ids = tuple(moment.get("evidence_segment_ids") or ())
        quote = ""
        if ev_ids and ev_ids[0] in seg_lookup:
            quote = str(seg_lookup[ev_ids[0]]["text"])[:140]
        primary_sub_id = ev_ids[0] if ev_ids else None

        for dec in moment.get("editing_decisions", ()):
            dtype = dec["type"]

            # 1. Visual Effects
            if dtype == "visual_effect":
                if regen_category not in {"all", "visual_effects"}:
                    continue
                if len(kept_fx) >= max_total_fx:
                    skipped.append(f"Visual effect '{dec['effect_id']}' ({mid}) skipped: intensity budget ({max_total_fx}) reached.")
                    continue
                fx_id = dec["effect_id"]
                spec = EFFECT_REGISTRY[fx_id]
                anchor_seg = str(dec.get("anchor_segment_id") or "").strip()
                if dec.get("start_ms") is not None:
                    start_ms = int(dec["start_ms"])
                elif anchor_seg in seg_lookup:
                    start_ms = max(0, int(seg_lookup[anchor_seg]["start_ms"]) + int(dec.get("offset_ms", 0)))
                else:
                    skipped.append(f"Visual effect '{fx_id}' ({mid}) had no resolvable timestamp.")
                    continue
                dur_ms = int(dec.get("duration_ms", spec.default_duration_ms))
                if start_ms + dur_ms > clip.duration_ms:
                    clipped = clip.duration_ms - start_ms
                    if clipped >= spec.min_duration_ms:
                        dur_ms = clipped
                        repairs.append(f"Trimmed '{fx_id}' ({mid}) duration to {dur_ms} ms to fit clip end.")
                    else:
                        skipped.append(f"Visual effect '{fx_id}' ({mid}) extends past clip end.")
                        continue

                params = dict(dec.get("params") or {})
                # Enforce intensity-specific safety caps outside the LLM
                if fx_id in {"punch_zoom", "spotlight_zoom"}:
                    if zoom_streak >= budget["max_consecutive_zooms"]:
                        skipped.append(f"Zoom '{fx_id}' ({mid}) skipped: max consecutive zooms ({budget['max_consecutive_zooms']}).")
                        continue
                    if "scale" in params and float(params["scale"]) > budget["max_zoom_scale"]:
                        params["scale"] = budget["max_zoom_scale"]
                        repairs.append(f"Capped '{fx_id}' zoom scale to {budget['max_zoom_scale']} for '{intensity}' intensity.")
                if fx_id == "screen_shake" and dur_ms > budget["max_continuous_shake_ms"]:
                    dur_ms = int(budget["max_continuous_shake_ms"])
                    repairs.append(f"Capped screen_shake ({mid}) to {dur_ms} ms for motion safety.")
                if fx_id == "flash":
                    max_op = EFFECT_BUDGET["reduced_flash_max_opacity"] if base_plan.reduced_flash else EFFECT_BUDGET["max_flash_opacity"]
                    if float(params.get("opacity", 0.55)) > max_op:
                        params["opacity"] = max_op
                        repairs.append(f"Capped flash opacity ({mid}) to {max_op} for flash safety.")

                # Check minimum same-effect spacing & duplicate overlap
                prev_end = last_fx_end_by_type.get((cid, fx_id), -100_000)
                if start_ms - prev_end < budget["min_same_effect_spacing_ms"]:
                    skipped.append(f"Visual effect '{fx_id}' ({mid}) skipped: too close to previous '{fx_id}' (<{budget['min_same_effect_spacing_ms']} ms).")
                    continue

                # Check flash spacing against ALL existing flashes in clip
                if fx_id == "flash":
                    if any(
                        e.effect_type == "flash" and e.clip_id == cid and abs(start_ms - e.end_ms) < EFFECT_BUDGET["min_flash_spacing_ms"]
                        for e in kept_fx
                    ):
                        skipped.append(f"Flash ({mid}) skipped: violates {EFFECT_BUDGET['min_flash_spacing_ms']} ms flash safety spacing.")
                        continue

                # Check conflict group & concurrent limit against kept events (protecting locked/manual!)
                concurrent_count = 0
                conflict = False
                for existing in kept_fx:
                    if existing.clip_id != cid or not existing.enabled:
                        continue
                    if _overlaps(start_ms, start_ms + dur_ms, existing.start_ms, existing.end_ms):
                        concurrent_count += 1
                        ex_spec = EFFECT_REGISTRY.get(existing.effect_type)
                        if spec.conflict_group and ex_spec and ex_spec.conflict_group == spec.conflict_group:
                            conflict = True
                            break
                if conflict:
                    skipped.append(f"Visual effect '{fx_id}' ({mid}) skipped: conflicts with existing overlapping '{spec.conflict_group}' event.")
                    continue
                if concurrent_count >= budget["max_concurrent_visual_fx"]:
                    skipped.append(f"Visual effect '{fx_id}' ({mid}) skipped: exceeds max concurrent visual FX ({budget['max_concurrent_visual_fx']}).")
                    continue

                fx_ev = create_effect_event(
                    fx_id, cid, start_ms, duration_ms=dur_ms, intensity=intensity,
                    params=params, origin="ai", subtitle_event_id=primary_sub_id,
                )
                kept_fx.append(fx_ev)
                last_fx_end_by_type[(cid, fx_id)] = fx_ev.end_ms
                zoom_streak = zoom_streak + 1 if fx_id in {"punch_zoom", "spotlight_zoom"} else 0
                explanations[fx_ev.id] = EventExplanation(
                    event_id=fx_ev.id, event_kind="fx", clip_id=cid, moment_id=mid,
                    category=moment["category"], reason=moment["reason"],
                    evidence_ids=ev_ids, evidence_quote=quote,
                    quality_label=moment["quality_label"], uncertain=moment["uncertain"],
                )
                accepted += 1

            # 2. Overlays & Memes
            elif dtype == "overlay":
                if regen_category not in {"all", "overlays"}:
                    continue
                if len(kept_ov) >= max_total_ov:
                    skipped.append(f"Overlay '{dec['asset_id']}' ({mid}) skipped: intensity budget ({max_total_ov}) reached.")
                    continue
                start_ms = int(dec["start_ms"])
                dur_ms = min(int(dec.get("duration_ms", 900)), max(80, clip.duration_ms - start_ms))
                if start_ms + dur_ms > clip.duration_ms or dur_ms < 80:
                    skipped.append(f"Overlay '{dec['asset_id']}' ({mid}) does not fit clip bounds.")
                    continue
                # Deduplicate overlapping identical asset
                if any(
                    o.clip_id == cid and o.asset_id == dec["asset_id"] and _overlaps(start_ms, start_ms + dur_ms, o.start_ms, o.end_ms)
                    for o in kept_ov
                ):
                    repairs.append(f"Deduplicated overlapping overlay '{dec['asset_id']}' ({mid}).")
                    continue
                ov_ev = OverlayEvent(
                    id=f"ov_{uuid4().hex[:12]}",
                    asset_id=str(dec["asset_id"]),
                    clip_id=cid,
                    start_ms=start_ms,
                    duration_ms=dur_ms,
                    mode=str(dec.get("mode") or "reaction"),
                    x_norm=float(dec.get("x_norm", 0.78)),
                    y_norm=float(dec.get("y_norm", 0.24)),
                    scale=float(dec.get("scale", 0.24)),
                    opacity=float(dec.get("opacity", 0.95)),
                    origin="ai",
                    locked=False,
                    subtitle_event_id=primary_sub_id,
                )
                kept_ov.append(ov_ev)
                explanations[ov_ev.id] = EventExplanation(
                    event_id=ov_ev.id, event_kind="ov", clip_id=cid, moment_id=mid,
                    category=moment["category"], reason=moment["reason"],
                    evidence_ids=ev_ids, evidence_quote=quote,
                    quality_label=moment["quality_label"], uncertain=moment["uncertain"],
                )
                accepted += 1

            # 3. Sound Effects
            elif dtype == "audio_effect":
                if regen_category not in {"all", "sound_effects"}:
                    continue
                if len(kept_au) >= max_total_au:
                    skipped.append(f"SFX '{dec['asset_id']}' ({mid}) skipped: intensity budget ({max_total_au}) reached.")
                    continue
                start_ms = int(dec["start_ms"])
                gain_db = float(dec.get("gain_db", -6.0))
                if gain_db > budget["max_sfx_gain_db"]:
                    gain_db = float(budget["max_sfx_gain_db"])
                    repairs.append(f"Capped SFX '{dec['asset_id']}' gain to {gain_db} dB for headroom.")
                # Enforce max concurrent SFX & deduplicate same SFX within 400 ms
                concurrent_sfx = sum(
                    1 for a in kept_au if a.clip_id == cid and abs(a.start_ms - start_ms) < 500
                )
                if concurrent_sfx >= budget["max_concurrent_sfx"]:
                    skipped.append(f"SFX '{dec['asset_id']}' ({mid}) skipped: exceeds concurrent SFX limit ({budget['max_concurrent_sfx']}).")
                    continue
                if any(a.clip_id == cid and a.asset_id == dec["asset_id"] and abs(a.start_ms - start_ms) < 400 for a in kept_au):
                    repairs.append(f"Deduplicated nearby SFX '{dec['asset_id']}' ({mid}).")
                    continue
                au_ev = AudioEffectEvent(
                    id=f"sfx_{uuid4().hex[:12]}",
                    asset_id=str(dec["asset_id"]),
                    clip_id=cid,
                    start_ms=start_ms,
                    gain_db=gain_db,
                    ducking_enabled=bool(dec.get("ducking_enabled", False)),
                    origin="ai",
                    locked=False,
                    subtitle_event_id=primary_sub_id,
                )
                kept_au.append(au_ev)
                explanations[au_ev.id] = EventExplanation(
                    event_id=au_ev.id, event_kind="au", clip_id=cid, moment_id=mid,
                    category=moment["category"], reason=moment["reason"],
                    evidence_ids=ev_ids, evidence_quote=quote,
                    quality_label=moment["quality_label"], uncertain=moment["uncertain"],
                )
                accepted += 1

            # 4. Non-destructive Phase 2 Caption Styling Overrides (NEVER edits spoken text!)
            elif dtype == "caption_override":
                if regen_category not in {"all", "subtitles"}:
                    continue
                cap_id = str(dec["caption_id"])
                ov_dict: dict[str, Any] = {}
                if dec.get("animation"):
                    ov_dict["animation"] = str(dec["animation"])
                if dec.get("emphasis_words") and isinstance(dec["emphasis_words"], list):
                    ov_dict["emphasis_words"] = [str(w).strip() for w in dec["emphasis_words"][:6] if str(w).strip()]
                if dec.get("uppercase") is not None:
                    ov_dict["uppercase"] = bool(dec["uppercase"])
                if dec.get("scale_override") is not None:
                    ov_dict["scale"] = float(dec["scale_override"])
                if dec.get("glow_override") is not None:
                    ov_dict["glow_intensity"] = float(dec["glow_override"])
                if ov_dict:
                    sub_overrides[cap_id] = ov_dict
                    explanations[f"sub:{cap_id}"] = EventExplanation(
                        event_id=f"sub:{cap_id}", event_kind="sub", clip_id=cid, moment_id=mid,
                        category=moment["category"], reason=moment["reason"],
                        evidence_ids=ev_ids, evidence_quote=quote,
                        quality_label=moment["quality_label"], uncertain=moment["uncertain"],
                    )
                    accepted += 1

    # 5. Transitions (protect locked/manual boundaries!)
    if regen_category in {"all", "transitions"}:
        protected_pairs = {(t.from_clip_id, t.to_clip_id) for t in kept_tr}
        for tr in parsed.transitions:
            pair = (tr["from_clip_id"], tr["to_clip_id"])
            if pair in protected_pairs:
                skipped.append(f"Transition {pair[0][:6]}->{pair[1][:6]} skipped: protected manual/locked boundary.")
                continue
            if target_clip_id is not None and target_clip_id not in pair:
                continue
            ttype = tr["transition_type"]
            tr_ev = TransitionEvent(
                id=f"tr_{uuid4().hex[:12]}",
                from_clip_id=pair[0],
                to_clip_id=pair[1],
                transition_type=ttype,
                duration_ms=int(tr["duration_ms"]),
                audio_crossfade=(ttype != "hard_cut"),
                enabled=(ttype != "hard_cut"),
                origin="ai",
                locked=False,
            )
            kept_tr.append(tr_ev)
            base_plan.apply_transition_to_all = False
            explanations[tr_ev.id] = EventExplanation(
                event_id=tr_ev.id, event_kind="tr", clip_id=pair[0], moment_id="transition",
                category="transition", reason=tr.get("reason") or f"AI recommended {ttype}",
                evidence_ids=(), evidence_quote="", quality_label="moderate_match",
            )
            accepted += 1

    base_plan.effects = tuple(kept_fx)
    base_plan.overlays = tuple(kept_ov)
    base_plan.audio_events = tuple(kept_au)
    base_plan.transitions = tuple(kept_tr)
    base_plan.bump_revision()

    # Stage B — Authoritative Phase 3 Validator check (drop any AI event that still fails renderer rules!)
    probe_proj = replace(project, editing_plan=base_plan)
    report = validate_editing_plan(probe_proj, asset_library=asset_library, capabilities=capabilities)
    if not report.valid:
        bad_event_ids = {i.event_id for i in report.errors if i.event_id}
        bad_clip_ids = {i.clip_id for i in report.errors if i.code == "three_way_transition_overlap" and i.clip_id}
        if bad_event_ids or bad_clip_ids:
            for err in report.errors:
                skipped.append(f"Stage B validator rejected: {err.message}")
            base_plan.effects = tuple(e for e in base_plan.effects if not (e.origin == "ai" and e.id in bad_event_ids))
            base_plan.overlays = tuple(o for o in base_plan.overlays if not (o.origin == "ai" and o.id in bad_event_ids))
            base_plan.audio_events = tuple(a for a in base_plan.audio_events if not (a.origin == "ai" and a.id in bad_event_ids))
            base_plan.transitions = tuple(
                t for t in base_plan.transitions
                if not (t.origin == "ai" and (t.id in bad_event_ids or t.from_clip_id in bad_clip_ids or t.to_clip_id in bad_clip_ids))
            )
            for bid in bad_event_ids:
                explanations.pop(bid, None)

    return CompiledDirectorOutput(
        candidate_plan=base_plan,
        subtitle_overrides=sub_overrides,
        explanations=explanations,
        moment_count=len(parsed.moments),
        accepted_decisions=accepted,
        skipped_decisions=tuple(skipped),
        repairs_applied=tuple(repairs),
        warnings=tuple(warnings),
    )


def apply_subtitle_overrides_non_destructively(
    project: ManualProject,
    overrides: Mapping[str, Mapping[str, Any]],
) -> int:
    """Apply AI subtitle emphasis/animation overrides without ever mutating `original_text` or `text`."""
    if not overrides or not project.subtitles.events:
        return 0
    changed = 0
    updated_events = []
    for ev in project.subtitles.events:
        ov = overrides.get(ev.id)
        if not ov:
            updated_events.append(ev)
            continue
        new_anim = str(ov.get("animation") or ev.animation)
        new_local = dict(ev.local_overrides)
        if "uppercase" in ov:
            new_local["uppercase"] = bool(ov["uppercase"])
        if "scale" in ov:
            new_local["scale"] = float(ov["scale"])
        if "glow_intensity" in ov:
            new_local["glow_intensity"] = float(ov["glow_intensity"])
        # Match requested emphasis_words to word indices non-destructively
        new_emph = list(ev.emphasis)
        req_words = {str(w).strip().casefold() for w in (ov.get("emphasis_words") or ()) if str(w).strip()}
        if req_words:
            tokens = ev.text.split()
            for idx, tok in enumerate(tokens):
                clean_tok = tok.strip(".,!?;:\"'()").casefold()
                if clean_tok in req_words:
                    if not any(s.start_word <= idx <= s.end_word for s in new_emph):
                        new_emph.append(EmphasisSpan(idx, idx, scale=1.18, glow=True))
        updated_events.append(
            replace(ev, animation=new_anim, emphasis=tuple(new_emph), local_overrides=new_local)
        )
        changed += 1
    project.subtitles.events = tuple(updated_events)
    return changed
