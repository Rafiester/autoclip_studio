from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from .runtime_paths import (
    RUNTIME_LAYOUT,
    build_runtime_layout,
    configure_runtime_environment,
    resolve_python_dir,
    resolve_tools_dir,
    resolve_venv_dir,
)

APP_ROOT = RUNTIME_LAYOUT.app_root
PACKAGE_ROOT = Path(__file__).resolve().parent
ASSETS_DIR = PACKAGE_ROOT / "assets"
DATA_ROOT = RUNTIME_LAYOUT.data_root
RUNTIME_ROOT = RUNTIME_LAYOUT.runtime_root
PYTHON_DIR = RUNTIME_LAYOUT.python_dir
VENV_DIR = RUNTIME_LAYOUT.venv_dir
TOOLS_DIR = RUNTIME_LAYOUT.tools_dir
CACHE_DIR = RUNTIME_LAYOUT.cache_dir
OUTPUT_DIR = DATA_ROOT / "output"
LOG_DIR = DATA_ROOT / "logs"
MODEL_CACHE = RUNTIME_LAYOUT.models_dir
TEMP_DIR = RUNTIME_LAYOUT.temp_dir
DB_PATH = DATA_ROOT / "autoclip.db"
SETTINGS_PATH = DATA_ROOT / "settings.json"


def asset_path(name: str) -> Path:
    """Resolve a bundled brand or UI asset path independent of working directory."""
    for base in (ASSETS_DIR, APP_ROOT / "assets", APP_ROOT):
        candidate = base / name
        if candidate.is_file():
            return candidate
    return ASSETS_DIR / name


def ensure_directories() -> None:
    RUNTIME_LAYOUT.ensure_directories()
    for directory in (DATA_ROOT, CACHE_DIR, OUTPUT_DIR, LOG_DIR, TEMP_DIR):
        directory.mkdir(parents=True, exist_ok=True)


def make_temp_dir(prefix: str = "autoclip-", *, dir: Path | None = None) -> Path:
    """Create a temporary directory inside the centralized runtime/temp root (or explicit `dir`)."""
    parent = Path(dir) if dir is not None else TEMP_DIR
    parent.mkdir(parents=True, exist_ok=True)
    return Path(mkdtemp(prefix=prefix, dir=parent))


def temp_directory(prefix: str = "autoclip-", *, dir: Path | None = None) -> TemporaryDirectory[str]:
    """Return a TemporaryDirectory context manager rooted in runtime/temp (or explicit `dir`)."""
    parent = Path(dir) if dir is not None else TEMP_DIR
    parent.mkdir(parents=True, exist_ok=True)
    return TemporaryDirectory(prefix=prefix, dir=str(parent))


def bundled_binary(name: str, *, root: Path | None = None) -> Path | None:
    base = root or APP_ROOT
    suffix = ".exe" if os.name == "nt" else ""
    rt_tools = build_runtime_layout(app_root=root).tools_dir if root is not None else TOOLS_DIR
    resolved_tools = resolve_tools_dir(root) if root is not None else TOOLS_DIR
    candidates: list[Path] = []
    for tools_base in dict.fromkeys((rt_tools, resolved_tools, base / "tools")):
        candidates.extend([
            tools_base / "ffmpeg" / "bin" / f"{name}{suffix}",
            tools_base / "ffmpeg" / f"{name}{suffix}",
            tools_base / "package" / f"{name}{suffix}",
            tools_base / f"{name}{suffix}",
        ])
    if os.name != "nt":
        candidates.extend([
            Path("/opt/homebrew/opt/ffmpeg-full/bin") / name,
            Path("/usr/local/opt/ffmpeg-full/bin") / name,
            Path("/opt/homebrew/bin") / name,
            Path("/usr/local/bin") / name,
        ])
    return next((path for path in candidates if path.is_file()), None)


__all__ = [
    "APP_ROOT",
    "ASSETS_DIR",
    "CACHE_DIR",
    "DATA_ROOT",
    "DB_PATH",
    "LOG_DIR",
    "MODEL_CACHE",
    "OUTPUT_DIR",
    "PACKAGE_ROOT",
    "PYTHON_DIR",
    "RUNTIME_LAYOUT",
    "RUNTIME_ROOT",
    "SETTINGS_PATH",
    "TEMP_DIR",
    "TOOLS_DIR",
    "VENV_DIR",
    "asset_path",
    "bundled_binary",
    "configure_runtime_environment",
    "ensure_directories",
    "make_temp_dir",
    "resolve_python_dir",
    "resolve_tools_dir",
    "resolve_venv_dir",
    "temp_directory",
]

