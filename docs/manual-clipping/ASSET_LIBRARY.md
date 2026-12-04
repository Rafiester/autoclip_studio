# Local Asset Library (`manual_assets.py`)

Phase 3 ships a safe, offline, local-only asset library combining 100% original bundled CC0-1.0 graphics and sound effects with validated user-imported local media.

## Bundled Original Assets (`autoclip_studio/assets/manual_library/`)

All 13 bundled assets (~1.1 MB total) are procedurally generated original works licensed **CC0-1.0** (zero third-party copyrighted memes, audio clips, or creator branding), tracked in `autoclip_studio/assets/manual_library/manifest.json` with SHA-256 checksums, and automatically bundled by `packaging/AutoClipStudio.spec` (which includes `autoclip_studio/assets`).

### Graphic Overlays (7 transparent RGBA PNGs)

| Asset ID | Name | Category | Resolution |
| --- | --- | --- | --- |
| `gfx_speed_lines_dark` | Anime Speed Lines (Dark) | `speed_lines` | 1280×720 |
| `gfx_speed_lines_white` | Anime Speed Lines (White) | `speed_lines` | 1280×720 |
| `gfx_arrow_red` | Red Pointer Arrow | `pointers` | 256×256 |
| `gfx_circle_highlight` | Spotlight Ring | `pointers` | 256×256 |
| `gfx_exclamation` | Exclamation Mark (!) | `annotations` | 256×256 |
| `gfx_question` | Question Mark (?) | `annotations` | 256×256 |
| `gfx_cursor_pointer` | Pointer Cursor | `pointers` | 192×192 |

### Synthesized Sound Effects (6 stereo 48 kHz 16-bit PCM WAVs)

| Asset ID | Name | Category | Duration |
| --- | --- | --- | --- |
| `sfx_comedy_impact` | Comedy Impact | `comedy` | 380 ms |
| `sfx_whoosh_transition` | Transition Whoosh | `transition` | 360 ms |
| `sfx_pop_accent` | Pop Accent | `comedy` | 180 ms |
| `sfx_dramatic_boom` | Dramatic Sub Boom | `impact` | 750 ms |
| `sfx_alert_ding` | Surprise Alert Ding | `tension` | 420 ms |
| `sfx_fail_slide` | Fail Slide | `failure` | 650 ms |

## User-Imported Local Assets & Security Guarantees

- **Manifest location**: `DATA_ROOT/manual_assets/user_manifest.json` (written atomically via sibling temp file).
- **Reference-based storage**: User assets are referenced in-place without duplicating large video files. Removing an asset from the library **never deletes the user's file on disk**.
- **Strict validation (never trusts extensions)**:
  - Rejects path traversal (`..`), null bytes, empty files, and forbidden executables/scripts/archives (`.exe`, `.bat`, `.ps1`, `.sh`, `.py`, `.js`, `.dll`, `.zip`, `.7z`, etc.).
  - Supported extensions: Images (`.png`, `.jpg`, `.jpeg`, `.webp`, `<= 25 MiB`, verified via `cv2.imdecode`), Videos (`.mp4`, `.mov`, `.mkv`, `.webm`, `<= 150 MiB`, `<= 60 s`, verified via `FFprobe`), Audio (`.wav`, `.mp3`, `.ogg`, `.m4a`, `.flac`, `.aac`, `<= 25 MiB`, `<= 30 s`, verified via `FFprobe`).
  - Plan references resolve exclusively via validated manifest IDs (`^[a-z0-9][a-z0-9_-]{1,63}$`) — editing plans and future Phase 4 AI outputs can never reference arbitrary filesystem paths.
- **Relinking & Deduplication**: Re-importing an already-registered path returns the existing record. Missing moved files are marked `available=False` and can be relinked cleanly via `relink_asset()` (enforcing matching media kind).
- **Bounded Thumbnail Cache**: `CACHE_DIR/manual-asset-thumbs` (registered under `StorageService` `"temporary"` category, capped at 200 PNGs).
