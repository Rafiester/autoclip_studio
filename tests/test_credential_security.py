from __future__ import annotations

import json
import sys
from pathlib import Path

import keyring.backends.fail
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import secret_scan  # noqa: E402

from autoclip_studio.config import CredentialStorageError, SettingsStore, _strip_secrets
from autoclip_studio.database import Database
from autoclip_studio.diagnostics import redact, redact_response


class _DummyPlaintextKeyring:
    pass


def test_settings_store_refuses_insecure_keyring_without_plaintext_fallback(tmp_path: Path, monkeypatch) -> None:
    settings_path = tmp_path / "settings.json"
    store = SettingsStore(settings_path)
    secret_val = "sk-realkey9876543210abcdefghi"  # secret-scan: allow-test

    # FailKeyring must raise CredentialStorageError on set_api_key and return "" on read
    monkeypatch.setattr("autoclip_studio.config.keyring.get_keyring", lambda: keyring.backends.fail.Keyring())
    assert store.api_key("openai") == ""
    with pytest.raises(CredentialStorageError):
        store.set_api_key("openai", secret_val)

    # Plaintext keyring backend name must also be rejected cleanly
    class FakePlaintextKeyring:
        pass

    FakePlaintextKeyring.__name__ = "PlaintextKeyring"
    monkeypatch.setattr("autoclip_studio.config.keyring.get_keyring", lambda: FakePlaintextKeyring())
    assert store.api_key("gemini") == ""
    with pytest.raises(CredentialStorageError):
        store.set_api_key("gemini", secret_val)

    # settings.json must never contain any fallback secret
    store.save()
    assert secret_val not in settings_path.read_text(encoding="utf-8")


def test_strip_secrets_removes_all_sensitive_keys() -> None:
    dirty = {
        "active_provider": "openai",
        "providers": {
            "openai": {
                "model": "gpt-4o-mini",
                "api_key": "sk-secret",
                "x-goog-api-key": "AIzaSySecret",
                "app_secret": "meta-secret",
                "page_token": "EAA-secret",
                "nested": [{"Authorization": "Bearer secret", "keep": 42}],
            }
        },
    }
    cleaned = _strip_secrets(dirty)
    serialized = json.dumps(cleaned)
    assert "sk-secret" not in serialized
    assert "AIzaSySecret" not in serialized
    assert "meta-secret" not in serialized
    assert "EAA-secret" not in serialized
    assert "Bearer secret" not in serialized
    assert cleaned["providers"]["openai"]["nested"] == [{"keep": 42}]


def test_database_redacts_errors_and_diagnostics_redacts_provider_tokens(tmp_path: Path) -> None:
    db = Database(tmp_path / "sec.db")
    pid = db.create_project("https://youtube.com/watch?v=dQw4w9WgXcQ", {"provider": "openai", "model": "gpt-4o"})
    fake_fb = "EAA" + "Z9qW8xY7vU6tS5rQ4pO3nM2lK1"  # secret-scan: allow-test
    fake_hf = "hf_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3"  # secret-scan: allow-test
    db.update_project(
        pid,
        status="failed",
        error=f"Request failed with Authorization: Bearer {fake_fb} and token {fake_hf}",
    )
    row = db.get_project(pid)
    assert row is not None
    assert fake_fb not in row["error"]
    assert fake_hf not in row["error"]
    assert "[REDACTED]" in row["error"]

    resp_json = json.dumps({"error": {"access_token": fake_fb, "message": f"bad {fake_hf}"}})
    scrubbed = redact_response(resp_json)
    assert fake_fb not in scrubbed
    assert fake_hf not in scrubbed
    assert redact(f"Authorization: Bearer {fake_fb}") == "Authorization: [REDACTED]"


def test_secret_scanner_detects_exposed_credentials_and_passes_on_repo() -> None:
    leaked_google = "AIzaSyA" + "B1c2D3e4F5g6H7i8J9k0L1m2N3o4P5q6"  # 39 chars
    findings = secret_scan.scan_text(f'token_val = "{leaked_google}"\n', "autoclip_studio/leaked.py")
    assert len(findings) == 1
    assert findings[0].rule == "google_api_key"
    assert leaked_google not in repr(findings[0])  # Never expose raw value

    assign_findings = secret_scan.scan_text(f'{"API"}_KEY = "some_custom_raw_secret_value_12345"\n', "autoclip_studio/leaked.py")
    assert any(item.rule == "hardcoded_secret_assignment" for item in assign_findings)

    assert secret_scan._is_forbidden_filename(".env")
    assert secret_scan._is_forbidden_filename("settings.json")
    assert secret_scan._is_forbidden_filename("autoclip.db")
    assert not secret_scan._is_forbidden_filename(".env.example")

    assert secret_scan.main(["--all"]) == 0
