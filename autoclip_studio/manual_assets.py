"""Local Asset Library for Manual Clipping Phase 3 (bundled original assets + user imports).

Security & licensing guarantees:
  - Bundled graphic overlays and sound effects are 100% original procedurally
    generated assets under CC0-1.0 (zero copyrighted third-party memes/SFX).
  - Asset IDs resolve strictly through validated manifests (no path traversal or
    arbitrary filesystem access from editing plans or future Phase 4 AI output).
  - User imports inspect real media streams via OpenCV/FFprobe rather than trusting
    file extensions, reject scripts/archives, and removing a library entry NEVER
    deletes the user's original file.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
import math
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Any, Sequence
from uuid import uuid4
import wave

if TYPE_CHECKING:
    import numpy as np

from .media import probe
from .paths import ASSETS_DIR, CACHE_DIR, DATA_ROOT
from .process import ProcessManager

BUNDLED_LIBRARY_DIR = ASSETS_DIR / "manual_library"
BUNDLED_MANIFEST_PATH = BUNDLED_LIBRARY_DIR / "manifest.json"
USER_LIBRARY_DIR = DATA_ROOT / "manual_assets"
USER_MANIFEST_PATH = USER_LIBRARY_DIR / "user_manifest.json"
ASSET_THUMB_CACHE_DIR = CACHE_DIR / "manual-asset-thumbs"

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".mkv", ".webm"})
AUDIO_EXTENSIONS = frozenset({".wav", ".mp3", ".ogg", ".m4a", ".flac", ".aac"})
FORBIDDEN_EXTENSIONS = frozenset({
    ".exe", ".bat", ".cmd", ".ps1", ".sh", ".py", ".js", ".vbs", ".dll",
    ".zip", ".tar", ".gz", ".7z", ".rar", ".msi", ".dmg", ".app",
})

MAX_IMAGE_BYTES = 25 * 1024 * 1024
MAX_AUDIO_BYTES = 25 * 1024 * 1024
MAX_VIDEO_BYTES = 150 * 1024 * 1024
MAX_THUMB_FILES = 200
_SAFE_ASSET_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")

ASSET_CATEGORIES: tuple[str, ...] = (
    "speed_lines",
    "pointers",
    "annotations",
    "reaction",
    "meme",
    "pip_video",
    "comedy",
    "impact",
    "transition",
    "tension",
    "failure",
    "celebration",
    "custom",
)


@dataclass(frozen=True)
class AssetRecord:
    id: str
    kind: str  # "graphic" | "image" | "video" | "audio"
    name: str
    path: Path
    category: str
    tags: tuple[str, ...] = ()
    description: str = ""
    file_format: str = ""
    size_bytes: int = 0
    width: int = 0
    height: int = 0
    duration_ms: int = 0
    sample_rate: int = 0
    channels: int = 0
    has_audio: bool = False
    license: str = "User-provided local asset"
    attribution: str = ""
    origin: str = "user"  # "bundled" | "user"
    checksum: str = ""

    @property
    def available(self) -> bool:
        try:
            return self.path.is_file() and self.path.stat().st_size > 0
        except OSError:
            return False


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:24]


# ---------------------------------------------------------------------------
# Original Procedural Bundled Asset Generator (100% Original / CC0-1.0)
# ---------------------------------------------------------------------------

def _generate_speed_lines_png(out_path: Path, *, dark: bool) -> tuple[int, int]:
    """Generate a clean 1280x720 transparent RGBA anime speed-line burst keeping center clear."""
    import cv2
    import numpy as np

    w, h = 1280, 720
    img = np.zeros((h, w, 4), dtype=np.uint8)
    cx, cy = w / 2.0, h / 2.0
    rng = np.random.default_rng(202603 if dark else 202604)
    color = (15, 18, 28, 235) if dark else (248, 250, 255, 225)
    outer_r = math.hypot(cx, cy) * 1.08
    for i in range(96):
        angle = (i / 96.0) * 2.0 * math.pi + float(rng.uniform(-0.018, 0.018))
        inner_r = float(rng.uniform(250.0, 355.0))
        half_w = float(rng.uniform(0.008, 0.022))
        p_in = (int(round(cx + math.cos(angle) * inner_r)), int(round(cy + math.sin(angle) * inner_r)))
        p_out1 = (int(round(cx + math.cos(angle - half_w) * outer_r)), int(round(cy + math.sin(angle - half_w) * outer_r)))
        p_out2 = (int(round(cx + math.cos(angle + half_w) * outer_r)), int(round(cy + math.sin(angle + half_w) * outer_r)))
        pts = np.array([p_in, p_out1, p_out2], dtype=np.int32)
        cv2.fillConvexPoly(img, pts, color, lineType=cv2.LINE_AA)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_path), img)
    return w, h


def _generate_arrow_png(out_path: Path) -> tuple[int, int]:
    """Generate a crisp 256x256 bold red pointing arrow with white outline on transparent alpha."""
    import cv2
    import numpy as np

    s = 256
    img = np.zeros((s, s, 4), dtype=np.uint8)
    pts = np.array([
        [24, 96], [136, 96], [136, 48], [234, 128], [136, 208], [136, 160], [24, 160],
    ], dtype=np.int32)
    cv2.polylines(img, [pts], True, (255, 255, 255, 255), thickness=16, lineType=cv2.LINE_AA)
    cv2.fillPoly(img, [pts], (68, 56, 245, 255), lineType=cv2.LINE_AA)  # BGRA crisp red
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_path), img)
    return s, s


def _generate_circle_highlight_png(out_path: Path) -> tuple[int, int]:
    """Generate a 256x256 bright red/yellow spotlight ring with transparent center."""
    import cv2
    import numpy as np

    s = 256
    img = np.zeros((s, s, 4), dtype=np.uint8)
    cv2.circle(img, (128, 128), 104, (255, 255, 255, 220), thickness=18, lineType=cv2.LINE_AA)
    cv2.circle(img, (128, 128), 104, (64, 77, 255, 255), thickness=11, lineType=cv2.LINE_AA)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_path), img)
    return s, s


def _generate_mark_png(out_path: Path, symbol: str, bgr: tuple[int, int, int]) -> tuple[int, int]:
    """Generate a 256x256 bold reaction badge ('!' or '?') with transparent background."""
    import cv2
    import numpy as np

    s = 256
    img = np.zeros((s, s, 4), dtype=np.uint8)
    font = cv2.FONT_HERSHEY_DUPLEX
    scale = 6.2
    (tw, th), _ = cv2.getTextSize(symbol, font, scale, 18)
    org = ((s - tw) // 2, (s + th) // 2)
    cv2.putText(img, symbol, org, font, scale, (18, 20, 30, 255), 26, cv2.LINE_AA)
    cv2.putText(img, symbol, org, font, scale, (*bgr, 255), 14, cv2.LINE_AA)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_path), img)
    return s, s


def _generate_cursor_png(out_path: Path) -> tuple[int, int]:
    """Generate a 192x192 crisp pointer cursor with dark outline and white fill."""
    import cv2
    import numpy as np

    s = 192
    img = np.zeros((s, s, 4), dtype=np.uint8)
    pts = np.array([
        [36, 20], [36, 152], [72, 118], [102, 170], [122, 158], [92, 108], [142, 108],
    ], dtype=np.int32)
    cv2.polylines(img, [pts], True, (15, 18, 28, 255), thickness=14, lineType=cv2.LINE_AA)
    cv2.fillPoly(img, [pts], (255, 255, 255, 255), lineType=cv2.LINE_AA)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_path), img)
    return s, s


def _write_stereo_wav(out_path: Path, mono: np.ndarray, sample_rate: int = 48000) -> int:
    import numpy as np

    clipped = np.clip(mono, -0.95, 0.95)
    pcm = (clipped * 32767.0).astype(np.int16)
    stereo = np.column_stack((pcm, pcm)).ravel()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(stereo.tobytes())
    return round(len(pcm) * 1000 / sample_rate)


def _generate_bundled_sfx(sfx_dir: Path) -> dict[str, tuple[Path, int]]:
    """Synthesize original CC0-1.0 comedic/gaming SFX WAVs at 48 kHz stereo using NumPy."""
    import numpy as np

    sr = 48000
    rng = np.random.default_rng(314159)
    results: dict[str, tuple[Path, int]] = {}

    # 1. Comedy impact thud (380 ms)
    t = np.linspace(0, 0.38, int(sr * 0.38), endpoint=False)
    freq = 165.0 * np.exp(-t * 9.5) + 46.0
    phase = 2 * np.pi * np.cumsum(freq) / sr
    env = np.exp(-t * 10.5) * np.minimum(1.0, t / 0.004)
    snap = rng.standard_normal(len(t)) * np.exp(-t * 48.0) * 0.32
    sig = 0.78 * np.sin(phase) * env + snap
    p = sfx_dir / "comedy_impact.wav"
    results["sfx_comedy_impact"] = (p, _write_stereo_wav(p, sig, sr))

    # 2. Whoosh transition sweep (360 ms)
    t = np.linspace(0, 0.36, int(sr * 0.36), endpoint=False)
    noise = rng.standard_normal(len(t))
    # Smooth low-pass moving average for airy whoosh
    kernel = np.ones(18) / 18.0
    filtered = np.convolve(noise, kernel, mode="same")
    env = np.sin(np.pi * t / 0.36) ** 1.6
    tone = 0.25 * np.sin(2 * np.pi * (180 + 520 * (t / 0.36)) * t)
    sig = (filtered * 1.45 + tone) * env * 0.75
    p = sfx_dir / "whoosh_transition.wav"
    results["sfx_whoosh_transition"] = (p, _write_stereo_wav(p, sig, sr))

    # 3. Crisp pop accent (180 ms)
    t = np.linspace(0, 0.18, int(sr * 0.18), endpoint=False)
    freq = 320.0 + 780.0 * (1.0 - np.exp(-t * 26.0))
    phase = 2 * np.pi * np.cumsum(freq) / sr
    env = np.exp(-t * 24.0) * np.minimum(1.0, t / 0.003)
    sig = 0.78 * np.sin(phase) * env
    p = sfx_dir / "pop_accent.wav"
    results["sfx_pop_accent"] = (p, _write_stereo_wav(p, sig, sr))

    # 4. Deep comedic sub-boom (750 ms)
    t = np.linspace(0, 0.75, int(sr * 0.75), endpoint=False)
    freq = 92.0 * np.exp(-t * 3.8) + 38.0
    phase = 2 * np.pi * np.cumsum(freq) / sr
    env = np.exp(-t * 4.2) * np.minimum(1.0, t / 0.006)
    sig = (0.82 * np.sin(phase) + 0.18 * np.sin(2 * phase)) * env
    p = sfx_dir / "dramatic_boom.wav"
    results["sfx_dramatic_boom"] = (p, _write_stereo_wav(p, sig, sr))

    # 5. Surprise alert double-ding (420 ms)
    t = np.linspace(0, 0.42, int(sr * 0.42), endpoint=False)
    e1 = np.exp(-t * 11.0) * np.minimum(1.0, t / 0.003)
    t2 = np.maximum(0.0, t - 0.12)
    e2 = (t >= 0.12) * np.exp(-t2 * 10.0) * np.minimum(1.0, t2 / 0.003)
    sig = 0.48 * np.sin(2 * np.pi * 880 * t) * e1 + 0.52 * np.sin(2 * np.pi * 1318.5 * t) * e2
    p = sfx_dir / "alert_ding.wav"
    results["sfx_alert_ding"] = (p, _write_stereo_wav(p, sig, sr))

    # 6. Comedic fail descending slide (650 ms)
    t = np.linspace(0, 0.65, int(sr * 0.65), endpoint=False)
    freq = 560.0 * np.exp(-t * 2.2) + 120.0
    phase = 2 * np.pi * np.cumsum(freq) / sr
    env = np.exp(-t * 2.8) * np.minimum(1.0, t / 0.01) * np.minimum(1.0, (0.65 - t) / 0.04)
    sig = (0.62 * np.sin(phase) + 0.20 * np.sin(3 * phase)) * env
    p = sfx_dir / "fail_slide.wav"
    results["sfx_fail_slide"] = (p, _write_stereo_wav(p, sig, sr))

    return results


def ensure_bundled_assets(root: Path = BUNDLED_LIBRARY_DIR) -> Path:
    """Create the original procedural bundled asset library & manifest if absent."""
    manifest = root / "manifest.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("version") == 1 and data.get("assets"):
                if all((root / item["rel_path"]).is_file() for item in data["assets"]):
                    return manifest
        except (OSError, ValueError, KeyError):
            pass

    fx_dir = root / "effects"
    sfx_dir = root / "sfx"
    entries: list[dict[str, Any]] = []

    graphics_specs = [
        ("gfx_speed_lines_dark", "Anime Speed Lines (Dark)", "effects/speed_lines_dark.png", "speed_lines",
         ["speed", "action", "anime", "surprise", "rush"], "Radial black anime speed lines with clear center.",
         lambda p: _generate_speed_lines_png(p, dark=True)),
        ("gfx_speed_lines_white", "Anime Speed Lines (White)", "effects/speed_lines_white.png", "speed_lines",
         ["speed", "action", "bright", "impact"], "Radial white speed lines for dark gameplay scenes.",
         lambda p: _generate_speed_lines_png(p, dark=False)),
        ("gfx_arrow_red", "Red Pointer Arrow", "effects/arrow_red.png", "pointers",
         ["arrow", "pointer", "highlight", "mistake"], "Bold red arrow for calling out HUD or gameplay elements.",
         _generate_arrow_png),
        ("gfx_circle_highlight", "Spotlight Ring", "effects/circle_highlight.png", "pointers",
         ["circle", "spotlight", "focus", "target"], "Transparent highlight ring for focal-point emphasis.",
         _generate_circle_highlight_png),
        ("gfx_exclamation", "Exclamation Mark (!)", "effects/exclamation.png", "annotations",
         ["surprise", "alert", "shock", "reaction"], "Bold exclamation annotation for sudden reactions.",
         lambda p: _generate_mark_png(p, "!", (40, 214, 255))),
        ("gfx_question", "Question Mark (?)", "effects/question.png", "annotations",
         ["confused", "what", "question", "reaction"], "Bold question mark annotation for confused moments.",
         lambda p: _generate_mark_png(p, "?", (255, 229, 0))),
        ("gfx_cursor_pointer", "Pointer Cursor", "effects/cursor_pointer.png", "pointers",
         ["cursor", "click", "ui", "pointer"], "Clean cursor pointer graphic for comedic highlights.",
         _generate_cursor_png),
    ]
    for aid, name, rel, cat, tags, desc, fn in graphics_specs:
        target = root / rel
        w, h = fn(target)
        entries.append({
            "id": aid, "kind": "graphic", "name": name, "rel_path": rel,
            "category": cat, "tags": tags, "description": desc,
            "file_format": "png", "size_bytes": target.stat().st_size,
            "width": w, "height": h, "duration_ms": 0,
            "sample_rate": 0, "channels": 0, "has_audio": False,
            "license": "CC0-1.0 (Original AutoClip Studio procedural asset)",
            "attribution": "AutoClip Studio", "origin": "bundled",
            "checksum": _sha256_file(target),
        })

    sfx_meta = {
        "sfx_comedy_impact": ("Comedy Impact", "comedy", ["impact", "hit", "punch", "reaction"], "Punchy low-mid comedic impact thud."),
        "sfx_whoosh_transition": ("Transition Whoosh", "transition", ["whoosh", "swipe", "transition", "fast"], "Airy whoosh sweep for transitions and zooms."),
        "sfx_pop_accent": ("Pop Accent", "comedy", ["pop", "bubble", "overlay", "caption"], "Crisp pop sound for reaction overlays and emphasis."),
        "sfx_dramatic_boom": ("Dramatic Sub Boom", "impact", ["boom", "shock", "vine", "dramatic", "reaction"], "Deep resonant sub-bass comedic impact."),
        "sfx_alert_ding": ("Surprise Alert Ding", "tension", ["alert", "surprise", "ding", "spotted"], "Bright double-harmonic alert chime."),
        "sfx_fail_slide": ("Fail Slide", "failure", ["fail", "mistake", "awkward", "sad"], "Comedic descending pitch slide for gameplay fails."),
    }
    generated_sfx = _generate_bundled_sfx(sfx_dir)
    for aid, (path, dur_ms) in generated_sfx.items():
        name, cat, tags, desc = sfx_meta[aid]
        entries.append({
            "id": aid, "kind": "audio", "name": name, "rel_path": f"sfx/{path.name}",
            "category": cat, "tags": tags, "description": desc,
            "file_format": "wav", "size_bytes": path.stat().st_size,
            "width": 0, "height": 0, "duration_ms": dur_ms,
            "sample_rate": 48000, "channels": 2, "has_audio": True,
            "license": "CC0-1.0 (Original AutoClip Studio synthesized audio)",
            "attribution": "AutoClip Studio", "origin": "bundled",
            "checksum": _sha256_file(path),
        })

    payload = {
        "version": 1,
        "license_notice": "All bundled Manual Clipping Phase 3 assets are original procedural graphics and synthesized audio licensed CC0-1.0.",
        "assets": entries,
    }
    root.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return manifest


# ---------------------------------------------------------------------------
# Local Asset Registry & User Import Manager
# ---------------------------------------------------------------------------

class AssetLibrary:
    """Manages bundled original assets and user-imported local media assets safely."""

    def __init__(
        self,
        *,
        bundled_dir: Path = BUNDLED_LIBRARY_DIR,
        user_manifest: Path = USER_MANIFEST_PATH,
        thumb_dir: Path = ASSET_THUMB_CACHE_DIR,
    ) -> None:
        self.bundled_dir = bundled_dir
        self.user_manifest = user_manifest
        self.thumb_dir = thumb_dir
        self._assets: dict[str, AssetRecord] = {}
        self.reload()

    def reload(self) -> None:
        self._assets.clear()
        manifest_path = ensure_bundled_assets(self.bundled_dir)
        self._load_bundled(manifest_path)
        self._load_user()

    def _load_bundled(self, manifest_path: Path) -> None:
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        root = self.bundled_dir.resolve()
        for row in data.get("assets", ()):
            aid = str(row.get("id") or "")
            rel = str(row.get("rel_path") or "")
            if not _SAFE_ASSET_ID_RE.match(aid) or not rel or ".." in Path(rel).parts:
                continue
            resolved = (root / rel).resolve()
            if not resolved.is_relative_to(root):
                continue
            self._assets[aid] = AssetRecord(
                id=aid,
                kind=str(row.get("kind") or "graphic"),
                name=str(row.get("name") or aid),
                path=resolved,
                category=str(row.get("category") or "custom"),
                tags=tuple(str(t) for t in (row.get("tags") or ())),
                description=str(row.get("description") or ""),
                file_format=str(row.get("file_format") or resolved.suffix.lstrip(".")),
                size_bytes=int(row.get("size_bytes", 0)),
                width=int(row.get("width", 0)),
                height=int(row.get("height", 0)),
                duration_ms=int(row.get("duration_ms", 0)),
                sample_rate=int(row.get("sample_rate", 0)),
                channels=int(row.get("channels", 0)),
                has_audio=bool(row.get("has_audio", False)),
                license=str(row.get("license") or ""),
                attribution=str(row.get("attribution") or ""),
                origin="bundled",
                checksum=str(row.get("checksum") or ""),
            )

    def _load_user(self) -> None:
        if not self.user_manifest.is_file():
            return
        try:
            data = json.loads(self.user_manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for row in data.get("assets", ()):
            aid = str(row.get("id") or "")
            raw_path = str(row.get("path") or "")
            if not _SAFE_ASSET_ID_RE.match(aid) or not raw_path or "\x00" in raw_path:
                continue
            self._assets[aid] = AssetRecord(
                id=aid,
                kind=str(row.get("kind") or "image"),
                name=str(row.get("name") or aid),
                path=Path(raw_path),
                category=str(row.get("category") or "custom"),
                tags=tuple(str(t) for t in (row.get("tags") or ())),
                description=str(row.get("description") or ""),
                file_format=str(row.get("file_format") or ""),
                size_bytes=int(row.get("size_bytes", 0)),
                width=int(row.get("width", 0)),
                height=int(row.get("height", 0)),
                duration_ms=int(row.get("duration_ms", 0)),
                sample_rate=int(row.get("sample_rate", 0)),
                channels=int(row.get("channels", 0)),
                has_audio=bool(row.get("has_audio", False)),
                license=str(row.get("license") or "User-imported local asset"),
                attribution=str(row.get("attribution") or ""),
                origin="user",
                checksum=str(row.get("checksum") or ""),
            )

    def _save_user_manifest(self) -> None:
        self.user_manifest.parent.mkdir(parents=True, exist_ok=True)
        user_rows = [
            {
                "id": a.id, "kind": a.kind, "name": a.name, "path": str(a.path),
                "category": a.category, "tags": list(a.tags), "description": a.description,
                "file_format": a.file_format, "size_bytes": a.size_bytes,
                "width": a.width, "height": a.height, "duration_ms": a.duration_ms,
                "sample_rate": a.sample_rate, "channels": a.channels, "has_audio": a.has_audio,
                "license": a.license, "attribution": a.attribution, "checksum": a.checksum,
            }
            for a in self._assets.values() if a.origin == "user"
        ]
        stream = NamedTemporaryFile("w", encoding="utf-8", dir=self.user_manifest.parent, delete=False, suffix=".tmp")
        tmp = Path(stream.name)
        try:
            with stream:
                json.dump({"version": 1, "assets": user_rows}, stream, indent=2, ensure_ascii=False)
            tmp.replace(self.user_manifest)
        finally:
            tmp.unlink(missing_ok=True)

    def get(self, asset_id: str) -> AssetRecord | None:
        if not isinstance(asset_id, str) or not _SAFE_ASSET_ID_RE.match(asset_id):
            return None
        return self._assets.get(asset_id)

    def resolve_path(self, asset_id: str) -> Path:
        asset = self.get(asset_id)
        if asset is None:
            raise ValueError(f"Asset '{asset_id}' is not registered in the local asset library.")
        if not asset.available:
            raise FileNotFoundError(f"Asset file for '{asset.name}' ({asset.id}) is missing: {asset.path}")
        return asset.path

    def list_assets(
        self,
        *,
        kind: str | None = None,
        category: str | None = None,
        query: str = "",
        available_only: bool = False,
    ) -> tuple[AssetRecord, ...]:
        q = query.strip().casefold()
        out = []
        for asset in self._assets.values():
            if available_only and not asset.available:
                continue
            if kind and asset.kind != kind:
                continue
            if category and asset.category != category:
                continue
            if q:
                hay = f"{asset.name} {asset.category} {' '.join(asset.tags)} {asset.description}".casefold()
                if q not in hay:
                    continue
            out.append(asset)
        out.sort(key=lambda a: (0 if a.origin == "bundled" else 1, a.kind, a.name.casefold()))
        return tuple(out)

    def _inspect_file(self, path: Path, manager: ProcessManager) -> dict[str, Any]:
        if ".." in path.parts:
            raise ValueError("Unsafe asset path traversal rejected.")
        resolved = path.expanduser().resolve(strict=True)
        if not resolved.is_file():
            raise ValueError("Selected asset path is not a regular file.")
        ext = resolved.suffix.lower()
        if ext in FORBIDDEN_EXTENSIONS:
            raise ValueError(f"Executable or archive files ('{ext}') cannot be imported as media assets.")
        size = resolved.stat().st_size
        if size <= 0:
            raise ValueError("Asset file is empty.")

        if ext in IMAGE_EXTENSIONS:
            if size > MAX_IMAGE_BYTES:
                raise ValueError("Image asset exceeds the 25 MiB limit.")
            # Verify real decoded image content (never trust extension alone!)
            import cv2
            import numpy as np

            buf = np.fromfile(str(resolved), dtype=np.uint8)
            img = cv2.imdecode(buf, cv2.IMREAD_UNCHANGED)
            if img is None or img.size == 0:
                raise ValueError(f"'{resolved.name}' could not be decoded as a valid image.")
            h, w = img.shape[:2]
            return {
                "kind": "image", "path": resolved, "file_format": ext.lstrip("."),
                "size_bytes": size, "width": int(w), "height": int(h),
                "duration_ms": 0, "sample_rate": 0, "channels": 0, "has_audio": False,
            }

        if ext in VIDEO_EXTENSIONS or ext in AUDIO_EXTENSIONS:
            limit = MAX_VIDEO_BYTES if ext in VIDEO_EXTENSIONS else MAX_AUDIO_BYTES
            if size > limit:
                raise ValueError(f"Asset exceeds the {limit // (1024 * 1024)} MiB size limit.")
            try:
                info = probe(resolved, manager, detailed=True)
            except Exception as err:
                raise ValueError(f"FFprobe could not inspect '{resolved.name}': {err}") from err
            streams = info.get("streams", [])
            vid = next((s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), None)
            aud = next((s for s in streams if s.get("codec_type") == "audio"), None)
            dur_s = float(info.get("format", {}).get("duration") or (vid or aud or {}).get("duration") or 0)
            dur_ms = max(0, round(dur_s * 1000))
            if ext in VIDEO_EXTENSIONS:
                if vid is None or dur_ms <= 0:
                    raise ValueError(f"'{resolved.name}' has no valid video stream.")
                if dur_ms > 60_000:
                    raise ValueError("Overlay video assets must be 60 seconds or shorter.")
                return {
                    "kind": "video", "path": resolved, "file_format": ext.lstrip("."),
                    "size_bytes": size, "width": int(vid.get("width") or 0), "height": int(vid.get("height") or 0),
                    "duration_ms": dur_ms,
                    "sample_rate": int(aud.get("sample_rate") or 0) if aud else 0,
                    "channels": int(aud.get("channels") or 0) if aud else 0,
                    "has_audio": aud is not None,
                }
            if aud is None or dur_ms <= 0:
                raise ValueError(f"'{resolved.name}' has no valid audio stream.")
            if dur_ms > 30_000:
                raise ValueError("Sound effect audio assets must be 30 seconds or shorter.")
            return {
                "kind": "audio", "path": resolved, "file_format": ext.lstrip("."),
                "size_bytes": size, "width": 0, "height": 0, "duration_ms": dur_ms,
                "sample_rate": int(aud.get("sample_rate") or 0),
                "channels": int(aud.get("channels") or 0),
                "has_audio": True,
            }

        raise ValueError(f"Unsupported asset format '{ext}'. Supported: PNG, JPG, WebP, MP4, MOV, MKV, WAV, MP3, OGG, M4A.")

    def import_asset(
        self,
        path: Path,
        *,
        name: str = "",
        category: str = "custom",
        tags: Sequence[str] = (),
        description: str = "",
        manager: ProcessManager | None = None,
    ) -> AssetRecord:
        """Validate and register a local user asset by reference (never copies large media or executes files)."""
        mgr = manager or ProcessManager()
        meta = self._inspect_file(path, mgr)
        checksum = _sha256_file(meta["path"])
        # Deduplicate identical user file if already imported
        for existing in self._assets.values():
            if existing.origin == "user" and existing.path == meta["path"]:
                return existing
        prefix = {"image": "img", "video": "vid", "audio": "sfx"}.get(meta["kind"], "usr")
        aid = f"usr_{prefix}_{uuid4().hex[:10]}"
        clean_cat = category if category in ASSET_CATEGORIES else "custom"
        clean_tags = tuple(dict.fromkeys(t.strip().lower() for t in tags if t.strip()))
        record = AssetRecord(
            id=aid,
            kind=meta["kind"],
            name=name.strip() or meta["path"].stem,
            path=meta["path"],
            category=clean_cat,
            tags=clean_tags,
            description=description.strip(),
            file_format=meta["file_format"],
            size_bytes=meta["size_bytes"],
            width=meta["width"],
            height=meta["height"],
            duration_ms=meta["duration_ms"],
            sample_rate=meta["sample_rate"],
            channels=meta["channels"],
            has_audio=meta["has_audio"],
            license="User-imported local asset",
            origin="user",
            checksum=checksum,
        )
        self._assets[aid] = record
        self._save_user_manifest()
        return record

    def update_metadata(
        self,
        asset_id: str,
        *,
        name: str | None = None,
        category: str | None = None,
        tags: Sequence[str] | None = None,
    ) -> AssetRecord | None:
        asset = self.get(asset_id)
        if asset is None or asset.origin != "user":
            return None
        updated = replace(
            asset,
            name=name.strip() if (name and name.strip()) else asset.name,
            category=category if (category and category in ASSET_CATEGORIES) else asset.category,
            tags=tuple(dict.fromkeys(t.strip().lower() for t in tags if t.strip())) if tags is not None else asset.tags,
        )
        self._assets[asset_id] = updated
        self._save_user_manifest()
        return updated

    def relink_asset(self, asset_id: str, new_path: Path, *, manager: ProcessManager | None = None) -> AssetRecord:
        asset = self.get(asset_id)
        if asset is None or asset.origin != "user":
            raise ValueError("Only user-imported assets can be relinked.")
        meta = self._inspect_file(new_path, manager or ProcessManager())
        if meta["kind"] != asset.kind:
            raise ValueError(f"Replacement file is '{meta['kind']}', expected '{asset.kind}'.")
        updated = replace(
            asset,
            path=meta["path"],
            file_format=meta["file_format"],
            size_bytes=meta["size_bytes"],
            width=meta["width"],
            height=meta["height"],
            duration_ms=meta["duration_ms"],
            sample_rate=meta["sample_rate"],
            channels=meta["channels"],
            has_audio=meta["has_audio"],
            checksum=_sha256_file(meta["path"]),
        )
        self._assets[asset_id] = updated
        self._save_user_manifest()
        return updated

    def remove_asset(self, asset_id: str) -> bool:
        """Remove a user asset from the library manifest without deleting the user's file on disk."""
        asset = self.get(asset_id)
        if asset is None or asset.origin != "user":
            return False
        del self._assets[asset_id]
        self._save_user_manifest()
        return True

    def thumbnail_path(self, asset_id: str, *, max_side: int = 128) -> Path | None:
        """Lazily generate and cache a bounded PNG thumbnail for image/graphic/video assets."""
        asset = self.get(asset_id)
        if asset is None or not asset.available or asset.kind == "audio":
            return None
        self.thumb_dir.mkdir(parents=True, exist_ok=True)
        out = self.thumb_dir / f"{asset.id}-{asset.checksum[:12] or 'thumb'}.png"
        if out.is_file() and out.stat().st_size > 0:
            return out
        try:
            import cv2
            import numpy as np

            if asset.kind in {"image", "graphic"}:
                buf = np.fromfile(str(asset.path), dtype=np.uint8)
                img = cv2.imdecode(buf, cv2.IMREAD_UNCHANGED)
                if img is None:
                    return None
                h, w = img.shape[:2]
                scale = min(1.0, max_side / max(1, max(w, h)))
                resized = cv2.resize(img, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
                cv2.imwrite(str(out), resized)
            elif asset.kind == "video":
                import av

                with av.open(str(asset.path)) as container:
                    frame = next(container.decode(video=0), None)
                    if frame is None:
                        return None
                    rgb = frame.to_ndarray(format="rgb24")
                h, w = rgb.shape[:2]
                scale = min(1.0, max_side / max(1, max(w, h)))
                resized = cv2.resize(rgb, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
                cv2.imwrite(str(out), cv2.cvtColor(resized, cv2.COLOR_RGB2BGR))
            self._prune_thumbs()
            return out if out.is_file() else None
        except Exception:
            return None

    def _prune_thumbs(self) -> None:
        if not self.thumb_dir.is_dir():
            return
        files = sorted(self.thumb_dir.glob("*.png"), key=lambda p: p.stat().st_mtime)
        while len(files) > MAX_THUMB_FILES:
            files.pop(0).unlink(missing_ok=True)
