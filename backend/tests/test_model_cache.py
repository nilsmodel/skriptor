"""The worker's warm model cache: each model loads once per size or language, with
the configured device and compute type; a failed load is retried on the next job;
diarization needs a HuggingFace token; only a GPU worker preloads and frees CUDA
memory. whisperx and torch are imported lazily, so fakes stand in for them."""

from __future__ import annotations

import gc
import sys
import types

import pytest

from app.config import settings
from app.transcription import model_cache

pytestmark = pytest.mark.unit

# Stand-in for the HuggingFace token (not a real token).
_HF = "fake-hf"


class _LogRecorder:
    """Stands in for a module's structlog logger and records every call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def __getattr__(self, level: str):
        return lambda event, **kw: self.calls.append((level, event, kw))


@pytest.fixture(autouse=True)
def _cold_cache(monkeypatch):
    """Every test starts like a fresh CPU worker child: nothing loaded yet, and the
    device does not come from the WHISPERX_DEVICE of the test process."""
    monkeypatch.setattr(model_cache, "_asr", {})
    monkeypatch.setattr(model_cache, "_align", {})
    monkeypatch.setattr(model_cache, "_diarizer", None)
    monkeypatch.setattr(settings, "whisperx_device", "cpu")


@pytest.fixture
def log(monkeypatch) -> _LogRecorder:
    recorder = _LogRecorder()
    monkeypatch.setattr(model_cache, "log", recorder)
    return recorder


class _FakeWhisperx:
    """Records model loads; ``fail``: languages / sizes whose load raises."""

    def __init__(self) -> None:
        self.loads: list[tuple] = []
        self.fail: set[str] = set()

    def load_model(self, size, device, **kw):
        self.loads.append(("asr", size, device, kw))
        if size in self.fail:
            raise RuntimeError(f"model {size} not downloadable")
        return types.SimpleNamespace(kind="asr", size=size)

    def load_align_model(self, *, language_code, device):
        self.loads.append(("align", language_code, device))
        if language_code in self.fail:
            raise ValueError(f"No default align-model for language: {language_code}")
        return types.SimpleNamespace(kind="align", language=language_code), {"lang": language_code}


@pytest.fixture
def whisperx(monkeypatch) -> _FakeWhisperx:
    fake = _FakeWhisperx()
    module = types.ModuleType("whisperx")
    module.load_model = fake.load_model
    module.load_align_model = fake.load_align_model
    monkeypatch.setitem(sys.modules, "whisperx", module)
    return fake


class _Pipeline:
    """whisperx.diarize.DiarizationPipeline as in whisperx 3.8 (``use_auth_token``)."""

    created: list[dict] = []

    def __init__(self, model_name=None, use_auth_token=None, device="cpu"):
        type(self).created.append(
            {"model_name": model_name, "use_auth_token": use_auth_token, "device": device}
        )


class _RenamedPipeline:
    """Newer WhisperX: the argument is called ``token``."""

    created: list[dict] = []

    def __init__(self, model_name=None, token=None, device="cpu"):
        type(self).created.append({"model_name": model_name, "token": token, "device": device})


@pytest.fixture
def diarize_module(monkeypatch):
    def _install(cls):
        cls.created = []
        pkg = types.ModuleType("whisperx")
        mod = types.ModuleType("whisperx.diarize")
        mod.DiarizationPipeline = cls
        pkg.diarize = mod
        monkeypatch.setitem(sys.modules, "whisperx", pkg)
        monkeypatch.setitem(sys.modules, "whisperx.diarize", mod)
        return cls

    return _install


# ---- ASR models -------------------------------------------------------------------------
def test_asr_model_loads_once_per_size_with_the_configured_device(whisperx, monkeypatch):
    monkeypatch.setattr(settings, "whisperx_device", "cuda")
    monkeypatch.setattr(settings, "whisperx_compute_type", "float16")
    monkeypatch.setattr(settings, "whisperx_model_cache_dir", "models-test")

    small = model_cache.get_asr_model("small")
    assert model_cache.get_asr_model("small") is small  # warm: no second load
    base = model_cache.get_asr_model("base")

    assert (small.size, base.size) == ("small", "base")
    options = {"compute_type": "float16", "download_root": "models-test"}
    assert whisperx.loads == [("asr", "small", "cuda", options), ("asr", "base", "cuda", options)]


def test_failed_asr_load_is_retried_by_the_next_job(whisperx):
    whisperx.fail.add("large-v3")
    with pytest.raises(RuntimeError, match="not downloadable"):
        model_cache.get_asr_model("large-v3")
    whisperx.fail.clear()
    assert model_cache.get_asr_model("large-v3").size == "large-v3"
    assert [load[1] for load in whisperx.loads] == ["large-v3", "large-v3"]


# ---- alignment models -------------------------------------------------------------------
def test_align_model_loads_once_per_language_on_the_configured_device(whisperx, monkeypatch):
    # On a GPU worker the segments are aligned on cuda: the model must be there too.
    monkeypatch.setattr(settings, "whisperx_device", "cuda")
    model_de, meta_de = model_cache.get_align_model("de")
    assert model_cache.get_align_model("de") == (model_de, meta_de)
    model_cache.get_align_model("en")

    assert (model_de.language, meta_de) == ("de", {"lang": "de"})
    assert whisperx.loads == [("align", "de", "cuda"), ("align", "en", "cuda")]


def test_unsupported_alignment_language_raises_and_is_not_cached(whisperx):
    # pipeline.run catches this and keeps the unaligned segments.
    whisperx.fail.add("xx")
    for _ in range(2):
        with pytest.raises(ValueError, match="No default align-model"):
            model_cache.get_align_model("xx")
    assert whisperx.loads == [("align", "xx", "cpu")] * 2


# ---- diarization ------------------------------------------------------------------------
def test_diarization_without_a_token_fails_with_a_hint(diarize_module, monkeypatch):
    pipeline_cls = diarize_module(_Pipeline)
    monkeypatch.setattr(settings, "hf_token", "")
    for _ in range(2):  # nothing is cached: each job gets the same answer
        with pytest.raises(RuntimeError, match="HF_TOKEN"):
            model_cache.get_diarizer()
    assert pipeline_cls.created == []


def test_diarizer_loads_once_with_the_token_and_the_default_model(diarize_module, monkeypatch):
    pipeline_cls = diarize_module(_Pipeline)
    monkeypatch.setattr(settings, "hf_token", _HF)
    monkeypatch.setattr(settings, "whisperx_diarization_model", "")
    monkeypatch.setattr(settings, "whisperx_device", "cuda")

    first = model_cache.get_diarizer()
    assert model_cache.get_diarizer() is first
    # An empty setting means WhisperX's own default model (None), not a model named "".
    assert pipeline_cls.created == [{"model_name": None, "use_auth_token": _HF, "device": "cuda"}]


def test_configured_diarization_model_is_used(diarize_module, monkeypatch):
    pipeline_cls = diarize_module(_Pipeline)
    monkeypatch.setattr(settings, "hf_token", _HF)
    monkeypatch.setattr(settings, "whisperx_diarization_model", "pyannote/speaker-diarization-3.1")
    model_cache.get_diarizer()
    assert pipeline_cls.created[0]["model_name"] == "pyannote/speaker-diarization-3.1"


def test_newer_whisperx_gets_the_token_under_its_new_name(diarize_module, monkeypatch):
    pipeline_cls = diarize_module(_RenamedPipeline)
    monkeypatch.setattr(settings, "hf_token", _HF)
    monkeypatch.setattr(settings, "whisperx_diarization_model", "")
    monkeypatch.setattr(settings, "whisperx_device", "cuda")

    assert isinstance(model_cache.get_diarizer(), _RenamedPipeline)
    assert pipeline_cls.created == [{"model_name": None, "token": _HF, "device": "cuda"}]


# ---- warm start -------------------------------------------------------------------------
def test_cpu_worker_does_not_preload(whisperx, log, monkeypatch):
    monkeypatch.setattr(settings, "whisperx_device", "cpu")
    model_cache.warm_default()
    assert whisperx.loads == []
    assert log.calls == [("info", "warm_default_skipped", {"reason": "cpu", "device": "cpu"})]


def test_gpu_worker_preloads_the_default_model(whisperx, monkeypatch):
    monkeypatch.setattr(settings, "whisperx_device", "cuda")
    monkeypatch.setattr(settings, "whisperx_default_model", "medium")
    model_cache.warm_default()
    assert [load[1:3] for load in whisperx.loads] == [("medium", "cuda")]
    # The first job finds it warm: no second load.
    assert model_cache.get_asr_model("medium").size == "medium"
    assert len(whisperx.loads) == 1


def test_failed_preload_is_logged_and_the_worker_starts(whisperx, log, monkeypatch):
    monkeypatch.setattr(settings, "whisperx_device", "cuda")
    monkeypatch.setattr(settings, "whisperx_default_model", "medium")
    whisperx.fail.add("medium")
    model_cache.warm_default()  # must not raise: jobs load it lazily
    assert [(lvl, ev) for lvl, ev, _ in log.calls if lvl == "warning"] == [
        ("warning", "warm_default_failed")
    ]
    assert log.calls[-1][2] == {"error": "model medium not downloadable"}


# ---- between jobs -----------------------------------------------------------------------
@pytest.fixture
def scratch(monkeypatch) -> dict:
    """Count gc.collect() and torch.cuda.empty_cache() calls."""
    seen = {"gc": 0, "cuda": 0}

    def _collect(*_a):
        seen["gc"] += 1
        return 0

    def _empty_cache():
        seen["cuda"] += 1

    monkeypatch.setattr(gc, "collect", _collect)
    cuda = types.SimpleNamespace(empty_cache=_empty_cache)
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(cuda=cuda))
    return seen


def test_cpu_worker_only_collects_garbage(scratch, log, monkeypatch):
    monkeypatch.setattr(settings, "whisperx_device", "cpu")
    model_cache.release_transient_memory()
    assert scratch == {"gc": 1, "cuda": 0}
    assert log.calls == []


def test_gpu_worker_also_empties_the_cuda_cache(scratch, log, monkeypatch):
    monkeypatch.setattr(settings, "whisperx_device", "cuda")
    model_cache.release_transient_memory()
    assert scratch == {"gc": 1, "cuda": 1}
    assert log.calls == []
