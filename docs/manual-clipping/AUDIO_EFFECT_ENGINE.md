# Audio & Sound Effect Mixing Engine (`manual_ffmpeg_compiler.py`)

Phase 3 adds deterministic, headroom-safe sound effect mixing, optional base-audio ducking, freeze-frame audio policies, transition audio crossfades, silent-source synthesis, and multi-track preservation without modifying original source files.

## Mixing Pipeline (Layer 6 of `compile_clip_filter_graph`)

1. **Base track normalization**: Track 0 (or synthesized 48 kHz stereo silence via `anullsrc` when the source video has no audio track) is normalized to `48000 Hz`, `stereo`, `asetpts=PTS-STARTPTS`.
2. **Freeze-frame audio policy**: For every active `freeze_frame` event:
   - `continue`: base audio continues uninterrupted.
   - `mute`: applies `volume=0:enable='between(t,start,end)'` cleanly during the frozen window and restores audio immediately after.
   - `fade`: attenuates base audio to `0.15` during the frozen window.
3. **Optional base-audio ducking**: When `AudioEffectEvent.ducking_enabled=True`, applies `volume=<ducking_db>dB:enable='between(t,rel_s,duck_end)'` on the mixed base track across `[start, start + eff_dur + duck_release_ms]`, measurably lowering gameplay/dialogue volume during SFX emphasis without muting other untouched tracks.
4. **Per-SFX preparation**: Each SFX input is trimmed (`atrim`), timestamp-reset (`asetpts=PTS-STARTPTS`), resampled (`aresample=48000,aformat=channel_layouts=stereo`), gain-adjusted (`volume=<gain_db>dB`, clamped to `[-40, +12] dB`), micro-faded (`afade` in/out to prevent clicks), and positioned accurately via `adelay=<ms>|<ms>`.
5. **Non-attenuating mix + peak headroom protection**:
   - Uses `amix=inputs=N:duration=first:dropout_transition=0:normalize=0` so adding an SFX never silently divides original gameplay volume by `N`.
   - Followed immediately by `alimiter=limit=0.95:attack=5:release=50` so overlapping SFX and loud gameplay peaks never clip (`decoded peak <= 0.995` verified on real renders).
6. **Multi-track preservation**: Extra source audio tracks (`audio_stream_indices[1:]`, e.g., isolated voice/Discord tracks) are mapped through untouched alongside the mixed primary track.

## Audio-Only SFX Smart Export (Lossless Video Stream Copy)

When the user selects `Lossless when compatible` and has **audio-only SFX events** with zero visual effects, zero overlays, zero overlapping transitions, and no burned-in subtitles:
- `compile_clip_filter_graph(..., include_video=False)` compiles **only** the audio mixing filter graph.
- FFmpeg runs `-c:v copy -c:a aac -b:a 192k -ar 48000`, keeping the video stream 100% lossless while mixing in the scheduled SFX.

## Transition Audio & Composition-Scoped SFX

- Overlapping transitions use FFmpeg `acrossfade=d=<sec>:c1=tri:c2=tri` synchronized to the quantized video `xfade` duration (or a 15 ms anti-click crossfade when `audio_crossfade=False`).
- Composition-scoped SFX (`scope="composition"`) are mixed post-transition using the same `amix=normalize=0` + `alimiter` architecture so transition whooshes land accurately on boundary timestamps.
