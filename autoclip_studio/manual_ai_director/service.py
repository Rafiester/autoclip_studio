"""High-level AI Comedy Director orchestrator service (Phase 4).

Orchestrates:
  Selected Clips -> Context Builder (text + lightweight audio + optional approved visual frames)
  -> Bounded Chunking & Cache -> Provider Request (with bounded repair)
  -> Stage A Validation -> Plan Compiler & Budget Enforcement -> Stage B Phase 3 Validation
  -> Candidate Plan (review-first) OR Approved Auto-Apply.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import json
from typing import TYPE_CHECKING, Any

from ..diagnostics import LOG
from ..manual_assets import AssetLibrary
from ..manual_editing_plan import (
    ManualEditingPlan,
    plan_from_dict,
    plan_to_dict,
    validate_editing_plan,
)
from ..manual_ffmpeg_compiler import discover_ffmpeg_capabilities
from ..process import CancelledError, ProcessManager

if TYPE_CHECKING:
    from ..manual_project import ClipRange, ManualProject
from .cache import DirectorAnalysisCache
from .compiler import (
    CompiledDirectorOutput,
    apply_subtitle_overrides_non_destructively,
    compile_director_plan,
)
from .context_builder import (
    SampledFrame,
    build_capability_subset,
    build_director_context,
    compute_project_revisions,
    estimate_tokens_conservative,
    make_snapshot_meta,
    pick_visual_candidate_points,
    sample_candidate_frames,
    shortlist_assets,
)
from .parser_validator import (
    ParsedDirectorResponse,
    parse_director_json,
    validate_ai_response,
)
from .policies import (
    DIRECTOR_BUDGET_BY_INTENSITY,
    DirectorAnalysisState,
    DirectorBudgetConfig,
    DirectorPermissions,
    DirectorSnapshotMeta,
    DirectorUsageStats,
    POLICY_VERSION,
    PROMPT_VERSION,
)
from .prompts import build_director_messages, build_repair_messages
from .provider_adapter import DirectorProviderAdapter


def is_snapshot_stale(
    project: ManualProject,
    snapshot: DirectorSnapshotMeta,
    asset_library: AssetLibrary | None = None,
) -> bool:
    """Detect whether project source, clips, or transcripts changed since analysis snapshot was captured."""
    if not snapshot.project_id:
        return False
    if snapshot.project_id != project.id:
        return True
    revs = compute_project_revisions(project, asset_library)
    return (
        snapshot.source_signature != revs["source_signature"]
        or snapshot.clip_revision != revs["clip_revision"]
        or snapshot.transcript_revision != revs["transcript_revision"]
    )


def permissions_from_project(project: ManualProject) -> DirectorPermissions:
    d = project.editing.director
    return DirectorPermissions(
        visual_effects=bool(d.allow_visual_effects),
        subtitle_enhancements=bool(d.allow_subtitles and project.editing.subtitles.enabled),
        transitions=bool(d.allow_transitions),
        sound_effects=bool(d.allow_sfx),
        overlays=bool(d.allow_overlays),
        visual_frames_approved=bool(d.mode == "visual" and d.allow_visual_frames),
    )


def budget_from_project(project: ManualProject) -> DirectorBudgetConfig:
    d = project.editing.director
    return DirectorBudgetConfig(
        max_input_tokens=max(1500, min(64_000, int(d.max_input_tokens))),
        max_output_tokens=max(400, min(8192, int(d.max_output_tokens))),
        max_requests=max(1, min(12, int(d.max_requests))),
        max_asset_candidates=12,
        max_sampled_frames=max(0, min(12, int(d.max_sampled_frames))),
        max_frames_per_candidate=3,
        max_repair_attempts=max(0, min(2, int(d.max_repair_attempts))),
    )


def approve_candidate_plan(project: ManualProject) -> bool:
    """Commit the validated candidate AI plan onto `project.editing_plan` + non-destructive subtitle overrides."""
    state = project.director_state
    if state.candidate_plan is None:
        return False
    committed = plan_from_dict(plan_to_dict(state.candidate_plan))
    project.editing_plan = committed
    if state.candidate_subtitle_overrides:
        apply_subtitle_overrides_non_destructively(project, state.candidate_subtitle_overrides)
        state.approved_subtitle_overrides = dict(state.candidate_subtitle_overrides)
    state.explanations = dict(state.candidate_explanations)
    state.candidate_plan = None
    state.candidate_subtitle_overrides = {}
    state.candidate_explanations = {}
    state.status = "no_edits" if state.accepted_decisions == 0 else "approved"
    return True


def reject_candidate_plan(project: ManualProject) -> bool:
    """Discard unapproved candidate AI plan without mutating the user's current approved plan."""
    state = project.director_state
    if state.candidate_plan is None:
        return False
    state.clear_candidate()
    return True


class AIComedyDirectorService:
    """Stateless orchestrator for AI Comedy Director analysis, caching, validation, and compilation."""

    def __init__(
        self,
        *,
        asset_library: AssetLibrary | None = None,
        cache: DirectorAnalysisCache | None = None,
        capabilities: Any = None,
    ) -> None:
        self.assets = asset_library
        self.cache = cache or DirectorAnalysisCache()
        self._capabilities = capabilities

    def _get_assets(self) -> AssetLibrary:
        if self.assets is None:
            self.assets = AssetLibrary()
        return self.assets

    def _get_caps(self, manager: ProcessManager):
        if self._capabilities is not None:
            return self._capabilities
        return discover_ffmpeg_capabilities(manager)

    def _chunk_clips(
        self,
        clips: tuple[ClipRange, ...],
        full_ctx: dict[str, Any],
        max_input_tokens: int,
    ) -> list[tuple[ClipRange, ...]]:
        """Group clips into bounded chunks along clip boundaries (never splitting a clip mid-joke)."""
        if not clips:
            return []
        clip_chars = {
            c["clip_id"]: len(json.dumps(c, ensure_ascii=False))
            for c in full_ctx.get("clips", ())
        }
        budget_chars = max(3000, int((max_input_tokens - 1400) * 3.5))
        chunks: list[list[ClipRange]] = []
        current: list[ClipRange] = []
        acc = 0
        for clip in clips:
            sz = clip_chars.get(clip.id, 400)
            if current and acc + sz > budget_chars:
                chunks.append(current)
                current = [clip]
                acc = sz
            else:
                current.append(clip)
                acc += sz
        if current:
            chunks.append(current)
        return [tuple(ch) for ch in chunks]

    def generate_plan(
        self,
        project: ManualProject,
        provider: DirectorProviderAdapter,
        manager: ProcessManager,
        *,
        progress: Callable[[int, str], None] | None = None,
        mode: str | None = None,
        permissions: DirectorPermissions | None = None,
        budget: DirectorBudgetConfig | None = None,
        target_clip_id: str | None = None,
        regen_category: str = "all",
        replace_unlocked_ai: bool = True,
        use_cache: bool = True,
        auto_apply: bool = False,
        include_audio_features: bool = True,
    ) -> DirectorAnalysisState:
        """Run bounded, privacy-safe AI Director analysis and store validated candidate (or approved) plan."""
        def _prog(pct: int, msg: str) -> None:
            if progress:
                progress(pct, msg)

        manager.check_cancelled()
        if not project.source or not project.clips:
            raise ValueError("Select at least one clip before running AI Comedy Director.")

        active_mode = (mode or project.editing.director.mode or "text").strip().lower()
        if active_mode == "manual":
            raise ValueError("AI Comedy Director is set to Manual Editing mode (no AI requests).")

        perms = permissions or permissions_from_project(project)
        bcfg = budget or budget_from_project(project)
        assets = self._get_assets()
        caps = self._get_caps(manager)
        prov_caps = provider.capabilities()

        # Privacy & modality guard: visual mode requires BOTH user consent AND model vision support
        use_visual = active_mode == "visual"
        if use_visual and not perms.visual_frames_approved:
            raise ValueError(
                "Visual Context mode requires explicit user approval before sending sampled video frames. "
                "Approve frame transmission or switch to Text Context mode."
            )
        if use_visual and not prov_caps.supports_vision:
            use_visual = False
            active_mode = "text"

        target_clips = (
            tuple(c for c in project.clips if c.id == target_clip_id)
            if target_clip_id else tuple(project.clips)
        )
        if not target_clips:
            raise ValueError("Target clip not found for AI Director analysis.")

        snapshot = make_snapshot_meta(
            project,
            provider=provider.provider_name,
            model=provider.model_name,
            mode=active_mode,
            intensity=project.editing_plan.intensity,
            asset_library=assets,
        )

        _prog(8, "Preparing selected clip context & lightweight audio features")
        full_ctx = build_director_context(
            project,
            target_clips=target_clips,
            include_audio_features=include_audio_features,
            manager=manager,
        )
        manager.check_cancelled()

        # Determine if any transcript exists (allow explicit visual-only or no-edit graceful handling)
        all_texts = [
            seg["text"]
            for c in full_ctx["clips"]
            for seg in c["segments"]
            if seg.get("text")
        ]
        if not all_texts and not use_visual:
            # Valid graceful no-speech result without wasting paid API tokens!
            state = replace(
                project.director_state,
                status="no_edits",
                snapshot=snapshot,
                usage=DirectorUsageStats(cost_note="No external request needed (no selected transcript)"),
                candidate_plan=None,
                moment_count=0,
                accepted_decisions=0,
                warnings=("No transcript available for selected clips. Generate subtitles first or enable Visual Context.",),
                last_error="",
            )
            project.director_state = state
            return state

        _prog(18, "Discovering supported runtime effects & local asset shortlist")
        cap_subset = build_capability_subset(
            capabilities=caps,
            permissions=perms,
            reduced_flash=project.editing_plan.reduced_flash,
        )
        recently_used: dict[str, int] = {}
        for o in project.editing_plan.overlays:
            recently_used[o.asset_id] = recently_used.get(o.asset_id, 0) + 1
        for a in project.editing_plan.audio_events:
            recently_used[a.asset_id] = recently_used.get(a.asset_id, 0) + 1
        asset_list = shortlist_assets(
            assets,
            all_texts,
            allow_overlays=perms.overlays,
            allow_sfx=perms.sound_effects,
            max_candidates=bcfg.max_asset_candidates,
            recently_used_ids=recently_used,
        )

        # Optional bounded frame extraction (ONLY when visual mode + approved)
        sampled_frames: list[SampledFrame] = []
        if use_visual:
            _prog(28, "Sampling bounded visual frames from selected ranges")
            pts = pick_visual_candidate_points(full_ctx, budget=bcfg)
            sampled_frames = sample_candidate_frames(
                project, target_clips, pts, budget=bcfg, permissions=perms, manager=manager,
            )
            if sampled_frames:
                full_ctx = build_director_context(
                    project,
                    target_clips=target_clips,
                    include_audio_features=include_audio_features,
                    sampled_frames=sampled_frames,
                    manager=manager,
                )

        # Build deterministic cache key (never includes secrets or raw frame bytes)
        cache_key = self.cache.build_key({
            "src": snapshot.source_signature,
            "clips": [(c.id, c.start_ms, c.end_ms) for c in target_clips],
            "tx": snapshot.transcript_revision,
            "mode": active_mode,
            "frames": [(f.frame_id, f.clip_ms) for f in sampled_frames],
            "prov": provider.provider_name,
            "model": provider.model_name,
            "pv": PROMPT_VERSION,
            "pol": POLICY_VERSION,
            "int": project.editing_plan.intensity,
            "rf": project.editing_plan.reduced_flash,
            "perms": perms.__dict__,
            "assets": sorted(a["asset_id"] for a in asset_list),
            "fx": [e["id"] for e in cap_subset["supported_effects"]],
            "tr": [t["id"] for t in cap_subset["supported_transitions"]],
            "regen": regen_category,
            "target": target_clip_id or "",
        })

        intensity_key = project.editing_plan.intensity if project.editing_plan.intensity in DIRECTOR_BUDGET_BY_INTENSITY else "balanced"
        intensity_budget = DIRECTOR_BUDGET_BY_INTENSITY[intensity_key]

        # Lookup structures for Stage A validation
        allowed_clip_ids = {c.id for c in target_clips}
        clip_durations = {c.id: c.duration_ms for c in target_clips}
        valid_segs_by_clip = {
            c["clip_id"]: {str(s["id"]) for s in c["segments"]}
            for c in full_ctx["clips"]
        }
        valid_frame_ids = {f.frame_id for f in sampled_frames}
        adjacent_pairs = {(project.clips[i].id, project.clips[i + 1].id) for i in range(len(project.clips) - 1)}
        avail_fx = {e["id"] for e in cap_subset["supported_effects"]}
        avail_tr = {t["id"] for t in cap_subset["supported_transitions"]}

        req_count = 0
        repair_count = 0
        cache_hits = 0
        est_in_tokens = 0
        prompt_tokens_sum: int | None = None
        output_tokens_sum: int | None = None
        total_tokens_sum: int | None = None
        frames_sent_total = 0

        merged_moments: list[dict[str, Any]] = []
        merged_transitions: list[dict[str, Any]] = []
        merged_warnings: list[str] = []
        merged_rejected: list[str] = []
        merged_repairs: list[str] = []
        final_status = "complete"

        cached_payload = self.cache.get(cache_key) if use_cache else None
        if cached_payload is not None:
            cache_hits = 1
            parsed_cached = validate_ai_response(
                cached_payload,
                allowed_clip_ids=allowed_clip_ids,
                clip_durations_ms=clip_durations,
                valid_segments_by_clip=valid_segs_by_clip,
                valid_frame_ids=valid_frame_ids,
                adjacent_pairs=adjacent_pairs,
                asset_library=assets,
                permissions=perms,
                available_effects=avail_fx,
                available_transitions=avail_tr,
                allow_visual_coords=bool(sampled_frames),
            )
            merged_moments.extend(parsed_cached.moments)
            merged_transitions.extend(parsed_cached.transitions)
            merged_warnings.extend(parsed_cached.warnings)
            merged_rejected.extend(parsed_cached.rejected_errors)
            merged_repairs.extend(parsed_cached.repairs)
            final_status = parsed_cached.analysis_status
            _prog(75, "Loaded cached validated AI Director decisions")
        else:
            chunks = self._chunk_clips(target_clips, full_ctx, bcfg.max_input_tokens)
            running_summary_items: list[str] = []
            cancel_ev = getattr(manager, "_cancel_event", None)

            for ch_idx, ch_clips in enumerate(chunks):
                manager.check_cancelled()
                if req_count >= bcfg.max_requests:
                    merged_warnings.append(
                        f"Stopped after {req_count} request(s) to respect configured request budget ({bcfg.max_requests})."
                    )
                    final_status = "partial"
                    break

                ch_ids = {c.id for c in ch_clips}
                ch_ctx = {
                    **full_ctx,
                    "clips": [c for c in full_ctx["clips"] if c["clip_id"] in ch_ids],
                }
                ch_frames = [f for f in sampled_frames if f.clip_id in ch_ids]
                sys_prompt, usr_prompt = build_director_messages(
                    context_payload=ch_ctx,
                    capability_subset=cap_subset,
                    asset_shortlist=asset_list,
                    intensity_budget=intensity_budget,
                    permissions=perms.__dict__,
                    regen_category=regen_category,
                    running_summary="; ".join(running_summary_items[-6:]),
                )
                ch_est = estimate_tokens_conservative(sys_prompt + usr_prompt, frame_count=len(ch_frames))
                est_in_tokens += ch_est
                if ch_est > bcfg.max_input_tokens:
                    merged_warnings.append(
                        f"Chunk {ch_idx + 1} estimated input (~{ch_est} tokens) exceeds token budget ({bcfg.max_input_tokens}); stopped."
                    )
                    final_status = "partial"
                    break

                _prog(35 + int((ch_idx / max(1, len(chunks))) * 35), f"Running AI Comedy Director ({ch_idx + 1}/{len(chunks)})")
                img_payload = tuple((f.mime_type, f.jpeg_bytes) for f in ch_frames)
                raw_text, meta = provider.complete(
                    sys_prompt,
                    usr_prompt,
                    images=img_payload,
                    max_output_tokens=bcfg.max_output_tokens,
                    cancel_event=cancel_ev,
                )
                req_count += 1
                frames_sent_total += len(img_payload)
                if meta.get("prompt_tokens") is not None:
                    prompt_tokens_sum = (prompt_tokens_sum or 0) + int(meta["prompt_tokens"])
                if meta.get("output_tokens") is not None:
                    output_tokens_sum = (output_tokens_sum or 0) + int(meta["output_tokens"])
                if meta.get("total_tokens") is not None:
                    total_tokens_sum = (total_tokens_sum or 0) + int(meta["total_tokens"])

                # Parse + Stage A validate (with at most `max_repair_attempts` bounded repair)
                parsed_chunk: ParsedDirectorResponse | None = None
                last_parse_err = ""
                for attempt in range(bcfg.max_repair_attempts + 1):
                    try:
                        raw_obj = parse_director_json(raw_text)
                        parsed_chunk = validate_ai_response(
                            raw_obj,
                            allowed_clip_ids=ch_ids,
                            clip_durations_ms=clip_durations,
                            valid_segments_by_clip=valid_segs_by_clip,
                            valid_frame_ids=valid_frame_ids,
                            adjacent_pairs=adjacent_pairs,
                            asset_library=assets,
                            permissions=perms,
                            available_effects=avail_fx,
                            available_transitions=avail_tr,
                            allow_visual_coords=bool(ch_frames),
                        )
                        # If JSON parsed and either valid or no repair left, stop here
                        has_decisions = any(m["editing_decisions"] for m in parsed_chunk.moments) or bool(parsed_chunk.transitions)
                        if parsed_chunk.analysis_status == "no_edits" or has_decisions or not parsed_chunk.rejected_errors:
                            break
                        last_parse_err = "; ".join(parsed_chunk.rejected_errors[:5])
                    except ValueError as err:
                        last_parse_err = str(err)
                        parsed_chunk = None

                    if attempt < bcfg.max_repair_attempts and req_count < bcfg.max_requests:
                        _prog(68, "Repairing invalid AI response fields")
                        r_sys, r_usr = build_repair_messages(
                            original_user_prompt=usr_prompt,
                            previous_response_snippet=raw_text,
                            validation_errors=[last_parse_err] if parsed_chunk is None else list(parsed_chunk.rejected_errors),
                        )
                        raw_text, r_meta = provider.complete(
                            r_sys,
                            r_usr,
                            images=(),
                            max_output_tokens=bcfg.max_output_tokens,
                            cancel_event=cancel_ev,
                        )
                        req_count += 1
                        repair_count += 1
                        if r_meta.get("prompt_tokens") is not None:
                            prompt_tokens_sum = (prompt_tokens_sum or 0) + int(r_meta["prompt_tokens"])
                        if r_meta.get("output_tokens") is not None:
                            output_tokens_sum = (output_tokens_sum or 0) + int(r_meta["output_tokens"])
                        if r_meta.get("total_tokens") is not None:
                            total_tokens_sum = (total_tokens_sum or 0) + int(r_meta["total_tokens"])
                    else:
                        break

                if parsed_chunk is None:
                    merged_rejected.append(f"Chunk {ch_idx + 1} failed JSON parsing: {last_parse_err}")
                    final_status = "partial"
                    continue

                merged_moments.extend(parsed_chunk.moments)
                merged_transitions.extend(parsed_chunk.transitions)
                merged_warnings.extend(parsed_chunk.warnings)
                merged_rejected.extend(parsed_chunk.rejected_errors)
                merged_repairs.extend(parsed_chunk.repairs)
                if parsed_chunk.analysis_status == "no_edits" and len(chunks) == 1:
                    final_status = "no_edits"
                elif parsed_chunk.analysis_status == "partial":
                    final_status = "partial"

                for m in parsed_chunk.moments[:4]:
                    running_summary_items.append(f"{m['clip_id'][:6]}:{m['category']}")

            # Cache combined validated Stage A payload when complete & clean
            if use_cache and final_status in {"complete", "no_edits"} and not (not merged_moments and merged_rejected):
                self.cache.put(cache_key, {
                    "schema_version": 1,
                    "composition_revision": snapshot.composition_revision,
                    "analysis_status": final_status,
                    "moments": merged_moments,
                    "transitions": merged_transitions,
                    "warnings": merged_warnings,
                })

        # Guard against stale project mutation during async provider request!
        if is_snapshot_stale(project, snapshot, assets):
            raise RuntimeError(
                "Project clips or transcripts changed while AI Comedy Director was running. "
                "Stale analysis results were discarded safely; please re-run analysis."
            )

        _prog(82, "Compiling & validating editing plan against Phase 3 engine")
        combined_parsed = ParsedDirectorResponse(
            analysis_status=final_status,
            moments=tuple(merged_moments),
            transitions=tuple(merged_transitions),
            warnings=tuple(merged_warnings),
            rejected_errors=tuple(merged_rejected),
            repairs=tuple(merged_repairs),
        )
        compiled: CompiledDirectorOutput = compile_director_plan(
            project,
            combined_parsed,
            asset_library=assets,
            capabilities=caps,
            target_clip_id=target_clip_id,
            regen_category=regen_category,
            replace_unlocked_ai=replace_unlocked_ai,
        )

        # Distinguish genuine no-edits from total parse/schema failure
        if final_status == "partial" and compiled.accepted_decisions == 0 and compiled.skipped_decisions:
            out_status = "failed"
            last_err = compiled.skipped_decisions[0]
        elif compiled.accepted_decisions == 0 and (final_status == "no_edits" or not compiled.skipped_decisions):
            out_status = "no_edits"
            last_err = ""
        else:
            out_status = "awaiting_review"
            last_err = ""

        usage = DirectorUsageStats(
            request_count=req_count,
            repair_count=repair_count,
            cache_hits=cache_hits,
            estimated_input_tokens=est_in_tokens,
            prompt_tokens=prompt_tokens_sum,
            output_tokens=output_tokens_sum,
            total_tokens=total_tokens_sum,
            frames_sent=frames_sent_total,
            cost_note="Provider-dependent (pricing not reported)",
        )

        new_state = DirectorAnalysisState(
            status=out_status,
            snapshot=snapshot,
            usage=usage,
            candidate_plan=compiled.candidate_plan if out_status == "awaiting_review" else None,
            candidate_subtitle_overrides=compiled.subtitle_overrides if out_status == "awaiting_review" else {},
            approved_subtitle_overrides=dict(project.director_state.approved_subtitle_overrides),
            explanations=dict(project.director_state.explanations),
            candidate_explanations=compiled.explanations if out_status == "awaiting_review" else {},
            moment_count=compiled.moment_count,
            accepted_decisions=compiled.accepted_decisions,
            skipped_decisions=compiled.skipped_decisions,
            repairs_applied=compiled.repairs_applied,
            warnings=compiled.warnings,
            last_error=last_err,
        )
        project.director_state = new_state

        if auto_apply and out_status == "awaiting_review":
            approve_candidate_plan(project)
        elif auto_apply and out_status == "failed":
            raise ValueError(f"AI Comedy Director could not produce a valid editing plan: {last_err}")

        LOG.info(
            "AI Comedy Director finished: provider=%s model=%s mode=%s status=%s clips=%d reqs=%d repairs=%d cache=%d accepted=%d skipped=%d",
            provider.provider_name, provider.model_name, active_mode, project.director_state.status,
            len(target_clips), req_count, repair_count, cache_hits,
            compiled.accepted_decisions, len(compiled.skipped_decisions),
        )
        _prog(100, "AI Comedy Director ready")
        return project.director_state
