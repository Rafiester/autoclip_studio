"""Cross-platform safe clip actions, Recycle Bin / Trash removal, and shared asset protection."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QFile, QUrl
from PySide6.QtGui import QDesktopServices

from .database import Database
from .diagnostics import LOG
from .paths import APP_ROOT, CACHE_DIR, DATA_ROOT, LOG_DIR, OUTPUT_DIR

_DEFAULT_PROTECTED_ROOTS: tuple[Path, ...] = (CACHE_DIR, DATA_ROOT / "jobs", LOG_DIR)


@dataclass(slots=True)
class ClipDeletionReport:
    requested_count: int
    deleted_ids: list[str] = field(default_factory=list)
    deleted_file_count: int = 0
    cleaned_missing_count: int = 0
    failed_items: list[tuple[str, str]] = field(default_factory=list)  # (title, error_message)
    skipped_shared_assets: int = 0
    failed_assets: int = 0


def resolve_clip_path(
    clip_or_path: dict[str, Any] | Path | str | None,
    *,
    database: Database | None = None,
    output_roots: tuple[Path, ...] = (),
) -> Path | None:
    """Resolve the canonical absolute filesystem path for a generated clip without guessing from titles."""
    if clip_or_path is None:
        return None

    if isinstance(clip_or_path, dict):
        raw_path = str(clip_or_path.get("path") or "").strip()
        clip_id = str(clip_or_path.get("id") or "").strip()
        if not raw_path and database is not None and clip_id:
            fresh = database.get_clip(clip_id)
            if fresh:
                raw_path = str(fresh.get("path") or "").strip()
        if not raw_path or raw_path == ".":
            return None
        candidate = _resolve_candidate_path(raw_path, output_roots=output_roots)
        if not candidate.is_file() and database is not None and clip_id:
            fresh = database.get_clip(clip_id)
            fresh_raw = str(fresh.get("path") or "").strip() if fresh else ""
            if fresh_raw and fresh_raw != raw_path:
                fresh_candidate = _resolve_candidate_path(fresh_raw, output_roots=output_roots)
                if fresh_candidate.is_file() or fresh_candidate.parent.is_dir():
                    candidate = fresh_candidate
        return _normalize_path(candidate)

    raw_str = str(clip_or_path).strip()
    if not raw_str or raw_str == ".":
        return None
    return _normalize_path(_resolve_candidate_path(raw_str, output_roots=output_roots))


def _resolve_candidate_path(raw_path: str, *, output_roots: tuple[Path, ...] = ()) -> Path:
    candidate = Path(raw_path).expanduser()
    if candidate.is_absolute():
        return candidate
    search_bases = tuple(dict.fromkeys((*output_roots, OUTPUT_DIR, DATA_ROOT / "output", DATA_ROOT, APP_ROOT)))
    for base in search_bases:
        joined = base / candidate
        if joined.is_file():
            return joined
    for base in search_bases:
        joined = base / candidate
        if joined.parent.is_dir():
            return joined
    return DATA_ROOT / candidate


def _normalize_path(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return path.absolute()


def _win32_shell_select_item(resolved: Path) -> bool:
    """Highlight an item in Windows Explorer via SHOpenFolderAndSelectItems (handles spaces, commas, Unicode)."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        ole32 = ctypes.windll.ole32
        shell32 = ctypes.windll.shell32

        ole32.CoInitializeEx.argtypes = [wintypes.LPVOID, wintypes.DWORD]
        ole32.CoInitializeEx.restype = ctypes.c_long
        ole32.CoUninitialize.argtypes = []
        ole32.CoUninitialize.restype = None

        shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
        shell32.ILCreateFromPathW.restype = ctypes.c_void_p
        shell32.SHOpenFolderAndSelectItems.argtypes = [
            ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, wintypes.DWORD,
        ]
        shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
        shell32.ILFree.argtypes = [ctypes.c_void_p]
        shell32.ILFree.restype = None

        hr_init = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
        pidl = shell32.ILCreateFromPathW(str(resolved))
        try:
            if not pidl:
                return False
            hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
            return hr == 0
        finally:
            if pidl:
                shell32.ILFree(pidl)
            if hr_init in (0, 1):
                ole32.CoUninitialize()
    except Exception:
        return False


def open_clip_file_checked(path: Path | str | None) -> tuple[bool, str]:
    """Open an existing generated clip with the OS default media player, returning (ok, error_message)."""
    resolved = resolve_clip_path(path)
    if resolved is None:
        return False, "No generated video file path is associated with this clip."
    if resolved.is_dir():
        return False, f"Expected a video file, but the recorded path points to a folder:\n{resolved}"
    if not resolved.is_file():
        return False, f"Could not open '{resolved.name}' because the file no longer exists on disk:\n{resolved}"
    if hasattr(os, "R_OK") and not os.access(resolved, os.R_OK):
        return False, f"Permission denied when attempting to read '{resolved.name}':\n{resolved}"

    try:
        if QDesktopServices.openUrl(QUrl.fromLocalFile(str(resolved))):
            return True, ""
    except Exception as exc:
        LOG.warning("QDesktopServices.openUrl failed for %s: %s", resolved, exc)

    if sys.platform == "win32":
        try:
            os.startfile(str(resolved))  # type: ignore[attr-defined]
            return True, ""
        except OSError as exc:
            return False, f"Could not open '{resolved.name}' with your default media player:\n{exc}"

    return False, f"Could not launch the system media player for '{resolved.name}'."


def open_clip_file(path: Path) -> bool:
    """Open an existing generated clip with the OS default media player."""
    ok, _ = open_clip_file_checked(path)
    return ok


def reveal_in_file_manager_checked(path: Path | str | None) -> tuple[bool, str]:
    """Reveal a clip in Windows File Explorer, macOS Finder, or Linux file manager."""
    resolved = resolve_clip_path(path)
    if resolved is None:
        return False, "No output file path is associated with this clip."

    if resolved.is_file():
        if sys.platform == "win32":
            target_str = str(resolved)
            # Explorer's `/select,` treats commas as multi-target separators and breaks if quoted around `/select,`.
            if "," not in target_str and '"' not in target_str:
                try:
                    subprocess.Popen(f'explorer.exe /select,"{target_str}"')
                    return True, ""
                except OSError:
                    pass
            if _win32_shell_select_item(resolved):
                return True, ""
            try:
                os.startfile(str(resolved.parent))  # type: ignore[attr-defined]
                return True, ""
            except OSError:
                pass
        elif sys.platform == "darwin":
            try:
                subprocess.Popen(["open", "-R", str(resolved)])
                return True, ""
            except OSError:
                pass
        if QDesktopServices.openUrl(QUrl.fromLocalFile(str(resolved.parent))):
            return True, ""
        if sys.platform.startswith("linux") and shutil.which("xdg-open"):
            try:
                subprocess.Popen(["xdg-open", str(resolved.parent)])
                return True, ""
            except OSError:
                pass
        return False, f"Could not open the folder containing '{resolved.name}'."

    parent = resolved.parent
    if parent.is_dir():
        if sys.platform == "win32":
            try:
                subprocess.Popen(["explorer.exe", str(parent)])
                return True, ""
            except OSError:
                pass
        elif sys.platform == "darwin":
            try:
                subprocess.Popen(["open", str(parent)])
                return True, ""
            except OSError:
                pass
        if QDesktopServices.openUrl(QUrl.fromLocalFile(str(parent))):
            return True, ""
        if sys.platform.startswith("linux") and shutil.which("xdg-open"):
            try:
                subprocess.Popen(["xdg-open", str(parent)])
                return True, ""
            except OSError:
                pass
        return False, f"Could not open folder:\n{parent}"

    return False, f"The clip folder no longer exists on disk:\n{parent}"


def reveal_in_file_manager(path: Path) -> bool:
    """Reveal a clip in Windows File Explorer or macOS Finder, falling back to its folder if missing."""
    ok, _ = reveal_in_file_manager_checked(path)
    return ok


def move_path_to_trash(path: Path) -> tuple[bool, str]:
    """Move a file to OS Recycle Bin / Trash cleanly, confirming removal before reporting success."""
    if not path.exists():
        return True, ""
    if path.is_dir():
        return False, f"Refusing to delete directory '{path.name}'."
    try:
        ok = bool(QFile.moveToTrash(str(path)))
    except Exception as exc:
        return False, str(exc)
    if ok and not path.exists():
        return True, ""

    if sys.platform.startswith("linux") and shutil.which("gio"):
        try:
            proc = subprocess.run(["gio", "trash", str(path)], capture_output=True, text=True, check=False)
            if proc.returncode == 0 and not path.exists():
                return True, ""
            if proc.stderr:
                return False, proc.stderr.strip()
        except OSError as exc:
            return False, str(exc)

    return False, f"Could not move '{path.name}' to Trash / Recycle Bin (it may be open in another app)."


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def is_protected_asset(
    candidate: Path,
    *,
    protected_refs: set[Path],
    protected_roots: tuple[Path, ...] = _DEFAULT_PROTECTED_ROOTS,
) -> bool:
    """Return True if candidate is a directory, shared cache/source, manifest, or referenced by another clip."""
    if not candidate or candidate.is_dir():
        return True
    if candidate.name.lower() == "project.json":
        return True
    try:
        resolved = candidate.resolve()
    except OSError:
        resolved = candidate
    if resolved in protected_refs:
        return True
    return any(_is_under(resolved, root) for root in protected_roots)


def _prune_manifest_clips(project_dir: Path, removed_clip_paths: set[Path]) -> None:
    """Remove deleted clip entries from project.json manifest without disturbing project metadata."""
    manifest_path = project_dir / "project.json"
    if not manifest_path.is_file():
        return
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    clips = data.get("clips") if isinstance(data, dict) else None
    if not isinstance(clips, list):
        return
    filtered = []
    changed = False
    for entry in clips:
        raw_path = str(entry.get("path") or "") if isinstance(entry, dict) else ""
        if raw_path:
            try:
                if Path(raw_path).resolve() in removed_clip_paths:
                    changed = True
                    continue
            except OSError:
                pass
        filtered.append(entry)
    if not changed:
        return
    data["clips"] = filtered
    tmp_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=project_dir, prefix=".project-",
                                suffix=".tmp", delete=False) as stream:
            tmp_path = Path(stream.name)
            json.dump(data, stream, indent=2, ensure_ascii=False)
        tmp_path.replace(manifest_path)
    except OSError as exc:
        LOG.warning("Failed to update a project manifest after clip removal (%s).", type(exc).__name__)
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def delete_clips_transaction(
    clips: list[dict],
    database: Database,
    *,
    delete_files: bool = False,
    trash_fn: Callable[[Path], tuple[bool, str]] | None = None,
    release_handles: Callable[[set[Path]], None] | None = None,
    protected_roots: tuple[Path, ...] = _DEFAULT_PROTECTED_ROOTS,
    eligible: Callable[[Path], bool] | None = None,
    can_update_manifest: Callable[[Path], bool] | None = None,
) -> ClipDeletionReport:
    """Safely remove clips from library and optionally move clip-specific files to Trash."""
    report = ClipDeletionReport(requested_count=len(clips))
    if not clips:
        return report

    trash = trash_fn or move_path_to_trash
    target_ids = {str(c["id"]) for c in clips if c.get("id")}

    if not delete_files:
        removed = database.delete_clips(list(target_ids))
        report.deleted_ids = [str(r["id"]) for r in removed]
        report.cleaned_missing_count = sum(1 for r in removed if not Path(str(r.get("path") or "")).is_file())
        return report

    # Release open player handles on Windows/macOS before touching files.
    if release_handles is not None:
        release_paths: set[Path] = set()
        for c in clips:
            raw = str(c.get("path") or "").strip()
            if raw:
                try:
                    release_paths.add(Path(raw).resolve())
                except OSError:
                    pass
        if release_paths:
            release_handles(release_paths)

    protected_refs = database.other_clips_asset_refs(target_ids)
    # Also protect thumbnails/files belonging to any clip whose media deletion later fails.
    staged_success: list[dict] = []
    manifest_updates: dict[Path, set[Path]] = {}

    for clip in clips:
        cid = str(clip.get("id") or "")
        title = str(clip.get("title") or cid or "Clip")
        clip_path = Path(str(clip.get("path") or ""))
        if eligible is not None and not eligible(clip_path):
            report.failed_items.append((title, "The file changed or is protected."))
            continue
        had_file = clip_path.is_file()

        if had_file:
            if is_protected_asset(clip_path, protected_refs=protected_refs, protected_roots=protected_roots):
                report.failed_items.append((title, f"'{clip_path.name}' is protected (source or shared reference) and cannot be deleted."))
                continue
            ok, err = trash(clip_path)
            if not ok or clip_path.exists():
                report.failed_items.append((title, err or f"Could not remove '{clip_path.name}'."))
                continue
            report.deleted_file_count += 1
        else:
            report.cleaned_missing_count += 1

        staged_success.append(clip)
        if clip_path.parent.is_dir():
            try:
                manifest_updates.setdefault(clip_path.parent, set()).add(clip_path.resolve())
            except OSError:
                pass

    # Recompute protected refs excluding ONLY the clips whose primary deletion actually succeeded.
    succeeded_ids = [str(c["id"]) for c in staged_success]
    remaining_refs = database.other_clips_asset_refs(set(succeeded_ids))
    for clip in staged_success:
        for thumb_col in ("thumbnail_path", "thumbnail_raw_path"):
            raw_t = str(clip.get(thumb_col) or "").strip()
            if not raw_t:
                continue
            t_path = Path(raw_t)
            if not t_path.is_file():
                continue
            if eligible is not None and not eligible(t_path):
                report.skipped_shared_assets += 1
                continue
            if is_protected_asset(t_path, protected_refs=remaining_refs, protected_roots=protected_roots):
                report.skipped_shared_assets += 1
                continue
            ok, _ = trash(t_path)
            if not ok or t_path.exists():
                report.failed_assets += 1

    if succeeded_ids:
        database.delete_clips(succeeded_ids)
        report.deleted_ids = succeeded_ids
        for proj_dir, paths_set in manifest_updates.items():
            if can_update_manifest is None or can_update_manifest(proj_dir / "project.json"):
                _prune_manifest_clips(proj_dir, paths_set)

    return report
