"""Adaptive performance profiles, lifecycle-aware hardware monitoring, and automatic thermal safeguards."""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Iterator

from .platform_utils import detect_platform

try:
    import psutil
except ImportError:  # pragma: no cover - optional fallback
    psutil = None  # type: ignore[assignment]

try:
    import pynvml
except ImportError:  # pragma: no cover - optional fallback
    pynvml = None  # type: ignore[assignment]


PROFILES: dict[str, str] = {
    "eco": "Eco — Lower CPU threads, below-normal background priority, conservative memory & tracking.",
    "balanced": "Balanced — Adaptive CPU/VRAM allocation with normal priority (Recommended).",
    "turbo": "Turbo — Maximum validated threads, batch sizes, and faster NVENC preset within hardware limits.",
}

_BELOW_NORMAL_PRIORITY_CLASS = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000)
_NORMAL_PRIORITY_CLASS = getattr(subprocess, "NORMAL_PRIORITY_CLASS", 0x00000020)


DEFAULT_GPU_TEMP_LIMIT_C = 83
DEFAULT_GPU_TEMP_RESUME_C = 75


@dataclass(frozen=True, slots=True)
class PerformanceSettings:
    profile: str = "balanced"
    thermal_protection: bool = True
    gpu_temp_limit_c: int = DEFAULT_GPU_TEMP_LIMIT_C
    gpu_temp_resume_c: int = DEFAULT_GPU_TEMP_RESUME_C


@dataclass(frozen=True, slots=True)
class HardwareCapabilities:
    """Static, cached summary of detected hardware and verified acceleration backends."""
    platform: str
    device_name: str
    specs_summary: str
    transcription_accel: str
    video_encoding_accel: str
    has_hardware_accel: bool
    is_apple_silicon: bool
    cpu_physical: int
    cpu_logical: int
    ram_total_mib: int | None
    vram_total_mib: int | None
    cpu_perf_cores: int | None = None
    cpu_eff_cores: int | None = None
    gpu_cores: int | None = None
    accel_backends: tuple[str, ...] = ()
    encoding_preference: str = "H.264"


@dataclass(frozen=True, slots=True)
class HardwareSnapshot:
    cpu_percent: float | None = None
    cpu_physical: int = 1
    cpu_logical: int = 1
    ram_total_mib: int | None = None
    ram_used_mib: int | None = None
    ram_available_mib: int | None = None
    gpu_name: str | None = None
    gpu_util_percent: int | None = None
    vram_total_mib: int | None = None
    vram_used_mib: int | None = None
    vram_free_mib: int | None = None
    vram_app_mib: int | None = None
    vram_app_active: bool = False
    gpu_temp_c: int | None = None
    gpu_power_w: float | None = None
    cpu_temp_c: float | None = None
    unified_memory: bool = False
    gpu_backend: str = "none"
    cpu_perf_cores: int | None = None
    cpu_eff_cores: int | None = None
    gpu_cores: int | None = None
    swap_total_mib: int | None = None
    swap_used_mib: int | None = None
    memory_pressure: str | None = None
    memory_pressure_level: str = "normal"   # normal | warning | critical
    thermal_pressure: str | None = None     # Nominal | Fair | Serious | Critical
    battery_percent: int | None = None
    battery_charging: bool | None = None
    power_source: str | None = None         # AC Power | Battery Power
    rosetta_active: bool = False
    accel_backends: tuple[str, ...] = ()


def _sysctl_int(name: str) -> int | None:
    if sys.platform != "darwin":
        return None
    try:
        out = subprocess.run(["sysctl", "-n", name], capture_output=True, text=True, timeout=2).stdout.strip()
        return int(out) if out.isdigit() else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


@lru_cache(maxsize=1)
def _apple_static_hardware() -> tuple[int | None, int | None, int | None]:
    """Read static Apple Silicon P-core, E-core, and GPU core counts once (zero sudo)."""
    if sys.platform != "darwin":
        return None, None, None
    p_cores = _sysctl_int("hw.perflevel0.physicalcpu")
    e_cores = _sysctl_int("hw.perflevel1.physicalcpu")
    gpu_cores = None
    try:
        out = subprocess.run(
            ["ioreg", "-rc", "AGXAccelerator"],
            capture_output=True, text=True, timeout=2,
        ).stdout
        match = re.search(r'"gpu-core-count"\s*=\s*(\d+)', out)
        if match:
            gpu_cores = int(match.group(1))
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return p_cores, e_cores, gpu_cores


def parse_memory_pressure_output(output: str) -> tuple[str | None, str]:
    """Parse `memory_pressure -Q` output into (display_label, severity_level)."""
    match = re.search(r"memory free percentage:\s*(\d+)%", output, re.IGNORECASE)
    if not match:
        return None, "normal"
    free_pct = int(match.group(1))
    if free_pct <= 12:
        return f"Critical ({free_pct}% free)", "critical"
    if free_pct <= 25:
        return f"Warning ({free_pct}% free)", "warning"
    return f"Nominal ({free_pct}% free)", "normal"


def parse_pmset_battery_output(output: str) -> tuple[str | None, int | None, bool | None]:
    """Parse `pmset -g batt` output into (power_source, battery_percent, is_charging)."""
    power_source = None
    if "AC Power" in output:
        power_source = "AC Power"
    elif "Battery Power" in output:
        power_source = "Battery Power"
    pct_match = re.search(r"(\d{1,3})%", output)
    pct = int(pct_match.group(1)) if pct_match else None
    charging = None
    lowered = output.lower()
    if "discharging" in lowered:
        charging = False
    elif "charging" in lowered or "charged" in lowered or "finishing charge" in lowered:
        charging = True
    return power_source, pct, charging


def _read_macos_thermal_state() -> str | None:
    """Read NSProcessInfo.processInfo.thermalState via Objective-C runtime (zero subprocess, zero sudo)."""
    if sys.platform != "darwin":
        return None
    try:
        objc = ctypes.cdll.LoadLibrary("/usr/lib/libobjc.A.dylib")
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Foundation.framework/Foundation")
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        msg_ptr = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        msg_int = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        cls = objc.objc_getClass(b"NSProcessInfo")
        if not cls:
            return None
        info = msg_ptr(cls, objc.sel_registerName(b"processInfo"))
        if not info:
            return None
        state = int(msg_int(info, objc.sel_registerName(b"thermalState")))
        return {0: "Nominal", 1: "Fair", 2: "Serious", 3: "Critical"}.get(state)
    except Exception:
        return None


@lru_cache(maxsize=1)
def detect_acceleration_backends() -> tuple[str, ...]:
    """Detect available hardware acceleration backends once without fabricating support."""
    pinfo = detect_platform()
    backends: list[str] = []
    if pinfo.is_macos:
        try:
            from .speech_engine import mlx_whisper_available
            if mlx_whisper_available():
                backends.append("MLX Metal")
        except Exception:
            pass
        try:
            from .process import ProcessManager
            from .rendering import hevc_videotoolbox_available, videotoolbox_available
            mgr = ProcessManager()
            if videotoolbox_available(mgr):
                backends.append("VideoToolbox H.264")
            if hevc_videotoolbox_available(mgr):
                backends.append("VideoToolbox HEVC")
        except Exception:
            pass
    else:
        cuda_added = False
        try:
            from .speech_engine import find_executable, inspect_purfview, python_cuda
            if exe := find_executable():
                try:
                    if inspect_purfview(exe).cuda:
                        backends.append("CUDA (Purfview XXL)")
                        cuda_added = True
                except Exception:
                    pass
            if python_cuda():
                backends.append("CUDA (Python)" if cuda_added else "CUDA")
        except Exception:
            pass
        try:
            from .process import ProcessManager
            from .rendering import nvenc_available
            if nvenc_available(ProcessManager()):
                backends.append("NVENC H.264")
        except Exception:
            pass
    return tuple(backends)


def _format_memory_gb(mib: int | None) -> str:
    if not mib or mib <= 0:
        return ""
    gb = mib / 1024.0
    if abs(gb - round(gb)) < 0.15:
        return f"{int(round(gb))} GB"
    return f"{gb:.1f} GB"


@lru_cache(maxsize=1)
def _detect_static_hardware_capabilities() -> HardwareCapabilities:
    """Detect static hardware identity and verified acceleration capabilities once."""
    pinfo = detect_platform()
    cpu_physical = os.cpu_count() or 1
    cpu_logical = os.cpu_count() or 1
    ram_total_mib: int | None = None
    if psutil is not None:
        try:
            cpu_physical = psutil.cpu_count(logical=False) or cpu_logical
            cpu_logical = psutil.cpu_count(logical=True) or cpu_physical
            ram_total_mib = int(psutil.virtual_memory().total // (1024 * 1024))
        except Exception:
            pass

    accel = detect_acceleration_backends()
    accel_lower = [b.lower() for b in accel]

    if pinfo.is_macos:
        p_cores, e_cores, gpu_cores = _apple_static_hardware()
        total_cpu_cores = (p_cores + e_cores) if (p_cores and e_cores) else cpu_physical
        device_name = pinfo.cpu_brand or ("Apple Silicon" if pinfo.is_apple_silicon else "Mac")
        parts: list[str] = []
        if total_cpu_cores:
            parts.append(f"{total_cpu_cores}-core CPU")
        if gpu_cores:
            parts.append(f"{gpu_cores}-core GPU")
        mem_str = _format_memory_gb(ram_total_mib)
        if mem_str:
            parts.append(f"{mem_str} Unified Memory" if pinfo.is_apple_silicon else f"{mem_str} RAM")

        has_mlx = any("mlx" in b for b in accel_lower)
        has_vt = any("videotoolbox" in b for b in accel_lower)
        transcription_accel = "MLX Metal" if has_mlx else "CPU"
        video_encoding_accel = "Apple VideoToolbox" if has_vt else "CPU (x264)"
        return HardwareCapabilities(
            platform="macos",
            device_name=device_name,
            specs_summary=" · ".join(parts) if parts else f"{cpu_physical}-core CPU",
            transcription_accel=transcription_accel,
            video_encoding_accel=video_encoding_accel,
            has_hardware_accel=has_mlx or has_vt,
            is_apple_silicon=pinfo.is_apple_silicon,
            cpu_physical=cpu_physical,
            cpu_logical=cpu_logical,
            ram_total_mib=ram_total_mib,
            vram_total_mib=None,
            cpu_perf_cores=p_cores,
            cpu_eff_cores=e_cores,
            gpu_cores=gpu_cores,
            accel_backends=accel,
            encoding_preference="H.264",
        )

    # Windows / Linux: inspect NVIDIA GPU once if NVML is available
    gpu_name: str | None = None
    vram_total_mib: int | None = None
    if pynvml is not None:
        nvml_inited = False
        try:
            pynvml.nvmlInit()
            nvml_inited = True
            handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            raw_name = pynvml.nvmlDeviceGetName(handle)
            gpu_name = raw_name.decode("utf-8", "replace") if isinstance(raw_name, bytes) else str(raw_name)
            mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
            vram_total_mib = int(mem.total // (1024 * 1024))
        except Exception:
            gpu_name = None
            vram_total_mib = None
        finally:
            if nvml_inited:
                try:
                    pynvml.nvmlShutdown()
                except Exception:
                    pass

    has_cuda = any("cuda" in b for b in accel_lower)
    has_nvenc = any("nvenc" in b for b in accel_lower)
    transcription_accel = "NVIDIA CUDA" if has_cuda else "CPU"
    video_encoding_accel = "NVIDIA NVENC" if has_nvenc else "CPU (x264)"

    if gpu_name:
        device_name = gpu_name
        spec_parts: list[str] = []
        vram_str = _format_memory_gb(vram_total_mib)
        if vram_str:
            spec_parts.append(f"{vram_str} VRAM")
        mem_str = _format_memory_gb(ram_total_mib)
        if mem_str:
            spec_parts.append(f"{mem_str} RAM")
        specs_summary = " · ".join(spec_parts) if spec_parts else f"{cpu_physical}-core CPU"
    else:
        device_name = pinfo.cpu_brand or f"{cpu_physical}-core CPU"
        mem_str = _format_memory_gb(ram_total_mib)
        specs_summary = f"{cpu_physical}-core CPU · {mem_str} RAM" if mem_str else f"{cpu_physical}-core CPU"

    return HardwareCapabilities(
        platform="windows" if pinfo.is_windows else "linux",
        device_name=device_name,
        specs_summary=specs_summary,
        transcription_accel=transcription_accel,
        video_encoding_accel=video_encoding_accel,
        has_hardware_accel=has_cuda or has_nvenc,
        is_apple_silicon=False,
        cpu_physical=cpu_physical,
        cpu_logical=cpu_logical,
        ram_total_mib=ram_total_mib,
        vram_total_mib=vram_total_mib,
        accel_backends=accel,
        encoding_preference="H.264",
    )


def detect_hardware_capabilities(*, force_refresh: bool = False) -> HardwareCapabilities:
    """Return cached static hardware capabilities; recompute only when explicitly refreshed."""
    if force_refresh:
        clear_hardware_capability_cache()
    return _detect_static_hardware_capabilities()


def clear_hardware_capability_cache() -> None:
    """Invalidate cached static hardware and acceleration probes (e.g., after dependency changes)."""
    detect_acceleration_backends.cache_clear()
    _detect_static_hardware_capabilities.cache_clear()


@dataclass(frozen=True, slots=True)
class ProfileLimits:
    profile: str
    cpu_threads: int
    ffmpeg_threads: int
    whisper_batch_size: int
    tracking_sample_interval: float
    nvenc_preset: str
    cpu_preset: str
    subprocess_priority_flags: int


def resolve_profile_limits(profile: str, snapshot: HardwareSnapshot) -> ProfileLimits:
    """Compute validated CPU, GPU, and I/O limits from the selected profile and real hardware."""
    selected = profile if profile in PROFILES else "balanced"
    physical = max(1, snapshot.cpu_physical)
    logical = max(physical, snapshot.cpu_logical)
    vram_mib = snapshot.vram_total_mib or 0
    free_vram_mib = snapshot.vram_free_mib if snapshot.vram_free_mib is not None else vram_mib
    avail_ram_mib = snapshot.ram_available_mib if snapshot.ram_available_mib is not None else 4096
    total_ram_mib = snapshot.ram_total_mib if snapshot.ram_total_mib is not None else 16384

    if snapshot.unified_memory:
        perf_cores = max(2, snapshot.cpu_perf_cores or max(2, physical // 2))
        avail_ratio = (avail_ram_mib / max(1, total_ram_mib)) if total_ram_mib else 0.5
        high_pressure = (
            snapshot.memory_pressure_level == "critical"
            or snapshot.thermal_pressure == "Critical"
        )
        elevated_pressure = (
            snapshot.memory_pressure_level == "warning"
            or snapshot.thermal_pressure == "Serious"
            or avail_ratio < 0.20
            or (snapshot.swap_used_mib is not None and snapshot.swap_used_mib >= 2048)
        )
        on_battery = snapshot.power_source == "Battery Power"

        if high_pressure:
            return ProfileLimits(
                profile=selected,
                cpu_threads=max(2, perf_cores // 2),
                ffmpeg_threads=max(2, perf_cores // 2),
                whisper_batch_size=1,
                tracking_sample_interval=1.25,
                nvenc_preset="videotoolbox",
                cpu_preset="medium",
                subprocess_priority_flags=0,
            )

        if selected == "eco" or (on_battery and selected == "balanced" and elevated_pressure):
            return ProfileLimits(
                profile=selected,
                cpu_threads=max(2, min(perf_cores, physical // 2)),
                ffmpeg_threads=max(2, min(perf_cores, physical // 2)),
                whisper_batch_size=1 if elevated_pressure else 2,
                tracking_sample_interval=1.0,
                nvenc_preset="videotoolbox",
                cpu_preset="medium",
                subprocess_priority_flags=0,
            )
        if selected == "turbo":
            threads = max(2, perf_cores if (elevated_pressure or on_battery) else logical)
            batch = 2 if elevated_pressure else (6 if avail_ram_mib >= 6000 else (4 if avail_ram_mib >= 3500 else 2))
            return ProfileLimits(
                profile="turbo",
                cpu_threads=threads,
                ffmpeg_threads=threads,
                whisper_batch_size=batch,
                tracking_sample_interval=0.75 if elevated_pressure else 0.5,
                nvenc_preset="videotoolbox",
                cpu_preset="fast",
                subprocess_priority_flags=0,
            )
        # Balanced (default)
        threads = max(2, perf_cores if (elevated_pressure or on_battery) else physical)
        batch = 1 if elevated_pressure else (4 if avail_ram_mib >= 4500 else 2)
        return ProfileLimits(
            profile="balanced",
            cpu_threads=threads,
            ffmpeg_threads=threads,
            whisper_batch_size=batch,
            tracking_sample_interval=0.85 if elevated_pressure else 0.75,
            nvenc_preset="videotoolbox",
            cpu_preset="medium",
            subprocess_priority_flags=0,
        )

    if selected == "eco":
        cpu_threads = max(2, physical // 2)
        ffmpeg_threads = max(2, physical // 2)
        batch = 4 if vram_mib >= 5500 and free_vram_mib >= 2500 else 2
        if avail_ram_mib < 2500:
            batch = min(batch, 2)
        return ProfileLimits(
            profile="eco",
            cpu_threads=cpu_threads,
            ffmpeg_threads=ffmpeg_threads,
            whisper_batch_size=batch,
            tracking_sample_interval=1.0,
            nvenc_preset="p6",
            cpu_preset="medium",
            subprocess_priority_flags=_BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0,
        )

    if selected == "turbo":
        cpu_threads = max(2, logical - 1 if logical >= 8 else logical)
        ffmpeg_threads = max(2, logical)
        if vram_mib >= 5500 and free_vram_mib >= 3200:
            batch = 12
        elif vram_mib >= 3800:
            batch = 6
        else:
            batch = 4
        if avail_ram_mib < 2500:
            batch = min(batch, 4)
        return ProfileLimits(
            profile="turbo",
            cpu_threads=cpu_threads,
            ffmpeg_threads=ffmpeg_threads,
            whisper_batch_size=batch,
            tracking_sample_interval=0.5,
            nvenc_preset="p4",
            cpu_preset="fast",
            subprocess_priority_flags=_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0,
        )

    # Balanced (default)
    cpu_threads = max(2, min(logical, max(physical, logical // 2 + 2)))
    ffmpeg_threads = max(2, physical)
    if vram_mib >= 5500 and free_vram_mib >= 2800:
        batch = 8
    elif vram_mib >= 3800:
        batch = 4
    else:
        batch = 2
    if avail_ram_mib < 2500:
        batch = min(batch, 2)
    return ProfileLimits(
        profile="balanced",
        cpu_threads=cpu_threads,
        ffmpeg_threads=ffmpeg_threads,
        whisper_batch_size=batch,
        tracking_sample_interval=0.75,
        nvenc_preset="p5",
        cpu_preset="medium",
        subprocess_priority_flags=_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0,
    )


class HardwareMonitor:
    """Lifecycle-aware hardware monitor for active processing jobs (zero idle polling)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._nvml_ready = False
        self._nvml_failed = False
        self._gpu_handle = None
        self._thermal_paused = False
        self._active_sessions = 0
        self._macos_probe_ts = 0.0
        self._macos_mem_pressure: tuple[str | None, str] = (None, "normal")
        self._macos_power: tuple[str | None, int | None, bool | None] = (None, None, None)

    @property
    def active_sessions(self) -> int:
        with self._lock:
            return self._active_sessions

    def begin_processing_session(self) -> None:
        """Mark an active processing job so on-demand hardware checks can run."""
        with self._lock:
            self._active_sessions += 1

    def end_processing_session(self) -> None:
        """Release a processing session and clear transient thermal state when idle."""
        with self._lock:
            self._active_sessions = max(0, self._active_sessions - 1)
            if self._active_sessions == 0:
                self._thermal_paused = False
                self._macos_probe_ts = 0.0

    @contextmanager
    def processing_session(self) -> Iterator[None]:
        """Context manager scoping hardware monitoring strictly to active processing."""
        self.begin_processing_session()
        try:
            yield
        finally:
            self.end_processing_session()

    def capabilities(self, *, force_refresh: bool = False) -> HardwareCapabilities:
        """Return cached static hardware capability overview without triggering live telemetry."""
        return detect_hardware_capabilities(force_refresh=force_refresh)

    def _ensure_nvml(self) -> bool:
        if self._nvml_ready:
            return True
        if self._nvml_failed or pynvml is None:
            return False
        try:
            pynvml.nvmlInit()
            self._gpu_handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            self._nvml_ready = True
            return True
        except Exception:
            self._nvml_failed = True
            self._gpu_handle = None
            return False

    def snapshot(self) -> HardwareSnapshot:
        cpu_percent: float | None = None
        cpu_physical = os.cpu_count() or 1
        cpu_logical = os.cpu_count() or 1
        ram_total_mib = ram_used_mib = ram_available_mib = None
        swap_total_mib = swap_used_mib = None

        if psutil is not None:
            try:
                cpu_percent = float(psutil.cpu_percent(interval=None))
                cpu_physical = psutil.cpu_count(logical=False) or cpu_logical
                cpu_logical = psutil.cpu_count(logical=True) or cpu_physical
                vm = psutil.virtual_memory()
                ram_total_mib = int(vm.total // (1024 * 1024))
                ram_used_mib = int((vm.total - vm.available) // (1024 * 1024))
                ram_available_mib = int(vm.available // (1024 * 1024))
                sw = psutil.swap_memory()
                swap_total_mib = int(sw.total // (1024 * 1024))
                swap_used_mib = int(sw.used // (1024 * 1024))
            except Exception:
                pass

        gpu_name = None
        gpu_util_percent = vram_total_mib = vram_used_mib = vram_free_mib = vram_app_mib = gpu_temp_c = None
        vram_app_active = False
        gpu_power_w = None
        pinfo = detect_platform()
        unified_memory = pinfo.is_apple_silicon
        gpu_backend = "apple-silicon" if pinfo.is_apple_silicon else "none"
        cpu_perf_cores = cpu_eff_cores = gpu_cores = None
        memory_pressure = None
        memory_pressure_level = "normal"
        thermal_pressure = None
        battery_percent = None
        battery_charging = None
        power_source = None

        if pinfo.is_macos:
            cpu_perf_cores, cpu_eff_cores, gpu_cores = _apple_static_hardware()
            if pinfo.is_apple_silicon:
                core_suffix = f", {gpu_cores}-core GPU" if gpu_cores else ""
                gpu_name = f"{pinfo.cpu_brand} (Apple Silicon{core_suffix})"
            thermal_pressure = _read_macos_thermal_state()
            now = time.monotonic()
            if now - self._macos_probe_ts >= 5.0:
                self._macos_probe_ts = now
                try:
                    mp_out = subprocess.run(["memory_pressure", "-Q"], capture_output=True, text=True, timeout=2).stdout
                    self._macos_mem_pressure = parse_memory_pressure_output(mp_out)
                except (OSError, subprocess.SubprocessError):
                    pass
                try:
                    pm_out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=2).stdout
                    self._macos_power = parse_pmset_battery_output(pm_out)
                except (OSError, subprocess.SubprocessError):
                    pass
            memory_pressure, memory_pressure_level = self._macos_mem_pressure
            power_source, battery_percent, battery_charging = self._macos_power

        if not pinfo.is_macos:
            with self._lock:
                if self._ensure_nvml() and self._gpu_handle is not None:
                    gpu_backend = "nvidia"
                    try:
                        raw_name = pynvml.nvmlDeviceGetName(self._gpu_handle)
                        gpu_name = raw_name.decode("utf-8", "replace") if isinstance(raw_name, bytes) else str(raw_name)
                    except Exception:
                        pass
                    try:
                        mem = pynvml.nvmlDeviceGetMemoryInfo(self._gpu_handle)
                        vram_total_mib = int(mem.total // (1024 * 1024))
                        vram_used_mib = int(mem.used // (1024 * 1024))
                        vram_free_mib = int(mem.free // (1024 * 1024))
                        from .speech_engine import _nvml_process_vram, _tracked_pids
                        vram_app_mib, vram_app_active = _nvml_process_vram(
                            self._gpu_handle, int(mem.total), _tracked_pids(),
                        )
                    except Exception:
                        pass
                    try:
                        util = pynvml.nvmlDeviceGetUtilizationRates(self._gpu_handle)
                        gpu_util_percent = int(util.gpu)
                    except Exception:
                        pass
                    try:
                        gpu_temp_c = int(pynvml.nvmlDeviceGetTemperature(self._gpu_handle, pynvml.NVML_TEMPERATURE_GPU))
                    except Exception:
                        pass
                    try:
                        gpu_power_w = round(pynvml.nvmlDeviceGetPowerUsage(self._gpu_handle) / 1000.0, 1)
                    except Exception:
                        pass

        return HardwareSnapshot(
            cpu_percent=cpu_percent,
            cpu_physical=cpu_physical,
            cpu_logical=cpu_logical,
            ram_total_mib=ram_total_mib,
            ram_used_mib=ram_used_mib,
            ram_available_mib=ram_available_mib,
            gpu_name=gpu_name,
            gpu_util_percent=gpu_util_percent,
            vram_total_mib=vram_total_mib,
            vram_used_mib=vram_used_mib,
            vram_free_mib=vram_free_mib,
            vram_app_mib=vram_app_mib,
            vram_app_active=vram_app_active,
            gpu_temp_c=gpu_temp_c,
            gpu_power_w=gpu_power_w,
            cpu_temp_c=None,  # Unavailable via standard user-mode APIs without fabricating
            unified_memory=unified_memory,
            gpu_backend=gpu_backend,
            cpu_perf_cores=cpu_perf_cores,
            cpu_eff_cores=cpu_eff_cores,
            gpu_cores=gpu_cores,
            swap_total_mib=swap_total_mib,
            swap_used_mib=swap_used_mib,
            memory_pressure=memory_pressure,
            memory_pressure_level=memory_pressure_level,
            thermal_pressure=thermal_pressure,
            battery_percent=battery_percent,
            battery_charging=battery_charging,
            power_source=power_source,
            rosetta_active=pinfo.is_rosetta,
            accel_backends=detect_acceleration_backends(),
        )

    def should_pause_for_thermal(self, settings: PerformanceSettings, snap: HardwareSnapshot) -> bool:
        if not settings.thermal_protection:
            self._thermal_paused = False
            return False
        if snap.unified_memory:
            if snap.thermal_pressure == "Critical" or snap.memory_pressure_level == "critical":
                self._thermal_paused = True
            elif snap.thermal_pressure in (None, "Nominal", "Fair") and snap.memory_pressure_level != "critical":
                self._thermal_paused = False
            return self._thermal_paused
        if snap.gpu_temp_c is None:
            self._thermal_paused = False
            return False
        if not self._thermal_paused and snap.gpu_temp_c >= settings.gpu_temp_limit_c:
            self._thermal_paused = True
        elif self._thermal_paused and snap.gpu_temp_c <= settings.gpu_temp_resume_c:
            self._thermal_paused = False
        return self._thermal_paused

    def wait_if_constrained(
        self,
        settings: PerformanceSettings,
        cancel_event: threading.Event,
        log: Callable[[str], None] | None = None,
        *,
        poll_seconds: float = 2.0,
    ) -> None:
        """Pause at safe job boundaries under validated thermal or critical memory pressure."""
        announced_thermal = False
        while not cancel_event.is_set():
            snap = self.snapshot()
            thermal_pause = self.should_pause_for_thermal(settings, snap)
            if not thermal_pause:
                if announced_thermal and log:
                    log("System thermal and memory conditions normalized; resuming processing")
                return
            if thermal_pause and not announced_thermal:
                announced_thermal = True
                if log:
                    if snap.unified_memory:
                        log(
                            f"Automatic resource protection active "
                            f"(thermal={snap.thermal_pressure or 'unknown'}, "
                            f"memory={snap.memory_pressure_level}); pausing at stage boundary"
                        )
                    else:
                        log(
                            f"Automatic thermal protection active (GPU {snap.gpu_temp_c}°C >= {settings.gpu_temp_limit_c}°C); "
                            f"cooling down to {settings.gpu_temp_resume_c}°C"
                        )
            cancel_event.wait(poll_seconds)

    def shutdown(self) -> None:
        with self._lock:
            self._active_sessions = 0
            self._thermal_paused = False
            if self._nvml_ready and pynvml is not None:
                try:
                    pynvml.nvmlShutdown()
                except Exception:
                    pass
            self._nvml_ready = False
            self._gpu_handle = None
