"""Centralized runtime, dependency, model, cache, and temp path resolution for AutoClip Studio.

All application-managed downloadable components (managed Python builds, virtual
environments, CLI media tools, Whisper/MLX/audio-enhancement models,
package caches, Python bytecode caches, and temporary scratch files) resolve
through this module so paths are never scattered or hardcoded across the codebase.

Source checkout runs keep runtime state inside ``<repo>/runtime`` (or
``AUTOCLIP_RUNTIME_DIR``). Installed / frozen builds resolve runtime state
inside the writable per-user application data directory rather than inside a
read-only ``Program Files`` directory or macOS ``.app`` bundle.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

try:
    from platformdirs import user_data_dir
except ImportError:  # Allow bootstrap/tooling checks before venv packages are installed.
    def user_data_dir(appname: str, appauthor: str | None = None, **_kw: object) -> str:
        if sys.platform == "darwin":
            return str(Path.home() / "Library" / "Application Support" / appname)
        if os.name == "nt":
            base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
            return str(base / appauthor / appname if appauthor else base / appname)
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
        return str(base / appname)

APP_DIR_NAME = "AutoClip Studio"
APP_AUTHOR_NAME = "AutoClip"


def resolve_app_root() -> Path:
    """Return the application root directory (checkout root or frozen bundle base)."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def is_checkout_root(root: Path | None = None) -> bool:
    """Return True when ``root`` is an interactive source checkout rather than a frozen/installed bundle."""
    if getattr(sys, "frozen", False):
        return False
    base = root or resolve_app_root()
    if any(part.endswith(".app") for part in base.parts):
        return False
    return (base / "scripts" / "setup.py").is_file() and (base / "main.py").is_file()


def _dir_is_writable(path: Path) -> bool:
    probe = path if path.exists() else path.parent
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return os.access(probe, os.W_OK)


def resolve_data_root(app_root: Path | None = None) -> Path:
    """Return the persistent user data root (settings, database, exported clips, logs)."""
    configured = os.environ.get("AUTOCLIP_DATA_DIR", "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        if not candidate.is_absolute():
            candidate = (app_root or resolve_app_root()) / candidate
        return candidate.resolve()
    return Path(user_data_dir(APP_DIR_NAME, APP_AUTHOR_NAME)).resolve()


def resolve_runtime_root(app_root: Path | None = None, data_root: Path | None = None) -> Path:
    """Return the consolidated root for all downloadable runtime dependencies and caches."""
    explicit = os.environ.get("AUTOCLIP_RUNTIME_DIR", "").strip()
    base_root = (app_root or resolve_app_root()).resolve()
    resolved_data = (data_root or resolve_data_root(base_root)).resolve()
    if explicit:
        cand = Path(explicit).expanduser()
        return cand.resolve() if cand.is_absolute() else (base_root / cand).resolve()

    # Frozen builds, isolated .app bundles, or read-only install directories must
    # resolve runtime inside the writable user data directory.
    if not is_checkout_root(base_root) or not _dir_is_writable(base_root):
        return resolved_data / "runtime"
    return base_root / "runtime"


@dataclass(frozen=True, slots=True)
class RuntimeLayout:
    """Resolved runtime directory hierarchy rooted at ``runtime_root``."""

    app_root: Path
    data_root: Path
    runtime_root: Path
    python_dir: Path
    venv_dir: Path
    tools_dir: Path
    models_dir: Path
    cache_dir: Path
    temp_dir: Path

    @property
    def ffmpeg_dir(self) -> Path:
        return self.tools_dir / "ffmpeg"

    @property
    def package_tools_dir(self) -> Path:
        return self.tools_dir / "package"

    @property
    def speech_engines_dir(self) -> Path:
        return self.tools_dir / "speech-engines"

    @property
    def uv_cache_dir(self) -> Path:
        return self.cache_dir / "uv"

    @property
    def pycache_dir(self) -> Path:
        return self.cache_dir / "pycache"

    @property
    def hf_home_dir(self) -> Path:
        return self.cache_dir / "huggingface"

    @property
    def xdg_cache_dir(self) -> Path:
        return self.cache_dir / "xdg"

    @property
    def torch_home_dir(self) -> Path:
        return self.models_dir / "torch"

    @property
    def whisper_models_dir(self) -> Path:
        return self.models_dir

    @property
    def audio_enhancement_models_dir(self) -> Path:
        return self.models_dir / "audio_enhancement"

    @property
    def deepfilternet_models_dir(self) -> Path:
        return self.models_dir / "deepfilternet"

    @property
    def demucs_models_dir(self) -> Path:
        return self.models_dir / "demucs"

    def ensure_directories(self) -> None:
        for directory in (
            self.data_root,
            self.runtime_root,
            self.python_dir,
            self.tools_dir,
            self.models_dir,
            self.cache_dir,
            self.temp_dir,
            self.uv_cache_dir,
            self.pycache_dir,
            self.hf_home_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


def build_runtime_layout(
    *,
    app_root: Path | None = None,
    data_root: Path | None = None,
    runtime_root: Path | None = None,
) -> RuntimeLayout:
    base_app = (app_root or resolve_app_root()).resolve()
    base_data = (data_root or resolve_data_root(base_app)).resolve()
    base_rt = (runtime_root or resolve_runtime_root(base_app, base_data)).resolve()
    return RuntimeLayout(
        app_root=base_app,
        data_root=base_data,
        runtime_root=base_rt,
        python_dir=base_rt / "python",
        venv_dir=base_rt / "venv",
        tools_dir=base_rt / "tools",
        models_dir=base_rt / "models",
        cache_dir=base_rt / "cache",
        temp_dir=base_rt / "temp",
    )


def resolve_venv_dir(root: Path | None = None, layout: RuntimeLayout | None = None) -> Path:
    """Resolve the active project virtual environment (`runtime/venv` primary, valid `.venv` legacy fallback)."""
    if getattr(sys, "frozen", False) and root == RUNTIME_LAYOUT.app_root:
        root = None
    active_root = root or (layout or RUNTIME_LAYOUT).app_root
    rt_venv = (root / "runtime" / "venv") if root is not None else (layout or RUNTIME_LAYOUT).venv_dir
    legacy_venv = active_root / ".venv"
    legacy_ready = (legacy_venv / "pyvenv.cfg").is_file() and (
        (legacy_venv / "Scripts" / "python.exe").is_file() or (legacy_venv / "bin" / "python3").is_file()
    )
    if not rt_venv.is_dir() and legacy_ready:
        return legacy_venv
    return rt_venv


def resolve_python_dir(root: Path | None = None, layout: RuntimeLayout | None = None) -> Path:
    """Resolve the managed Python directory (`runtime/python` primary, valid `.runtime` legacy fallback)."""
    if getattr(sys, "frozen", False) and root == RUNTIME_LAYOUT.app_root:
        root = None
    active_root = root or (layout or RUNTIME_LAYOUT).app_root
    rt_py = (root / "runtime" / "python") if root is not None else (layout or RUNTIME_LAYOUT).python_dir
    legacy_py = active_root / ".runtime"
    legacy_ready = legacy_py.is_dir() and (
        any(legacy_py.glob("cpython-*/Lib/os.py")) or any(legacy_py.glob("cpython-*/lib/python*/os.py"))
    )
    if not rt_py.is_dir() and legacy_ready:
        return legacy_py
    return rt_py


def resolve_tools_dir(root: Path | None = None, layout: RuntimeLayout | None = None) -> Path:
    """Resolve the managed tools directory (`runtime/tools` primary, `tools` legacy fallback)."""
    if getattr(sys, "frozen", False) and root == RUNTIME_LAYOUT.app_root:
        root = None
    if root is not None:
        rt_tools = root / "runtime" / "tools"
        legacy_tools = root / "tools"
        if rt_tools.is_dir() or not legacy_tools.is_dir():
            return rt_tools
        return legacy_tools
    active = layout or RUNTIME_LAYOUT
    if active.tools_dir.is_dir() or not (active.app_root / "tools").is_dir():
        return active.tools_dir
    return active.app_root / "tools"


def resolve_uv_cache_dir(root: Path | None = None, layout: RuntimeLayout | None = None) -> Path:
    if root is not None:
        return root / "runtime" / "cache" / "uv"
    return (layout or RUNTIME_LAYOUT).uv_cache_dir


def configure_runtime_environment(
    layout: RuntimeLayout | None = None,
    *,
    force: bool = False,
    target_env: os._Environ[str] | dict[str, str] | None = None,
) -> dict[str, str]:
    """Configure centralized cache, bytecode, model, and temp env vars before library initialization."""
    active = layout or RUNTIME_LAYOUT
    active.ensure_directories()
    env_target = os.environ if target_env is None else target_env
    mapping = {
        "AUTOCLIP_RUNTIME_DIR": str(active.runtime_root),
        "AUTOCLIP_TEMP_DIR": str(active.temp_dir),
        "UV_PYTHON_INSTALL_DIR": str(active.python_dir),
        "UV_CACHE_DIR": str(active.uv_cache_dir),
        "PYTHONPYCACHEPREFIX": str(active.pycache_dir),
        "HF_HOME": str(active.hf_home_dir),
        "HF_HUB_CACHE": str(active.models_dir),
        "HF_XET_CACHE": str(active.hf_home_dir / "xet"),
        "TORCH_HOME": str(active.torch_home_dir),
        "XDG_CACHE_HOME": str(active.xdg_cache_dir),
        "DEEPFILTERNET_CACHE": str(active.deepfilternet_models_dir),
        "DF_CACHE_DIR": str(active.deepfilternet_models_dir),
    }
    for key, value in mapping.items():
        if force or not env_target.get(key):
            env_target[key] = value
    if target_env is None:
        try:
            sys.pycache_prefix = str(env_target["PYTHONPYCACHEPREFIX"])
        except Exception:
            pass
    return mapping


def runtime_env_overlay(
    root: Path | None = None,
    layout: RuntimeLayout | None = None,
    *,
    base: dict[str, str] | None = None,
    include_temp: bool = False,
) -> dict[str, str]:
    """Return an environment dictionary enforcing centralized runtime paths for subprocesses."""
    active = build_runtime_layout(app_root=root) if root is not None else (layout or RUNTIME_LAYOUT)
    env = dict(os.environ if base is None else base)
    env.update({
        "AUTOCLIP_RUNTIME_DIR": str(active.runtime_root),
        "AUTOCLIP_TEMP_DIR": str(active.temp_dir),
        "UV_PYTHON_INSTALL_DIR": str(active.python_dir),
        "UV_CACHE_DIR": str(active.uv_cache_dir),
        "PYTHONPYCACHEPREFIX": str(active.pycache_dir),
        "PYTHONIOENCODING": "utf-8",
        "HF_HOME": str(active.hf_home_dir),
        "HF_HUB_CACHE": str(active.models_dir),
        "HF_XET_CACHE": str(active.hf_home_dir / "xet"),
        "TORCH_HOME": str(active.torch_home_dir),
        "XDG_CACHE_HOME": str(active.xdg_cache_dir),
        "DEEPFILTERNET_CACHE": str(active.deepfilternet_models_dir),
        "DF_CACHE_DIR": str(active.deepfilternet_models_dir),
    })
    if include_temp:
        active.temp_dir.mkdir(parents=True, exist_ok=True)
        temp_str = str(active.temp_dir)
        env["TMPDIR"] = temp_str
        env["TEMP"] = temp_str
        env["TMP"] = temp_str
    return env


RUNTIME_LAYOUT = build_runtime_layout()
