# Facebook Reels Publishing in AutoClip Studio

AutoClip Studio's Publishing Studio integrates directly with Meta's official **Facebook Reels Publishing API** to upload, publish, and schedule vertical Reels to authorized Facebook Pages.

## Verified API Version & Endpoints

- **Pinned Graph API Version:** `v27.0` (`FACEBOOK_GRAPH_API_VERSION = "v27.0"`)
- **Strict Host Allowlist:** Requests and credentials are permitted **only** over HTTPS to:
  - `https://graph.facebook.com/v27.0/...`
  - `https://rupload.facebook.com/...`
- Any unexpected redirect, non-HTTPS URL, or non-allowlisted upload host is rejected before transmitting credentials.

## Architecture

| Module | Responsibility |
| --- | --- |
| [`autoclip_studio/facebook_api.py`](../../autoclip_studio/facebook_api.py) | Meta Graph API `v27.0` Reels client (`start`, streamed `rupload`, `finish`, `status`), FFprobe media validation, secret redaction, host allowlist, and OS credential store wrapper (`FacebookCredentialStore`). |
| [`autoclip_studio/publishing.py`](../../autoclip_studio/publishing.py) | Data contracts, local timezone-aware schedule utilities, isolated `MockPublishingService` (dev/tests only), and production `FacebookPublishingService` (durable version-2 store, sequential background queue worker, duplicate protection, restart recovery, remote reconciliation, and storage protection reporting). |
| [`autoclip_studio/ui/publishing_controls.py`](../../autoclip_studio/ui/publishing_controls.py) | `AccountConnection` (Page ID + masked Page Access Token connection, Test Connection, Disconnect, expandable permission/API diagnostics) and `JobStatusDetails` (real byte/speed progress + expandable redacted technical details). |
| [`autoclip_studio/ui/publishing_workspace.py`](../../autoclip_studio/ui/publishing_workspace.py) | Landing page, Facebook workspace, live queue/record signal wiring, and `ManageContentTab` (real filters, `Refresh Status`, safe `Retry`, `Cancel Upload`, verified `Open Published Post`, `Remove Local Record`). |
| [`autoclip_studio/ui/publishing_create.py`](../../autoclip_studio/ui/publishing_create.py) | Multi-clip composition, per-clip captions/hashtags, media preview, and destination Page selection. |
| [`autoclip_studio/ui/publishing_schedule.py`](../../autoclip_studio/ui/publishing_schedule.py) | Native calendar distinguishing `Confirmed on Facebook` vs `Local draft schedule`, `AutoScheduleDialog`, and explicit `ReviewPublishingDialog` confirmation. |
| [`autoclip_studio/storage.py`](../../autoclip_studio/storage.py) & [`autoclip_studio/gui.py`](../../autoclip_studio/gui.py) | Protects local clips referenced by drafts, active uploads, unconfirmed schedules, and retryable jobs from `Clear Generated Clips` and Generated Clips deletion. |

## Meta Developer Setup & Facebook Page Requirements

1. **Facebook Page Required:** Meta's Reels Publishing API supports **Facebook Pages only** (publishing to personal profiles via API is not supported).
2. **Page Role / Task:** The authorizing user must hold the `CREATE_CONTENT` (or `MANAGE`) task on the target Page.
3. **Permissions:**
   - `pages_manage_posts` *(required to upload, publish, and schedule Reels on behalf of a Page)*
   - `pages_read_engagement` *(required to inspect Page video/post status and metadata)*
   - `pages_show_list` *(optional; enables automatic Page discovery via `/me/accounts` when supported by the token)*
4. **Obtaining a Page Access Token (Personal-Use MVP):**
   - Open the [Meta Graph API Explorer](https://developers.facebook.com/tools/explorer/) with your Meta App.
   - Select your target Page under **User or Page** and request `pages_manage_posts`, `pages_read_engagement`, and `pages_show_list`.
   - Copy the numeric **Facebook Page ID** and the generated **Page Access Token**.
   - In AutoClip Studio: open **Publishing Studio → Facebook → Connect Account**, paste the Page ID and Page Access Token, and click **Connect Account**.
   - AutoClip Studio never collects Facebook usernames/passwords, never extracts browser cookies, never embeds a Meta App Secret, and never uses browser automation.

## App Review & OAuth Considerations

- While your Meta App is in **Development Mode**, App Roles (Admins, Developers, Testers) can publish to Pages they manage using Standard Access.
- Distributing multi-user Facebook Login OAuth to external users requires **Meta App Review** for **Advanced Access** on `pages_manage_posts`, `pages_read_engagement`, and `pages_show_list`, plus a backend OAuth redirect/token-exchange service so no Meta App Secret is ever embedded in a desktop client.

## Secure Credential Storage

- Page Access Tokens are stored exclusively in the operating system's secure credential manager via `keyring`:
  - **macOS:** macOS Keychain
  - **Windows:** Windows Credential Manager
- If secure credential storage is unavailable (`fail`, `null`, or `plaintext` keyring backends), AutoClip Studio **fails safely** with an error and never falls back to plain-text storage.
- Tokens are never written to `settings.json`, `autoclip.publishing.json`, publishing drafts, queue manifests, logs, or diagnostic UI strings. All error messages pass through `redact_secrets()`.
- Clicking **Disconnect** deletes the stored token from OS secure storage without deleting any published Facebook Reels.

## Supported Media Requirements

Before uploading, AutoClip Studio validates local clips using FFprobe without modifying or auto-reencoding existing files:

- **Container:** `.mp4` (recommended) or `.mov`
- **Aspect Ratio:** Vertical `9:16` (`height > width`)
- **Resolution:** Minimum `540 × 960` (recommended `1080 × 1920`)
- **Duration:** `3` to `90` seconds
- **Video Codec:** `H.264` or `HEVC` (`H.265`)
- **Audio Codec:** `AAC` (when an audio stream is present)
- **File Size:** Up to `1 GB` direct upload cap
- **Rate Limit:** Meta enforces up to `30` API-published Reels per Page within a 24-hour rolling window.

## Upload, Remote Scheduling, Retry & Reconciliation

1. **Explicit Confirmation Required:** No clip is ever uploaded or published automatically upon entering Publishing Studio, editing captions, or completing rendering.
2. **Reels Upload Lifecycle:**
   - `POST /{page_id}/video_reels` (`upload_phase=start`) → returns `video_id` and validated `rupload.facebook.com` URL. `remote_video_id` is persisted immediately before transfer begins.
   - `POST {upload_url}` (`Authorization: OAuth <token>`, `offset`, `file_size`) → streams 256 KB chunks directly from disk while reporting real bytes uploaded, percentage, and speed.
   - `POST /{page_id}/video_reels` (`upload_phase=finish`, `video_id`, `video_state=PUBLISHED|SCHEDULED`, `description`, optional `scheduled_publish_time`).
   - `GET /{video_id}?fields=status,permalink_url,post_id` → verifies remote processing and publication/schedule state before marking `Published` or `Confirmed on Facebook`. Public URLs are only saved when returned by Meta (`permalink_url`); URLs are never fabricated.
3. **Remote Scheduling Constraints:**
   - Supported via `video_state=SCHEDULED` with Unix timestamp `scheduled_publish_time`.
   - Must be between **10 minutes** and **29 days** in the future (timezone-aware, supporting `Asia/Jakarta` and all system IANA timezones, rejecting ambiguous DST times and duplicate slots).
   - Calendar and Manage Content explicitly distinguish **Confirmed on Facebook** (will publish even while AutoClip Studio is closed) from **Local draft schedule** (saved only on this device; no background daemon runs when closed).
4. **Duplicate Protection & Recovery:**
   - If finalization times out or returns an ambiguous network error, the record enters **Status Unknown** (never falsely marked **Published**).
   - On retry or application restart, any job with a persisted `remote_video_id` reconciles via `GET /{video_id}` **first** before taking action: already published/scheduled Reels are updated without re-calling `finish`, and partially uploaded transfers resume using `bytes_transferred`.

## Storage & Cache Cleanup Protections

- `FacebookPublishingService.protected_clip_ids()` protects local video files referenced by local drafts, queued/active uploads, unconfirmed schedules, retryable failures, and `Status Unknown` records.
- **Clear Generated Clips** and Generated Clips file deletion block silent deletion of protected clips and display `"Some clips are required by pending publishing jobs."`
- Cleanup is blocked while active publishing uploads are running to prevent race conditions.
- Once a Reel is verified **Published** or **Confirmed on Facebook** (`remote_scheduled=True`), local file protection is released; deleting an eligible local clip or removing a local publishing record never deletes the published Facebook Reel.

## Manual Live End-to-End Verification Checklist

When an authorized test Facebook Page and Page Access Token are available:

1. Open **Publishing Studio → Facebook → Connect Account**, enter the test Page ID and Page Access Token, and verify the returned Page name and permissions via **Test Connection**.
2. Send a valid `1080 × 1920`, H.264/AAC, `10–30s` clip from **Generated Clips → Publish**, review caption and hashtags, and approve **Publish Now** (requires explicit owner authorization).
3. Confirm live upload progress, remote processing transition, verified `Published` status, and working **Open Published Post** link.
4. Repeat with **Schedule for Later** (e.g., 30 minutes ahead in `Asia/Jakarta`), confirm `Confirmed on Facebook`, restart AutoClip Studio, and verify the confirmed schedule persists.
5. Verify **Disconnect** removes the stored token from OS Keychain / Credential Manager without affecting published Reels.

## Troubleshooting

- **Reconnect your Facebook Page:** Token expired (`code 190`) or removed from OS Keychain. Generate a fresh Page Access Token and click **Reconnect**.
- **Publishing permission is missing:** Token lacks `pages_manage_posts` or the user lacks `CREATE_CONTENT` on the target Page.
- **Selected video is incompatible:** Re-export as vertical `9:16`, `≥ 540×960`, `3–90s`, H.264 MP4 with AAC audio.
- **Scheduling is unavailable:** Ensure the scheduled time is between 10 minutes and 29 days ahead and that the Page supports Reels scheduling.
- **Status Unknown:** Use **More Actions → Refresh Status** in Manage Content to reconcile the verified state with Facebook before retrying.
