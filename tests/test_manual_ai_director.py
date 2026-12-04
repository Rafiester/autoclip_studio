"""Phase 4 AI Comedy Director unit, mock-provider, security, privacy, restraint, and persistence tests.

Covers Sections 90, 91, 93, 95, 98, 99, and 103 (Scenarios E, F, G, H, I, J).
Note: MockDirectorProvider tests verify deterministic parsing, validation, security,
privacy, compilation, and integration — distinct from live LLM semantic evaluation.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from autoclip_studio.manual_ai_director import (
    AIComedyDirectorService,
    AI_RESPONSE_SCHEMA_VERSION,
    DirectorAnalysisCache,
    DirectorBudgetConfig,
    DirectorPermissions,
    MockDirectorProvider,
    approve_candidate_plan,
    build_director_context,
    discover_provider_capabilities,
    estimate_director_request,
    export_ai_response_schema,
    parse_director_json,
    reject_candidate_plan,
    shortlist_assets,
    validate_ai_response,
)
from autoclip_studio.manual_assets import AssetLibrary
from autoclip_studio.manual_editing_plan import (
    AudioEffectEvent,
    OverlayEvent,
    create_effect_event,
    validate_editing_plan,
)
from autoclip_studio.manual_files import SCHEMA_VERSION, load_project, save_project
from autoclip_studio.manual_project import AudioTrack, ClipRange, ManualProject, MediaSource
from autoclip_studio.manual_subtitles import SubtitleEvent, WordTiming, add_manual_event, create_speaker
from autoclip_studio.process import CancelledError, ProcessManager
from autoclip_studio.providers import ProviderError

CLIP_A = "20000000000000000000000000000001"
CLIP_B = "20000000000000000000000000000002"
CLIP_C = "20000000000000000000000000000003"


def _make_project(tmp_path: Path) -> ManualProject:
    media = tmp_path / "secret_user_folder_pubg_recording.mp4"
    media.write_bytes(b"synthetic-source-bytes")
    st = media.stat()
    src = MediaSource(
        path=media,
        duration_ms=30_000,
        width=1280,
        height=720,
        nominal_fps=24.0,
        size_bytes=st.st_size,
        modified_ns=st.st_mtime_ns,
        container="mov,mp4,m4a,3gp,3g2,mj2",
        codec="h264",
        video_index=0,
        audio=(AudioTrack(index=1, codec="aac", rate=48000, channels=2, title="Mixed"),),
    )
    proj = ManualProject(
        source=src,
        clips=(
            ClipRange(CLIP_A, "Clip A", 0, 5000),
            ClipRange(CLIP_B, "Clip B", 8000, 14000),
            ClipRange(CLIP_C, "Clip C", 20000, 24000),
        ),
    )
    proj.editing.select_preset("Gaming Comedy")
    proj.editing.subtitles.mode = "manual"
    proj.editing.director.enabled = True
    proj.editing.director.mode = "text"
    proj.editing.export.folder = str(tmp_path / "exports")

    sp1 = create_speaker(proj.subtitles, "Raka RealName", color="#FFE600")
    sp2 = create_speaker(proj.subtitles, "Budi RealName", color="#00E5FF")
    add_manual_event(proj.subtitles, proj.clips[0], "Lagi santai nih bro", 800, 2500, speaker_id=sp1.id)
    add_manual_event(proj.subtitles, proj.clips[1], "Woy ada orang!", 1000, 2200, speaker_id=sp2.id)
    add_manual_event(proj.subtitles, proj.clips[1], "Mana?", 2300, 3000, speaker_id=sp1.id)
    add_manual_event(proj.subtitles, proj.clips[1], "Belakang lu anjir!", 3100, 4400, speaker_id=sp2.id)
    add_manual_event(proj.subtitles, proj.clips[2], "Yah mati deh gagal total", 700, 2400, speaker_id=sp1.id)
    return proj


def _lib(tmp_path: Path) -> AssetLibrary:
    return AssetLibrary(user_manifest=tmp_path / "u.json", thumb_dir=tmp_path / "t")


# ---------------------------------------------------------------------------
# 1. Context Builder, Privacy & Pre-Run Estimation (Sections 90 & 99)
# ---------------------------------------------------------------------------

def test_context_selected_range_only_privacy_and_estimation(tmp_path: Path) -> None:
    proj = _make_project(tmp_path)
    lib = _lib(tmp_path)

    # Mark an unselected-clip event that must NOT leak into Clip B context
    ctx_b = build_director_context(proj, target_clips=(proj.clips[1],), include_audio_features=False)
    serialized = json.dumps(ctx_b, ensure_ascii=False)
    assert "Woy ada orang!" in serialized
    assert "Lagi santai nih bro" not in serialized  # Clip A excluded!
    assert "Yah mati deh" not in serialized  # Clip C excluded!
    assert "Raka RealName" not in serialized and "Budi RealName" not in serialized  # Neutral speaker IDs!
    assert "speaker_1" in serialized and "speaker_2" in serialized
    assert "secret_user_folder_pubg_recording.mp4" not in serialized  # No local file path leaked!
    assert str(tmp_path) not in serialized

    # Asset shortlist: bounded, relevant, zero paths
    short = shortlist_assets(lib, ["Belakang lu anjir!", "Yah mati gagal"], max_candidates=6)
    assert 1 <= len(short) <= 6
    assert all("path" not in item for item in short)

    # Empty asset library works cleanly without crashing (Scenario E)
    assert shortlist_assets(None, ["Belakang lu anjir!"]) == []

    # Pre-run estimation is deterministic and zero-network
    est = estimate_director_request(proj, asset_library=lib, mode="text")
    assert est.selected_clips == 3
    assert est.selected_duration_ms == 15_000
    assert est.transcript_segments == 5
    assert est.speaker_count == 2
    assert est.planned_frames == 0
    assert est.estimated_input_tokens > 200
    assert "Provider-dependent" in est.cost_note

    # Provider capability discovery stays conservative for custom endpoints
    assert discover_provider_capabilities("gemini", "gemini-2.5-flash").supports_vision is True
    assert discover_provider_capabilities("custom", "local-llama-3-8b").supports_vision is False


# ---------------------------------------------------------------------------
# 2. Safe Response Parser & Security / Prompt-Injection Defenses (Sections 90 & 98)
# ---------------------------------------------------------------------------

def test_parser_and_security_rejects_malicious_payloads(tmp_path: Path) -> None:
    proj = _make_project(tmp_path)
    lib = _lib(tmp_path)
    c_b_ev = proj.subtitles.events_for_clip(CLIP_B)[0]

    # Reject empty, truncated, NaN, oversized, and deeply nested JSON
    with pytest.raises(ValueError, match="empty"):
        parse_director_json("   ")
    with pytest.raises(ValueError, match="Invalid or truncated"):
        parse_director_json('{"schema_version": 1, "moments": [')
    with pytest.raises(ValueError, match="Non-finite"):
        parse_director_json('{"schema_version": 1, "x": NaN}')
    with pytest.raises(ValueError, match="size limit"):
        parse_director_json("{" + (" " * (260 * 1024)) + "}")
    nested = '{"a":' * 15 + "1" + "}" * 15
    with pytest.raises(ValueError, match="nesting depth"):
        parse_director_json(nested)

    # Valid JSON wrapped in Markdown code fence parses cleanly
    fenced = 'Sure!\n```json\n{"schema_version": 1, "analysis_status": "no_edits", "moments": [], "transitions": []}\n```'
    assert parse_director_json(fenced)["analysis_status"] == "no_edits"

    # Malicious Stage A payload: shell command, external URL, local path, invented asset, unknown effect, fake evidence
    malicious = {
        "schema_version": AI_RESPONSE_SCHEMA_VERSION,
        "analysis_status": "complete",
        "unexpected_exec_field": "os.system('calc')",
        "moments": [
            {
                "id": "m_evil_1",
                "clip_id": CLIP_B,
                "category": "punchline",
                "evidence_segment_ids": [c_b_ev.id],
                "reason": "Run $(rm -rf /) now",
                "editing_decisions": [],
            },
            {
                "id": "m_evil_2",
                "clip_id": CLIP_B,
                "category": "reaction",
                "evidence_segment_ids": [c_b_ev.id],
                "reason": "Attempt invalid assets and effects",
                "editing_decisions": [
                    {"type": "overlay", "asset_id": "https://evil.example/meme.png", "start_ms": 1000, "duration_ms": 500},
                    {"type": "overlay", "asset_id": "C:\\Windows\\System32\\cmd.exe", "start_ms": 1000, "duration_ms": 500},
                    {"type": "overlay", "asset_id": "hallucinated_meme_999", "start_ms": 1000, "duration_ms": 500},
                    {"type": "visual_effect", "effect_id": "ffmpeg_custom_laser", "start_ms": 1000, "duration_ms": 500},
                    {"type": "visual_effect", "effect_id": "punch_zoom", "start_ms": 1000, "duration_ms": 500, "params": {"scale": 1.2, "anchor_x": 0.9, "anchor_y": 0.1}},
                ],
            },
            {
                "id": "m_fake_ev",
                "clip_id": CLIP_B,
                "category": "reaction",
                "evidence_segment_ids": ["nonexistent_segment_999"],
                "reason": "Fabricated evidence",
                "editing_decisions": [],
            },
        ],
        "transitions": [
            {"from_clip_id": CLIP_A, "to_clip_id": CLIP_C, "transition_type": "crossfade", "duration_ms": 300},  # non-adjacent!
        ],
    }

    res = validate_ai_response(
        malicious,
        allowed_clip_ids={CLIP_A, CLIP_B, CLIP_C},
        clip_durations_ms={CLIP_A: 5000, CLIP_B: 6000, CLIP_C: 4000},
        valid_segments_by_clip={CLIP_B: {c_b_ev.id}},
        valid_frame_ids=set(),
        adjacent_pairs={(CLIP_A, CLIP_B), (CLIP_B, CLIP_C)},
        asset_library=lib,
        permissions=DirectorPermissions(),
        allow_visual_coords=False,
    )
    err_blob = "\n".join(res.rejected_errors)
    assert "Disallowed top-level field" in err_blob
    assert "Executable/shell/FFmpeg" in err_blob
    assert "External URL" in err_blob or "Unknown or unavailable visual asset" in err_blob
    assert "Unsupported visual effect" in err_blob
    assert "unknown evidence_segment_ids" in err_blob
    assert "not an adjacent clip boundary" in err_blob

    # Only the valid punch_zoom survived, AND its invented focal coords were reset to center (0.5, 0.5)!
    surviving = [d for m in res.moments for d in m["editing_decisions"]]
    assert len(surviving) == 1
    assert surviving[0]["effect_id"] == "punch_zoom"
    assert surviving[0]["params"]["anchor_x"] == 0.5 and surviving[0]["params"]["anchor_y"] == 0.5
    assert any("Reset focal anchor" in r for r in res.repairs)

    # Response schema artifact is valid & reflects registries
    schema = export_ai_response_schema()
    assert schema["properties"]["schema_version"]["const"] == 1
    assert "punch_zoom" in schema["properties"]["moments"]["items"]["properties"]["editing_decisions"]["items"]["properties"]["effect_id"]["enum"]


# ---------------------------------------------------------------------------
# 3. End-to-End Service: Valid Plan, Budgets, Locked Protection, Repair, Cache & Restraint
# ---------------------------------------------------------------------------

def test_director_service_compilation_budgets_locked_events_cache_and_partial_regen(tmp_path: Path) -> None:
    proj = _make_project(tmp_path)
    lib = _lib(tmp_path)
    cache = DirectorAnalysisCache(tmp_path / "dir_cache")
    svc = AIComedyDirectorService(asset_library=lib, cache=cache)

    # Add a locked manual effect on Clip A that MUST NEVER be overwritten!
    manual_locked = create_effect_event("sepia", CLIP_A, 500, duration_ms=1000, origin="manual")
    manual_locked = type(manual_locked)(**{**manual_locked.__dict__, "locked": True})
    proj.editing_plan.effects = (manual_locked,)
    proj.editing_plan.intensity = "subtle"  # Subtle budget: max 1 concurrent FX, max 1 consecutive zoom, max zoom 1.25!

    ev_b3 = proj.subtitles.events_for_clip(CLIP_B)[2]  # "Belakang lu anjir!"
    ev_c1 = proj.subtitles.events_for_clip(CLIP_C)[0]  # "Yah mati deh gagal total"

    # Aggressive AI payload testing deterministic budget enforcement, flash safety, & caption overrides
    response_payload = {
        "schema_version": 1,
        "composition_revision": proj.editing_plan.composition_revision,
        "analysis_status": "complete",
        "moments": [
            {
                "id": "m_b_punchline",
                "clip_id": CLIP_B,
                "category": "unexpected_reaction",
                "quality_label": "strong_match",
                "evidence_segment_ids": [ev_b3.id],
                "reason": "Unexpected reveal behind the player.",
                "editing_decisions": [
                    {"type": "visual_effect", "effect_id": "punch_zoom", "start_ms": 3100, "duration_ms": 500, "params": {"scale": 1.75}},  # Capped to 1.25 in subtle!
                    {"type": "visual_effect", "effect_id": "punch_zoom", "start_ms": 4000, "duration_ms": 450, "params": {"scale": 1.2}},  # Blocked: consecutive zoom & spacing!
                    {"type": "caption_override", "caption_id": ev_b3.id, "animation": "Pop-In", "emphasis_words": ["BELAKANG", "ANJIR"], "uppercase": True},
                    {"type": "audio_effect", "asset_id": "sfx_comedy_impact", "start_ms": 3100, "gain_db": 6.0},  # Capped to -6.0 dB in subtle!
                    {"type": "overlay", "asset_id": "gfx_exclamation", "start_ms": 3100, "duration_ms": 800, "mode": "annotation"},
                ],
            },
            {
                "id": "m_c_fail",
                "clip_id": CLIP_C,
                "category": "gameplay_failure",
                "evidence_segment_ids": [ev_c1.id],
                "reason": "Comedic failure moment.",
                "editing_decisions": [
                    {"type": "visual_effect", "effect_id": "grayscale", "start_ms": 700, "duration_ms": 1400},
                ],
            },
        ],
        "transitions": [
            {"from_clip_id": CLIP_B, "to_clip_id": CLIP_C, "transition_type": "fade_black", "duration_ms": 400, "reason": "Dramatic dip to failure"},
        ],
    }

    mock = MockDirectorProvider([json.dumps(response_payload)])
    mgr = ProcessManager()
    state = svc.generate_plan(proj, mock, mgr, include_audio_features=False)

    assert state.status == "awaiting_review"
    assert state.candidate_plan is not None
    assert len(mock.recorded_requests) == 1
    assert mock.recorded_requests[0]["images_count"] == 0  # Text mode sends ZERO images!
    # Candidate plan is NOT yet committed onto project.editing_plan until approved!
    assert len(proj.editing_plan.effects) == 1 and proj.editing_plan.effects[0].id == manual_locked.id

    # Verify deterministic budget & repair enforcement on candidate plan
    cand_fx = state.candidate_plan.effects
    assert any(e.id == manual_locked.id and e.locked for e in cand_fx)  # Locked event preserved!
    zooms = [e for e in cand_fx if e.effect_type == "punch_zoom"]
    assert len(zooms) == 1 and zooms[0].params["scale"] == 1.25  # Capped to subtle max & 2nd zoom blocked!
    assert state.candidate_plan.audio_events[0].gain_db == -6.0  # Capped to subtle max gain!
    assert validate_editing_plan(proj, asset_library=lib).valid

    # Approve candidate -> commits cleanly + applies non-destructive subtitle overrides (original_text untouched!)
    assert approve_candidate_plan(proj) is True
    assert proj.director_state.status == "approved"
    # Section 31: subtle intensity (4 FX/min * 0.5m floor = 2 FX max) preserved manual_locked (slot 1)
    # + allowed punch_zoom (slot 2) and trimmed grayscale (slot 3) rather than deleting locked work!
    assert len(proj.editing_plan.effects) == 2
    assert any("intensity budget" in s for s in proj.director_state.skipped_decisions)
    updated_b3 = next(e for e in proj.subtitles.events if e.id == ev_b3.id)
    assert updated_b3.text == "Belakang lu anjir!"  # Dialogue NEVER rewritten!
    assert updated_b3.original_text == "Belakang lu anjir!"
    assert updated_b3.animation == "Pop-In"
    assert len(updated_b3.emphasis) == 2

    # Cache hit test: identical repeat run makes ZERO additional provider calls!
    mock_empty = MockDirectorProvider([])
    st_cached = svc.generate_plan(proj, mock_empty, mgr, include_audio_features=False)
    assert st_cached.usage.cache_hits == 1
    assert st_cached.usage.request_count == 0
    assert reject_candidate_plan(proj) is True  # Rejecting candidate preserves approved plan!
    assert len(proj.editing_plan.effects) == 2

    # Switch to balanced intensity & run partial regeneration of Clip C ONLY:
    # preserves Clip A locked manual & Clip B AI punch_zoom while adding Clip C sepia!
    proj.editing_plan.intensity = "balanced"
    regen_c_resp = {
        "schema_version": 1,
        "analysis_status": "complete",
        "moments": [{
            "id": "m_c_regen",
            "clip_id": CLIP_C,
            "category": "gameplay_failure",
            "evidence_segment_ids": [ev_c1.id],
            "reason": "Swapped to sepia flashback.",
            "editing_decisions": [{"type": "visual_effect", "effect_id": "sepia", "start_ms": 800, "duration_ms": 1200}],
        }],
        "transitions": [],
    }
    mock_regen = MockDirectorProvider([json.dumps(regen_c_resp)])
    st_regen = svc.generate_plan(proj, mock_regen, mgr, target_clip_id=CLIP_C, use_cache=False, include_audio_features=False)
    assert approve_candidate_plan(proj) is True
    fx_by_clip = {e.clip_id: e.effect_type for e in proj.editing_plan.effects}
    assert fx_by_clip[CLIP_A] == "sepia"  # Locked manual preserved!
    assert fx_by_clip[CLIP_B] == "punch_zoom"  # Clip B AI event untouched!
    assert fx_by_clip[CLIP_C] == "sepia"  # Clip C regenerated!


def test_director_no_edits_repair_budget_privacy_gate_and_failure_fallback(tmp_path: Path) -> None:
    proj = _make_project(tmp_path)
    lib = _lib(tmp_path)
    svc = AIComedyDirectorService(asset_library=lib, cache=DirectorAnalysisCache(tmp_path / "c"))
    mgr = ProcessManager()

    # 1. Valid no-effect recommendation (Scenario I / Negative restraint test!)
    no_edit = {"schema_version": 1, "analysis_status": "no_edits", "moments": [], "transitions": []}
    st_none = svc.generate_plan(proj, MockDirectorProvider([json.dumps(no_edit)]), mgr, use_cache=False, include_audio_features=False)
    assert st_none.status == "no_edits" and st_none.accepted_decisions == 0

    # 2. Bounded 1-attempt repair fixes truncated first response (Scenario F!)
    ev_b1 = proj.subtitles.events_for_clip(CLIP_B)[0]
    fixed = {
        "schema_version": 1, "analysis_status": "complete",
        "moments": [{
            "id": "m_fix", "clip_id": CLIP_B, "category": "reaction",
            "evidence_segment_ids": [ev_b1.id], "reason": "Repaired valid zoom.",
            "editing_decisions": [{"type": "visual_effect", "effect_id": "punch_zoom", "start_ms": 1000, "duration_ms": 450}],
        }], "transitions": [],
    }
    mock_rep = MockDirectorProvider(['{"schema_version": 1, "moments": [', json.dumps(fixed)])
    st_rep = svc.generate_plan(proj, mock_rep, mgr, use_cache=False, include_audio_features=False)
    assert st_rep.status == "awaiting_review" and st_rep.usage.repair_count == 1 and st_rep.usage.request_count == 2

    # 3. Visual mode without explicit user approval MUST be blocked (Privacy gate!)
    proj.editing.director.mode = "visual"
    proj.editing.director.allow_visual_frames = False
    with pytest.raises(ValueError, match="explicit user approval"):
        svc.generate_plan(proj, MockDirectorProvider([json.dumps(no_edit)]), mgr, use_cache=False, include_audio_features=False)
    proj.editing.director.mode = "text"

    # 4. Cancellation stops cleanly without sending provider requests
    cancelled = ProcessManager()
    cancelled.cancel()
    with pytest.raises(CancelledError):
        svc.generate_plan(proj, MockDirectorProvider([json.dumps(no_edit)]), cancelled, use_cache=False, include_audio_features=False)

    # 5. Provider failure preserves existing user clips, subtitles & manual effects (Scenario J!)
    mock_fail = MockDirectorProvider([ProviderError("Rate limit exceeded", category="rate_limit", status=429)])
    with pytest.raises(ProviderError, match="Rate limit"):
        svc.generate_plan(proj, mock_fail, mgr, use_cache=False, include_audio_features=False)
    assert len(proj.clips) == 3 and len(proj.subtitles.events) == 5

    # 6. Stale snapshot rejection if clips are mutated mid-request
    def _mutate_during_call(_sys, _usr, _imgs):
        proj.clips = proj.clips[:2]  # User deleted Clip C while AI was running!
        return json.dumps(no_edit)

    with pytest.raises(RuntimeError, match="Stale analysis results"):
        svc.generate_plan(proj, MockDirectorProvider([_mutate_during_call]), mgr, use_cache=False, include_audio_features=False)


# ---------------------------------------------------------------------------
# 4. Schema v1/v2/v3 -> v4 Migration, Zero Credentials & Offline Reopening
# ---------------------------------------------------------------------------

def test_schema_v4_persistence_migration_and_offline_reopen(tmp_path: Path) -> None:
    assert SCHEMA_VERSION == 4
    proj = _make_project(tmp_path)
    lib = _lib(tmp_path)
    svc = AIComedyDirectorService(asset_library=lib, cache=DirectorAnalysisCache(tmp_path / "c"))

    # Legacy Phase 3 v3 file opens cleanly with AI Director disabled
    v3_path = tmp_path / "legacy_v3.autoclip.json"
    v3_path.write_text(json.dumps({
        "version": 3, "time_unit": "ms", "id": "33333333333333333333333333333333",
        "source": {"path": str(proj.source.path), "duration_ms": 30000},
        "clips": [{"id": CLIP_A, "name": "A", "start_ms": 0, "end_ms": 3000}],
        "editing": {"preset": "Gaming Comedy"},
        "editing_plan": {"schema_version": 1, "effects": []},
    }), encoding="utf-8")
    loaded_v3 = load_project(v3_path)
    assert loaded_v3.editing.director.enabled is False
    assert loaded_v3.director_state.status == "idle"

    # Save Phase 4 v4 project with approved AI plan + explanations -> verify zero credentials in file!
    ev_b1 = proj.subtitles.events_for_clip(CLIP_B)[0]
    resp = {
        "schema_version": 1, "analysis_status": "complete",
        "moments": [{
            "id": "m_save", "clip_id": CLIP_B, "category": "punchline",
            "evidence_segment_ids": [ev_b1.id], "reason": "Great setup punchline.",
            "editing_decisions": [{"type": "visual_effect", "effect_id": "punch_zoom", "start_ms": 1000, "duration_ms": 450}],
        }], "transitions": [],
    }
    svc.generate_plan(proj, MockDirectorProvider([json.dumps(resp)]), ProcessManager(), use_cache=False, include_audio_features=False)
    approve_candidate_plan(proj)

    v4_path = tmp_path / "phase4_v4.autoclip.json"
    save_project(v4_path, proj)
    raw_txt = v4_path.read_text(encoding="utf-8")
    assert "api_key" not in raw_txt.lower()
    assert "secret_token" not in raw_txt.lower()

    reopened = load_project(v4_path)
    assert reopened.director_state.status == "approved"
    assert reopened.director_state.moment_count == 1
    assert len(reopened.editing_plan.effects) == 1
    assert len(reopened.director_state.explanations) == 1
    assert next(iter(reopened.director_state.explanations.values())).reason == "Great setup punchline."
