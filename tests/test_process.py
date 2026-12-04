import os
import subprocess
import sys
import threading

import pytest

from autoclip_studio.process import CancelledError, ProcessManager


@pytest.mark.skipif(os.name != "nt", reason="Tests Windows Job Objects")
def test_cancel_terminates_child_and_grandchild():
    import win32api
    import win32con
    import win32event

    runner = ProcessManager()
    ready = threading.Event()
    child_ids = []
    errors = []
    script = (
        "import subprocess, sys, time; "
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(90)']); "
        "print(child.pid, flush=True); time.sleep(90)"
    )

    def run():
        try:
            runner.run([sys.executable, "-c", script],
                       on_output=lambda line: (child_ids.append(int(line)), ready.set()))
        except Exception as error:
            errors.append(error)

    worker = threading.Thread(target=run)
    worker.start()
    try:
        assert ready.wait(10), errors
        child = win32api.OpenProcess(win32con.SYNCHRONIZE, False, child_ids[0])
        try:
            runner.cancel()
            assert win32event.WaitForSingleObject(child, 5000) == win32event.WAIT_OBJECT_0
        finally:
            child.Close()
    finally:
        runner.cancel()
        worker.join(10)
    assert not worker.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], CancelledError)

def test_model_initialization_defers_cancellation_and_rejects_repeats():
    import pytest
    from autoclip_studio.process import CancelledError

    manager = ProcessManager()
    stages = []
    manager.initialization_changed = stages.append
    with pytest.raises(CancelledError):
        with manager.model_initialization("Loading Whisper model"):
            assert manager.cancel(background=True)
            assert not manager.cancel(background=True)
            assert manager._cancel_thread is None
    assert stages == ["Loading Whisper model", ""]
    with pytest.raises(CancelledError), manager.model_initialization("Loading again"):
        raise AssertionError("Cancelled work must not start loading")
    manager.reset()
    with pytest.raises(RuntimeError, match="broken"):
        with manager.model_initialization("Loading again"):
            raise RuntimeError("broken")
    assert stages[-2:] == ["Loading again", ""]
    assert manager.cancel(background=True)
    manager.wait_for_cancellation()
    assert not manager.cancel(background=True)


def test_cancel_background_nonblocking_idempotent_and_resilient(monkeypatch):
    import time

    manager = ProcessManager()
    calls = []
    release = threading.Event()

    def slow_terminate():
        calls.append(threading.current_thread().name)
        release.wait(2.0)

    monkeypatch.setattr(manager, "terminate_all", slow_terminate)
    started = time.monotonic()
    assert manager.cancel(background=True) is True
    elapsed = time.monotonic() - started
    assert elapsed < 0.2
    for _ in range(4):
        assert manager.cancel(background=True) is False
    assert len(calls) <= 1
    release.set()
    manager.wait_for_cancellation()
    assert calls == ["autoclip-cancel"]

    # Subprocess termination error/timeout on one child must still clean up remaining owned children
    manager.reset()

    class _FakeProc:
        def __init__(self, pid: int, *, fail_wait: bool = False):
            self.pid = pid
            self.killed = False
            self.waited = 0
            self.fail_wait = fail_wait

        def poll(self):
            return None if not self.killed else 1

        def send_signal(self, _sig):
            if self.fail_wait:
                raise OSError("Access denied")

        def kill(self):
            self.killed = True

        def wait(self, timeout=None):
            self.waited += 1
            if self.fail_wait and not self.killed:
                raise subprocess.TimeoutExpired("fake", timeout or 1)
            return 1

    p1 = _FakeProc(101, fail_wait=True)
    p2 = _FakeProc(102, fail_wait=False)
    monkeypatch.undo()
    with manager._lock:
        manager._processes[p1] = None
        manager._processes[p2] = None
    manager.terminate_all()
    assert p1.killed and p2.waited >= 1
    manager._processes.clear()


def test_transcription_backend_init_guards_and_cancellation(monkeypatch, tmp_path):
    import sys
    import types
    from pathlib import Path
    from autoclip_studio.speech_engine import Purfview, SpeechSettings
    from autoclip_studio import transcription

    media_file = tmp_path / "audio.wav"
    media_file.write_bytes(b"RIFF")

    # 1. Cancel before initialization prevents loading altogether
    mgr = ProcessManager()
    mgr.cancel()
    with pytest.raises(CancelledError):
        with mgr.model_initialization("Initializing transcription model..."):
            raise AssertionError("Must not load after pre-cancellation")

    # 2. Python Faster-Whisper emits init lifecycle & cleans up on cancel and on init failure
    stages = []
    mgr = ProcessManager()
    mgr.initialization_changed = stages.append
    unloaded = []

    class _FakeModel:
        class _Inner:
            def unload_model(self):
                unloaded.append(True)

        def __init__(self, *_a, **_kw):
            self.model = self._Inner()

        def transcribe(self, *_a, **_kw):
            class _Iter:
                def __init__(self):
                    self.closed = False

                def __iter__(self):
                    yield types.SimpleNamespace(start=0.0, end=1.0, text="hi", no_speech_prob=0.1, avg_logprob=-0.2, words=[])
                    mgr.cancel()
                    yield types.SimpleNamespace(start=1.0, end=2.0, text="bye", no_speech_prob=0.1, avg_logprob=-0.2, words=[])

                def close(self):
                    self.closed = True

            return _Iter(), types.SimpleNamespace(duration=2.0, language="en")

    fake_fw = types.ModuleType("faster_whisper")
    fake_fw.WhisperModel = _FakeModel
    fake_fw.BatchedInferencePipeline = object
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)
    reporter = transcription._Reporter("small", lambda _p: None)
    with pytest.raises(CancelledError):
        transcription._run_python("small", media_file, "cpu", "int8", 1, "en", SpeechSettings(), mgr, reporter)
    assert stages == ["Initializing transcription model...", ""]
    assert unloaded == [True]

    # Init failure resets _initializing and notifies ""
    class _BrokenModel:
        def __init__(self, *_a, **_kw):
            raise RuntimeError("cuda init boom")

    fake_fw.WhisperModel = _BrokenModel
    mgr.reset()
    stages.clear()
    with pytest.raises(RuntimeError, match="cuda init boom"):
        transcription._run_python("small", media_file, "cuda", "float16", 1, "en", SpeechSettings(), mgr, reporter)
    assert stages == ["Initializing transcription model...", ""]
    assert not mgr._initializing

    # 3. macOS MLX Whisper wraps ModelHolder.get_model with model_initialization guard
    stages.clear()
    mgr.reset()
    fake_mlx_tr = types.ModuleType("mlx_whisper.transcribe")
    fake_mlx_tr.HOP_LENGTH = 160
    fake_mlx_tr.SAMPLE_RATE = 16000
    fake_mlx_tr.tqdm = types.SimpleNamespace(tqdm=object)

    class _Holder:
        @staticmethod
        def get_model(*_a, **_kw):
            stages.append(f"during_init={mgr._initializing}")
            return object()

    fake_mlx_tr.ModelHolder = _Holder
    fake_mlx = types.ModuleType("mlx_whisper")

    def _fake_transcribe(_path, **_kw):
        fake_mlx_tr.ModelHolder.get_model("repo")
        return {"segments": [{"start": 0.0, "end": 1.0, "text": "ok", "words": []}], "language": "en"}

    fake_mlx.transcribe = _fake_transcribe
    monkeypatch.setitem(sys.modules, "mlx_whisper", fake_mlx)
    monkeypatch.setitem(sys.modules, "mlx_whisper.transcribe", fake_mlx_tr)
    entries, lang, _dur = transcription._run_mlx_whisper("repo", media_file, "en", SpeechSettings(), mgr, reporter)
    assert entries and lang == "en"
    assert stages == ["Initializing transcription model...", "during_init=True", ""]

    # 4. Windows Purfview XXL remains interruptible (never sets _initializing)
    mgr.reset()
    stages.clear()
    engine = Purfview(Path("purfview.exe"), {"--print_progress"}, "v1", True)
    model_dir = tmp_path / "model"
    model_dir.mkdir()
    (model_dir / "model.bin").write_bytes(b"0")

    def _fake_run(cmd, on_output=None, **_kw):
        assert not mgr._initializing
        if on_output:
            on_output("Loading weights...")
        mgr.cancel()
        raise CancelledError("Processing cancelled")

    monkeypatch.setattr(mgr, "run", _fake_run)
    with pytest.raises(CancelledError):
        transcription._run_purfview(engine, model_dir, "small", media_file, "cuda", "float16", 1, "en",
                                    SpeechSettings(), mgr, lambda _s: None, reporter, 10.0)
    assert stages == []

