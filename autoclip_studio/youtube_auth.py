"""Browser profile preferences and safe diagnostics for yt-dlp's native cookie loader."""
from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path


BROWSERS = {
    "edge": "Microsoft Edge",
    "chrome": "Google Chrome",
    "firefox": "Firefox",
    "brave": "Brave",
}
DEFAULT_BROWSER = "edge" if sys.platform == "win32" else "auto"
COOKIELESS_OPTIONS = ("--ignore-config", "--no-cookies", "--no-cookies-from-browser", "--no-plugin-dirs")


@dataclass(frozen=True, slots=True)
class BrowserPreference:
    browser: str = DEFAULT_BROWSER
    profile: str = ""

    @classmethod
    def from_settings(cls, value: object) -> BrowserPreference:
        if not isinstance(value, dict):
            return cls()
        browser = value.get("browser")
        if not isinstance(browser, str) or browser not in (*BROWSERS, "auto", "disabled"):
            return cls()
        profile = value.get("profile")
        return cls(browser, profile if isinstance(profile, str) and browser in BROWSERS else "")


@dataclass(frozen=True, slots=True)
class SessionStatus:
    status: str
    message: str


def _profile_roots() -> dict[str, tuple[Path, ...]]:
    home = Path.home()
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
        roaming = Path(os.environ.get("APPDATA") or home / "AppData/Roaming")
        return {
            "edge": (local / "Microsoft/Edge/User Data",),
            "chrome": (local / "Google/Chrome/User Data",),
            "brave": (local / "BraveSoftware/Brave-Browser/User Data",),
            "firefox": (roaming / "Mozilla/Firefox/Profiles",),
        }
    if sys.platform == "darwin":
        base = home / "Library/Application Support"
        return {
            "edge": (base / "Microsoft Edge",),
            "chrome": (base / "Google/Chrome",),
            "brave": (base / "BraveSoftware/Brave-Browser",),
            "firefox": (base / "Firefox/Profiles",),
        }
    base = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return {
        "edge": (base / "microsoft-edge",),
        "chrome": (base / "google-chrome",),
        "brave": (base / "BraveSoftware/Brave-Browser",),
        "firefox": (base / "mozilla/firefox", home / ".mozilla/firefox",
                    home / ".var/app/org.mozilla.firefox/config/mozilla/firefox",
                    home / ".var/app/org.mozilla.firefox/.mozilla/firefox",
                    home / "snap/firefox/common/.mozilla/firefox"),
    }


def browser_profiles(browser: str) -> tuple[str, ...]:
    """List usable profile directories by filename, without opening a cookie database."""
    names = set()
    cookie_files = ("cookies.sqlite",) if browser == "firefox" else ("Network/Cookies", "Cookies")
    for root in _profile_roots().get(browser, ()):
        try:
            for path in root.iterdir():
                if ":" not in path.name and any((path / filename).is_file() for filename in cookie_files):
                    names.add(path.name)
        except OSError:
            continue
    return tuple(sorted(names, key=str.casefold))


def resolve_browser(preference: BrowserPreference) -> BrowserPreference | SessionStatus:
    if preference.browser == "disabled":
        return SessionStatus("Not configured", "Choose a browser in Settings → General to enable browser sign-in.")
    candidates = ("edge", "firefox", "chrome", "brave") if sys.platform == "win32" else (
        "firefox", "chrome", "edge", "brave",
    )
    if preference.browser == "auto":
        for browser in candidates:
            if browser_profiles(browser):
                return BrowserPreference(browser)
        return SessionStatus("Browser unavailable", "Open a supported browser and sign in to YouTube, then try again.")
    profiles = browser_profiles(preference.browser)
    if preference.profile and preference.profile not in profiles:
        return SessionStatus("Browser unavailable", "The selected browser profile was not found. Choose another profile.")
    if not profiles:
        name = BROWSERS[preference.browser]
        return SessionStatus("Browser unavailable", f"No cookie profile was found for {name}. Open it and sign in to YouTube.")
    return preference


def cookie_arguments(browser: BrowserPreference) -> list[str]:
    return ["--cookies-from-browser", browser.browser + (f":{browser.profile}" if browser.profile else "")]


def browser_session_error(output: str) -> SessionStatus | None:
    """Classify native loader errors without exposing subprocess output or cookie values."""
    low = output.lower().replace("’", "'")
    if ("no longer valid" in low and "cookies" in low) or any(
        term in low for term in ("expired cookies", "cookies have expired")
    ):
        return SessionStatus("Session expired", "Sign in again in the selected browser profile and retry.")
    if any(term in low for term in ("could not copy chrome cookie database", "database is locked", "sharing violation")):
        return SessionStatus("Authentication required", "Close all windows and background processes for the selected browser, then retry.")
    if "dpapi" in low or ("cookie" in low and ("decrypt" in low or "unsupported cookie version" in low)):
        return SessionStatus("Authentication required", "yt-dlp could not decrypt browser cookies. Try an authenticated Firefox profile or update yt-dlp.")
    if re.search(r"(could not find|no such file).*cookies database|(?:browser )?profile.*(?:not found|does not exist)", low):
        return SessionStatus("Browser unavailable", "The cookie database or profile was not found. Choose a different browser profile.")
    if any(term in low for term in ("failed to load cookies", "invalid cookies", "missing cookies", "could not read cookies")):
        return SessionStatus("Authentication required", "yt-dlp could not load usable cookies. Sign in to YouTube in the selected profile and retry.")
    if any(term in low for term in (
        "sign in to confirm", "confirm you're not a bot", "login required", "login is required", "requires authentication",
        "sign in to view", "sign in to access", "use --cookies", "private video", "members-only",
        "join this channel", "age-restricted", "confirm your age",
    )):
        return SessionStatus("Authentication required",
                             "Sign in to YouTube in the selected profile and check that the account can open the video.")
    return None
