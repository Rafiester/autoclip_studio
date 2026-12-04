# AI Director Provider Integration

The AI Comedy Director strictly reuses AutoClip Studio's existing AI provider configuration, OS credential store, retry logic, cancellation hooks, and HTTP client without creating a second provider subsystem or credential manager.

## Reused Components

- **`autoclip_studio/config.py`**:
  - `SettingsStore.resolve_provider_config(provider_override, model_override)` resolves the active provider (`gemini`, `openai`, `custom`), model, custom base URL, and API key from Windows Credential Manager / macOS Keychain.
  - `_strip_secrets()` prevents API keys from leaking into JSON settings files.
- **`autoclip_studio/providers.py`**:
  - Existing `AIProvider.complete()` and `AIProvider.complete_video()` remain intact for AI Auto Clipping.
  - Non-breaking `AIProvider.complete_with_meta(system, prompt, *, images=(), max_output_tokens=None, cancel_event=None)` returns `(response_text, meta)` including provider-reported token usage (`input_tokens`, `output_tokens`, `total_tokens`) when returned by the API (`usageMetadata` for Gemini, `usage` for OpenAI/compatible).
  - Supports structured JSON output mode (`responseMimeType: "application/json"` on Gemini; `response_format: {"type": "json_object"}` on OpenAI/compatible) with automatic HTTP 400 fallback to plain-text JSON prompting.
  - Supports bounded JPEG images (`inlineData` on Gemini; `image_url` base64 data URI on OpenAI/compatible) only when Visual Context mode is explicitly approved.
  - Inherits existing retry/backoff (`Retry-After`), URL validation (rejecting non-HTTP/S and cloud metadata endpoints), timeouts, cancellation (`cancel_event`), and API key redaction in errors/logs.

## Provider Capability Discovery

`discover_provider_capabilities(settings, provider_override, model_override)` in `autoclip_studio/manual_ai_director/provider_adapter.py` inspects the active provider configuration conservatively:

| Provider | Text Analysis | Structured JSON | Visual Frames | Notes |
| --- | --- | --- | --- | --- |
| `gemini` | Yes | Native `application/json` + fallback | Yes (`inlineData` JPEG) | Reads key from OS Keyring via `SettingsStore`. |
| `openai` | Yes | `json_object` + fallback | Conservative model-name heuristic (`gpt-4o`, `gpt-4.1`, `gpt-5`, `o4`, `vision`, etc.) | Falls back cleanly to Text Analysis if vision is unconfirmed. |
| `custom` (OpenAI-compatible / local Ollama / LM Studio) | Yes | `json_object` with HTTP 400 plain-text fallback | Conservative (`False` unless model name advertises vision) | Works with local endpoints without requiring API keys where allowed by endpoint config. |

When an API key is missing, a model is unsupported, or the network is unavailable:
- `LiveDirectorProvider` raises a clear, secret-redacted configuration/runtime error.
- `AIComedyDirectorService` catches provider failures and falls back cleanly without breaking Manual Clipping, subtitles, manual effects, or exports.

## Testing Without Spending User Credits

- Automated unit, integration, real-media, and UI tests use `MockDirectorProvider` implementing the exact same `DirectorProvider` protocol (`complete(...) -> DirectorProviderResponse`).
- Live paid provider calls are never executed automatically during test runs unless explicitly authorized by the user.
