# Publishing Studio Phase 1 handoff

Publishing Studio is a native PySide6 workspace. Facebook is the selectable platform. Its account, retry and publication history examples are labelled in the interface. Publish Now runs a local review preview. Saving Drafts or a Schedule writes editable records on the device. Facebook has no connection to this preview.

The pre-implementation Git checkpoint is `checkpoint/publishing-studio-phase-1-before` at `3722e54`. The working tree already contained changes in `ui/dependency_view.py`, `ui/storage_view.py`, `ui/theme.py`, and an untracked `.DS_Store` when Phase 1 began.

## Source map

| File | Responsibility |
| --- | --- |
| [`autoclip_studio/gui.py`](../../autoclip_studio/gui.py) | Injects the publishing service and Generated Clips lookup functions. Mounts and releases the shared preview panel as navigation changes. |
| [`autoclip_studio/ui/sidebar.py`](../../autoclip_studio/ui/sidebar.py) | Registers the Publishing Studio route immediately after Generated Clips. The logical route uses index 11. MainWindow selects its stacked widget directly to preserve existing numeric Settings routes. |
| [`autoclip_studio/ui/clips_workspace.py`](../../autoclip_studio/ui/clips_workspace.py) | Provides individual Publish actions on clip cards and the preview menu, plus Publish Selected in selection mode. The existing player exposes a compact composition presentation. |
| [`autoclip_studio/ui/publishing_workspace.py`](../../autoclip_studio/ui/publishing_workspace.py) | Owns platform selection, Facebook workspace navigation, review orchestration and Manage Content. |
| [`autoclip_studio/ui/publishing_create.py`](../../autoclip_studio/ui/publishing_create.py) | Holds the composition, per-clip edits, active preview, conditional scheduling fields and sticky action footer. |
| [`autoclip_studio/ui/publishing_schedule.py`](../../autoclip_studio/ui/publishing_schedule.py) | Implements the native monthly calendar, editable Auto Schedule preview and shared review dialog. |
| [`autoclip_studio/ui/publishing_controls.py`](../../autoclip_studio/ui/publishing_controls.py) | Provides the account component, Generated Clips picker, job-status view, responsive panes and shared controls. Combos use the application’s opaque dropdown delegate. |
| [`autoclip_studio/publishing.py`](../../autoclip_studio/publishing.py) | Defines the contracts, local schedule calculation and validation, and the demonstration service. |
| [`tests/test_publishing_studio.py`](../../tests/test_publishing_studio.py) | Covers local persistence, no remote publication record creation, conflicting slots, daylight-saving ambiguity, invalid storage, stable clip references and retained edits. |

## Navigation, signals and playback

1. Opening the sidebar route displays platform selection. The Facebook card opens Create. Back returns to platform selection. Create, Schedule and Manage Content share one nested stacked workspace.
2. `ClipLibraryCard.publish_requested(str)` passes the library ID to `ClipLibraryPanel`. The panel emits `publish_clips_requested(list)` with the current library rows for individual and bulk actions. The preview panel’s `publish_clip_requested()` uses the existing selected clip. Both reach `MainWindow._publish_clips()`.
3. `PublishingStudio.handoff()` opens platform selection with pending clips. Each candidate is resolved by SQLite ID and checked for a regular available file. The workspace reports missing clips. Valid incoming clips become the checked set and merge into the composition by stable ID. Reopening Facebook or repeating a handoff does not create a second draft for the same clip.
4. `PublishingStudio.preview_requested(bool)` controls `MainWindow._mount_publishing_preview()`. The existing `ClipDetailPlayerPanel`, its video widget and its `QMediaPlayer` move between a stable holder in Generated Clips and the composition preview. Leaving Create releases the active media and restores the full Generated Clips presentation. Audio preferences and transport continue to use the existing implementation.
5. `AccountConnection.changed()` refreshes the destination selector and connection labels. Destination changes also update the displayed Page identity. `CreateTab.add_clips_requested()` opens the searchable local picker. `CreateTab.review_requested()` builds proposals for the checked clips.
6. `ManageContentTab.edit_requested(record)` opens a saved draft or local schedule in Create. `changed()` refreshes Manage Content and the calendar after removal. A record removal affects the publishing store only.

The active clip and checked clips are separate. Captions, hashtags and manually edited schedules are keyed by clip ID. Switching tabs or using Back keeps these edits in memory. The Page and publishing mode are selected for the current review batch. The Add Clips picker uses the same recent Generated Clips query as the main library. Actual thumbnails come from existing exports where available. The composition reads file metrics with the existing media probe and uses generated resolution and size only when the probe supplies them.

## Data and service contracts

| Contract | Fields and usage |
| --- | --- |
| `PlatformCapabilities` | Platform identifier, display name and supported workflow labels. |
| `AccountIdentity`, `ConnectionState` | Page identifier, display name, demonstration provenance and available Page identities. The account dialog can connect, test and disconnect the built-in sample account. It has no credential fields. |
| `ClipReference`, `CaptionData` | Stable Generated Clips ID and cached display title, plus separate caption and hashtag text. Resolve the file and thumbnail from the current library row. |
| `PublishingDraft`, `ProposedSchedule` | Clip reference, caption, optional destination and optional local date, time and timezone ID. A schedule resolves to an aware UTC instant when validated. |
| `PublicationRecord` | Record ID, draft snapshot, job snapshot, demonstration provenance, optional publication timestamp and optional public URL. |
| `PublishingJobState`, `PublishingError` | Status, upload percentage, processing message, safe error message, retry availability and remote status text. `JobStatusDetails` renders those fields. |

`PublishingStudio` receives a `PublishingService` plus callbacks for listing and resolving Generated Clips. The service provides account actions, record retrieval, draft validation, submission, removal, retry preview and `protected_clip_ids()`. UI review validates current file availability before opening, then validates again on confirmation. Saving a draft remains available if a previously referenced clip disappears. A missing clip must be restored or removed from the proposal before publishing or scheduling can be previewed.

`MockPublishingService` returns labelled scheduled, published and failed samples separately from the saved local records. The retry preview supplies a Ready snapshot and leaves the sample history intact. No demo record has a public URL. Publish Now validates the Page and returns an explicit preview result with no publication record.

Save Drafts and Save Local Schedule upsert one record per Generated Clips ID. The store is a versioned JSON file beside the SQLite library, typically `autoclip.publishing.json`. `QLockFile` serializes writes and `QSaveFile` commits each batch atomically. Records store only clip IDs, display metadata and editable configuration. No media files, thumbnails or credentials are copied. A corrupt or unsupported file stays intact and is reported in the UI when accessed.

## Scheduling behavior

- Schedule for Later shows date, time and timezone controls for the active clip. A batch can use different dates, times and timezones by selecting and editing each clip.
- Auto Schedule takes checked clips, breaks them into consecutive days at the chosen posts-per-day rate, and assigns the chosen posting times in chronological order. Clip ordering can follow the composition, sort by title or reverse the composition. Each proposed row’s date and time can be edited before review.
- The default timezone comes from `QTimeZone.systemTimeZoneId()`. Validation rejects past times, invalid or ambiguous daylight-saving times and duplicate UTC slots for one Page. It checks the proposed batch and the other saved local schedules. Replacing an existing plan for a clip frees its previous slot. Samples are excluded from conflict detection.
- The content calendar displays saved schedules and the labelled demo schedule. Highlighted calendar days use the system timezone. Details retain the original timezone used to plan the post. The upcoming list can jump to a post’s date.

## Verification and limits

Native verification uses the actual source entry point on macOS 27.2.1 Apple Silicon with PySide6 6.8.3 and the Cocoa platform. It inserts ten local H.264/AAC files with thumbnails and one missing export in an isolated SQLite library. The files use a test pattern as playback fixtures. No personal library or app settings are required for the verification.

- Verified sidebar placement, landing, Facebook and Back navigation, all three tabs, demo connect and test, active preview playback and release, individual and bulk handoffs, caption and hashtag independence, Add Clips, Remove Active Clip, empty states and unavailable files.
- Verified scheduling field visibility, local draft saves, review and Publish Now preview, a 10-clip batch distributed over five days at 12:00 and 18:00, duplicate-slot feedback, editing a proposed time, calendar month changes and Today, review confirmation, persisted schedules, filters and search, Reschedule, and the labelled failed-job retry preview.
- Light, Dark and System were exercised, with narrow 760 px and wide 1415 px windows and captures at 2.0 and 2.5 device pixel ratios. The harness checked native Poppins, opaque dropdowns, horizontal overflow, vertical scrolling and the sticky footer. It also returned to the Project page and opened the existing General Settings modal. The local harness and captures are in `/tmp/autoclip-publishing-phase1/`, with PNG files under `native/` and `fractional/`.
- The focused Publishing Studio, Generated Clips and Project pytest runs passed 13 checks. The separate sidebar and wheel run passed all four assertions before an offscreen Qt thread-teardown abort. The wheel test reproduced the same abort at the pre-change checkpoint. Both native harness runs exited with status 0.
- Publishing Studio uses the shared hover animation. The scheduling fields expand immediately because the shared height animation snapped the Create scroll position back during a narrow-window interaction.
- The demo connection and unsaved composition are session state. Saved drafts and local schedules reopen from Manage Content after relaunch. Schedules do not execute when their time arrives. One saved record per clip is sufficient for the preview but cannot represent multiple future posts using the same clip.
- Runtime verification in native Windows PowerShell and the Windows OneDir package remains open. No launcher rebuild was needed for the macOS source checks.

## Phase 2 integration

1. After UI approval, replace the `MockPublishingService` construction in `MainWindow` with the Facebook adapter. Keep the view and service boundaries in place. Replace the demo dialog actions and copy inside `AccountConnection` with real account consent and Page discovery. Report connection and Page readiness from the adapter. Use the platform credential store for authorized secrets and keep them outside publishing records and diagnostic text.
2. Move live account and publishing work off the Qt UI thread. Extend the adapter/unit-of-work contract with async results and job-state notifications. Use stable job IDs and a durable queue with idempotent submission and reconciliation. Map upload progress, remote processing, scheduling, final publication, errors and retry eligibility into `PublishingJobState`. Replace the retry preview action with the adapter’s retry command. Render the verified permalink only after genuine publication. Keep demo records out of production history.
3. Extend storage protection before starting an upload or queueing an operation that must retain source media. The live service must report the stable ID of each queued, running or retryable job whose input is still required through `protected_clip_ids()`. Resolve those IDs to approved current library paths and capture verified file identity under the existing storage and cleanup synchronization. Feed the protected IDs into `MainWindow._storage_scan_options()` and honor them in `StorageService.scan()`, `clear_generated()`, and the individual and bulk Generated Clips deletion path. Revalidate holds when confirming and when acting on cleanup. Release them only when the service knows the file is no longer needed. A UI-held preview or a retained draft alone is not a Phase 1 publishing hold.
4. Keep real queue state durable and distinct from Phase 1 local previews. Decide with the owner whether existing local drafts may be imported. Any import must retain their preview provenance and require an explicit review before creating a live submission. Validate runtime behavior with approved accounts and representative files in the native Windows and macOS application builds.

## Phase 2 implementation status

- Replaced `MockPublishingService` in `MainWindow` with `FacebookPublishingService` (`autoclip_studio/publishing.py`) backed by `FacebookReelsClient` and `FacebookCredentialStore` (`autoclip_studio/facebook_api.py`), pinned to Meta Graph API `v27.0` with strict HTTPS allowlisting (`graph.facebook.com`, `rupload.facebook.com`).
- Preserved the approved Phase 1 workspace layout, sidebar route, tabs, and `MockPublishingService` (isolated for dev/tests). Updated `AccountConnection`, `JobStatusDetails`, `ManageContentTab`, `ReviewPublishingDialog`, and `ScheduleTab` for live Page ID + masked Page Access Token connection, permission diagnostics, streamed upload progress, `Refresh Status` reconciliation, safe `Retry`, `Cancel Upload`, and `Confirmed on Facebook` vs `Local draft schedule` labels.
- Wired `protected_clip_ids()` and `has_active_uploads()` into `MainWindow._storage_scan_options()`, `_prepare_storage_cleanup()`, `execute_clip_deletion()`, `StorageService.scan()`, and `StorageView`.
- See [Facebook Reels publishing guide](../guides/FACEBOOK_PUBLISHING.md) for full API, credential security, media spec, scheduling, troubleshooting, and manual live verification instructions.
