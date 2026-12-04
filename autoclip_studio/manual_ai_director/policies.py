"""Phase 4 AI Comedy Director contracts, policies, budgets, state persistence, and response JSON schema."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..manual_editing_plan import (
    EFFECT_REGISTRY,
    ManualEditingPlan,
    OVERLAY_MODES,
    TRANSITION_REGISTRY,
    plan_from_dict,
    plan_to_dict,
)

PROMPT_VERSION = "4.0.0"
POLICY_VERSION = "4.0.0"
AI_RESPONSE_SCHEMA_VERSION = 1

DIRECTOR_MODES: tuple[str, ...] = ("manual", "text", "visual")
DIRECTOR_MODE_LABELS: dict[str, str] = {
    "manual": "Manual Editing (No AI)",
    "text": "AI Director: Text Context (Recommended)",
    "visual": "AI Director: Visual Context (Sampled Frames)",
}

MOMENT_CATEGORIES: tuple[str, ...] = (
    "setup",
    "build_up",
    "punchline",
    "reaction",
    "unexpected_reaction",
    "awkward_silence",
    "callback",
    "gameplay_failure",
    "celebration",
    "neutral",
)

QUALITY_LABELS: tuple[str, ...] = (
    "strong_match",
    "moderate_match",
    "uncertain",
    "review_recommended",
)

REGEN_CATEGORIES: tuple[str, ...] = (
    "all",
    "visual_effects",
    "subtitles",
    "sound_effects",
    "overlays",
    "transitions",
)

# Deterministic per-intensity editing budgets enforced OUTSIDE the LLM (Section 31)
DIRECTOR_BUDGET_BY_INTENSITY: dict[str, dict[str, Any]] = {
    "subtle": {
        "visual_fx_per_min": 4,
        "overlays_per_min": 1,
        "sfx_per_min": 3,
        "max_concurrent_visual_fx": 1,
        "max_concurrent_sfx": 1,
        "min_same_effect_spacing_ms": 3000,
        "max_consecutive_zooms": 1,
        "max_continuous_shake_ms": 700,
        "max_sfx_gain_db": -6.0,
        "max_zoom_scale": 1.25,
    },
    "balanced": {
        "visual_fx_per_min": 10,
        "overlays_per_min": 3,
        "sfx_per_min": 8,
        "max_concurrent_visual_fx": 2,
        "max_concurrent_sfx": 2,
        "min_same_effect_spacing_ms": 1800,
        "max_consecutive_zooms": 2,
        "max_continuous_shake_ms": 1200,
        "max_sfx_gain_db": -2.0,
        "max_zoom_scale": 1.50,
    },
    "energetic": {
        "visual_fx_per_min": 16,
        "overlays_per_min": 6,
        "sfx_per_min": 12,
        "max_concurrent_visual_fx": 3,
        "max_concurrent_sfx": 2,
        "min_same_effect_spacing_ms": 1200,
        "max_consecutive_zooms": 3,
        "max_continuous_shake_ms": 1800,
        "max_sfx_gain_db": 0.0,
        "max_zoom_scale": 1.80,
    },
}


@dataclass(frozen=True)
class DirectorBudgetConfig:
    max_input_tokens: int = 6000
    max_output_tokens: int = 2000
    max_requests: int = 4
    max_asset_candidates: int = 12
    max_sampled_frames: int = 9
    max_frames_per_candidate: int = 3
    max_repair_attempts: int = 1


@dataclass(frozen=True)
class DirectorPermissions:
    visual_effects: bool = True
    subtitle_enhancements: bool = True
    transitions: bool = True
    sound_effects: bool = True
    overlays: bool = True
    visual_frames_approved: bool = False


@dataclass(frozen=True)
class EventExplanation:
    event_id: str
    event_kind: str  # "fx" | "ov" | "au" | "tr" | "sub"
    clip_id: str | None
    moment_id: str
    category: str
    reason: str
    evidence_ids: tuple[str, ...] = ()
    evidence_quote: str = ""
    quality_label: str = "moderate_match"
    uncertain: bool = False


@dataclass(frozen=True)
class DirectorSnapshotMeta:
    project_id: str = ""
    source_signature: str = ""
    clip_revision: str = ""
    transcript_revision: str = ""
    composition_revision: int = 1
    provider: str = ""
    model: str = ""
    mode: str = "text"
    intensity: str = "balanced"
    prompt_version: str = PROMPT_VERSION
    policy_version: str = POLICY_VERSION
    asset_revision: str = ""


@dataclass(frozen=True)
class DirectorUsageStats:
    request_count: int = 0
    repair_count: int = 0
    cache_hits: int = 0
    estimated_input_tokens: int = 0
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    frames_sent: int = 0
    cost_note: str = "Provider-dependent (pricing not reported)"


@dataclass
class DirectorAnalysisState:
    """Persisted Phase 4 AI Comedy Director state attached to ManualProject (zero credentials/raw frames)."""

    status: str = "idle"  # idle | awaiting_review | approved | stale | failed | no_edits
    snapshot: DirectorSnapshotMeta = field(default_factory=DirectorSnapshotMeta)
    usage: DirectorUsageStats = field(default_factory=DirectorUsageStats)
    candidate_plan: ManualEditingPlan | None = None
    candidate_subtitle_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    approved_subtitle_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    explanations: dict[str, EventExplanation] = field(default_factory=dict)
    candidate_explanations: dict[str, EventExplanation] = field(default_factory=dict)
    moment_count: int = 0
    accepted_decisions: int = 0
    skipped_decisions: tuple[str, ...] = ()
    repairs_applied: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    last_error: str = ""

    def has_candidate(self) -> bool:
        return self.candidate_plan is not None and self.status == "awaiting_review"

    def clear_candidate(self) -> None:
        self.candidate_plan = None
        self.candidate_subtitle_overrides = {}
        self.candidate_explanations = {}
        if self.status == "awaiting_review":
            self.status = "approved" if self.explanations else "idle"


def explanation_to_dict(item: EventExplanation) -> dict[str, Any]:
    return {
        "event_id": item.event_id,
        "event_kind": item.event_kind,
        "clip_id": item.clip_id,
        "moment_id": item.moment_id,
        "category": item.category,
        "reason": item.reason,
        "evidence_ids": list(item.evidence_ids),
        "evidence_quote": item.evidence_quote,
        "quality_label": item.quality_label,
        "uncertain": item.uncertain,
    }


def explanation_from_dict(raw: Any) -> EventExplanation:
    if not isinstance(raw, dict):
        raise ValueError("Invalid AI explanation record.")
    return EventExplanation(
        event_id=str(raw.get("event_id") or ""),
        event_kind=str(raw.get("event_kind") or "fx"),
        clip_id=str(raw["clip_id"]) if raw.get("clip_id") is not None else None,
        moment_id=str(raw.get("moment_id") or ""),
        category=str(raw.get("category") or "neutral"),
        reason=str(raw.get("reason") or ""),
        evidence_ids=tuple(str(x) for x in (raw.get("evidence_ids") or ())),
        evidence_quote=str(raw.get("evidence_quote") or ""),
        quality_label=str(raw.get("quality_label") or "moderate_match"),
        uncertain=bool(raw.get("uncertain", False)),
    )


def director_state_to_dict(state: DirectorAnalysisState) -> dict[str, Any]:
    """Serialize Phase 4 DirectorAnalysisState cleanly (guaranteed zero secrets / raw image bytes)."""
    return {
        "status": state.status,
        "snapshot": {
            "project_id": state.snapshot.project_id,
            "source_signature": state.snapshot.source_signature,
            "clip_revision": state.snapshot.clip_revision,
            "transcript_revision": state.snapshot.transcript_revision,
            "composition_revision": state.snapshot.composition_revision,
            "provider": state.snapshot.provider,
            "model": state.snapshot.model,
            "mode": state.snapshot.mode,
            "intensity": state.snapshot.intensity,
            "prompt_version": state.snapshot.prompt_version,
            "policy_version": state.snapshot.policy_version,
            "asset_revision": state.snapshot.asset_revision,
        },
        "usage": {
            "request_count": state.usage.request_count,
            "repair_count": state.usage.repair_count,
            "cache_hits": state.usage.cache_hits,
            "estimated_input_tokens": state.usage.estimated_input_tokens,
            "prompt_tokens": state.usage.prompt_tokens,
            "output_tokens": state.usage.output_tokens,
            "total_tokens": state.usage.total_tokens,
            "frames_sent": state.usage.frames_sent,
            "cost_note": state.usage.cost_note,
        },
        "candidate_plan": plan_to_dict(state.candidate_plan) if state.candidate_plan is not None else None,
        "candidate_subtitle_overrides": dict(state.candidate_subtitle_overrides),
        "approved_subtitle_overrides": dict(state.approved_subtitle_overrides),
        "explanations": {k: explanation_to_dict(v) for k, v in state.explanations.items()},
        "candidate_explanations": {k: explanation_to_dict(v) for k, v in state.candidate_explanations.items()},
        "moment_count": state.moment_count,
        "accepted_decisions": state.accepted_decisions,
        "skipped_decisions": list(state.skipped_decisions),
        "repairs_applied": list(state.repairs_applied),
        "warnings": list(state.warnings),
        "last_error": state.last_error,
    }


def director_state_from_dict(raw: object) -> DirectorAnalysisState:
    if raw is None:
        return DirectorAnalysisState()
    if not isinstance(raw, dict):
        raise ValueError("Invalid director_state record.")
    snap_raw = raw.get("snapshot") if isinstance(raw.get("snapshot"), dict) else {}
    use_raw = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
    cand_raw = raw.get("candidate_plan")
    explanations = {
        str(k): explanation_from_dict(v)
        for k, v in (raw.get("explanations") or {}).items()
        if isinstance(v, dict)
    }
    cand_explanations = {
        str(k): explanation_from_dict(v)
        for k, v in (raw.get("candidate_explanations") or {}).items()
        if isinstance(v, dict)
    }
    return DirectorAnalysisState(
        status=str(raw.get("status") or "idle"),
        snapshot=DirectorSnapshotMeta(
            project_id=str(snap_raw.get("project_id") or ""),
            source_signature=str(snap_raw.get("source_signature") or ""),
            clip_revision=str(snap_raw.get("clip_revision") or ""),
            transcript_revision=str(snap_raw.get("transcript_revision") or ""),
            composition_revision=int(snap_raw.get("composition_revision", 1)),
            provider=str(snap_raw.get("provider") or ""),
            model=str(snap_raw.get("model") or ""),
            mode=str(snap_raw.get("mode") or "text"),
            intensity=str(snap_raw.get("intensity") or "balanced"),
            prompt_version=str(snap_raw.get("prompt_version") or PROMPT_VERSION),
            policy_version=str(snap_raw.get("policy_version") or POLICY_VERSION),
            asset_revision=str(snap_raw.get("asset_revision") or ""),
        ),
        usage=DirectorUsageStats(
            request_count=int(use_raw.get("request_count", 0)),
            repair_count=int(use_raw.get("repair_count", 0)),
            cache_hits=int(use_raw.get("cache_hits", 0)),
            estimated_input_tokens=int(use_raw.get("estimated_input_tokens", 0)),
            prompt_tokens=use_raw.get("prompt_tokens"),
            output_tokens=use_raw.get("output_tokens"),
            total_tokens=use_raw.get("total_tokens"),
            frames_sent=int(use_raw.get("frames_sent", 0)),
            cost_note=str(use_raw.get("cost_note") or "Provider-dependent (pricing not reported)"),
        ),
        candidate_plan=plan_from_dict(cand_raw) if cand_raw is not None else None,
        candidate_subtitle_overrides=dict(raw.get("candidate_subtitle_overrides") or {}),
        approved_subtitle_overrides=dict(raw.get("approved_subtitle_overrides") or {}),
        explanations=explanations,
        candidate_explanations=cand_explanations,
        moment_count=int(raw.get("moment_count", 0)),
        accepted_decisions=int(raw.get("accepted_decisions", 0)),
        skipped_decisions=tuple(str(x) for x in (raw.get("skipped_decisions") or ())),
        repairs_applied=tuple(str(x) for x in (raw.get("repairs_applied") or ())),
        warnings=tuple(str(x) for x in (raw.get("warnings") or ())),
        last_error=str(raw.get("last_error") or ""),
    )


def export_ai_response_schema() -> dict[str, Any]:
    """Derive the authoritative JSON Schema for AI Comedy Director responses directly from registries."""
    from ..manual_subtitles import SUBTITLE_ANIMATIONS

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "AutoClipStudioDirectorResponse",
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version", "analysis_status", "moments", "transitions"],
        "properties": {
            "schema_version": {"type": "integer", "const": AI_RESPONSE_SCHEMA_VERSION},
            "composition_revision": {"type": "integer", "minimum": 1},
            "analysis_status": {"type": "string", "enum": ["complete", "no_edits", "partial"]},
            "moments": {
                "type": "array",
                "maxItems": 80,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["id", "clip_id", "category", "evidence_segment_ids", "reason", "editing_decisions"],
                    "properties": {
                        "id": {"type": "string", "minLength": 1, "maxLength": 64},
                        "clip_id": {"type": "string", "minLength": 1, "maxLength": 64},
                        "category": {"type": "string", "enum": list(MOMENT_CATEGORIES)},
                        "quality_label": {"type": "string", "enum": list(QUALITY_LABELS)},
                        "uncertain": {"type": "boolean"},
                        "evidence_segment_ids": {
                            "type": "array",
                            "items": {"type": "string", "minLength": 1, "maxLength": 64},
                        },
                        "evidence_frame_ids": {
                            "type": "array",
                            "items": {"type": "string", "minLength": 1, "maxLength": 64},
                        },
                        "reason": {"type": "string", "maxLength": 300},
                        "editing_decisions": {
                            "type": "array",
                            "maxItems": 12,
                            "items": {
                                "type": "object",
                                "additionalProperties": False,
                                "required": ["type"],
                                "properties": {
                                    "type": {
                                        "type": "string",
                                        "enum": ["visual_effect", "overlay", "audio_effect", "caption_override"],
                                    },
                                    "effect_id": {"type": "string", "enum": list(EFFECT_REGISTRY.keys())},
                                    "asset_id": {"type": "string", "maxLength": 64},
                                    "caption_id": {"type": "string", "maxLength": 64},
                                    "anchor_segment_id": {"type": "string", "maxLength": 64},
                                    "offset_ms": {"type": "integer", "minimum": -2000, "maximum": 2000},
                                    "start_ms": {"type": "integer", "minimum": 0},
                                    "duration_ms": {"type": "integer", "minimum": 40, "maximum": 15000},
                                    "mode": {"type": "string", "enum": list(OVERLAY_MODES)},
                                    "x_norm": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                                    "y_norm": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                                    "scale": {"type": "number", "minimum": 0.05, "maximum": 2.0},
                                    "opacity": {"type": "number", "minimum": 0.05, "maximum": 1.0},
                                    "gain_db": {"type": "number", "minimum": -40.0, "maximum": 12.0},
                                    "ducking_enabled": {"type": "boolean"},
                                    "params": {"type": "object"},
                                    "animation": {"type": "string", "enum": list(SUBTITLE_ANIMATIONS)},
                                    "emphasis_words": {"type": "array", "items": {"type": "string", "maxLength": 64}},
                                    "uppercase": {"type": "boolean"},
                                    "scale_override": {"type": "number", "minimum": 0.85, "maximum": 1.45},
                                    "glow_override": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                                },
                            },
                        },
                    },
                },
            },
            "transitions": {
                "type": "array",
                "maxItems": 40,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["from_clip_id", "to_clip_id", "transition_type"],
                    "properties": {
                        "from_clip_id": {"type": "string", "minLength": 1, "maxLength": 64},
                        "to_clip_id": {"type": "string", "minLength": 1, "maxLength": 64},
                        "transition_type": {"type": "string", "enum": list(TRANSITION_REGISTRY.keys())},
                        "duration_ms": {"type": "integer", "minimum": 0, "maximum": 2000},
                        "reason": {"type": "string", "maxLength": 240},
                    },
                },
            },
            "warnings": {"type": "array", "items": {"type": "string", "maxLength": 240}},
        },
    }
