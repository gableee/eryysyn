"""Every Hugging Face model is pinned to one reviewed commit and loaded from the local cache first.

Without a pin, a new commit on Hugging Face would change search results (and could change what code
or weights we load) without any change in this repo. Without "cache first", every load still asks
huggingface.co about the pinned commit: measured 2026-11-29, with the network unreachable, loading the
bge tokenizer hung for 2 min 5 s (retries); cache first made 0 network attempts.
"""

import re

import pytest

from app.rag import chunk, embed
from app.rag.models import EMBEDDING_MODEL, EMBEDDING_REVISION, load_pinned


def test_embedding_revision_is_a_full_commit_hash():
    assert re.fullmatch(r"[0-9a-f]{40}", EMBEDDING_REVISION)


def _recorder(calls):
    def fake(name, **kwargs):
        calls.append((name, kwargs))
        return object()
    return fake


def test_load_pinned_tries_the_local_cache_first():
    calls = []
    load_pinned(_recorder(calls), "org/model", revision="a" * 40)
    assert calls == [("org/model", {"revision": "a" * 40, "local_files_only": True})]


def test_load_pinned_downloads_the_same_pinned_commit_on_a_cache_miss():
    calls = []

    def loader(name, **kwargs):
        calls.append(kwargs)
        if kwargs.get("local_files_only"):
            raise FileNotFoundError("not in the cache")   # what huggingface_hub raises on a miss
        return "downloaded"

    assert load_pinned(loader, "org/model", revision="b" * 40) == "downloaded"
    assert calls == [{"revision": "b" * 40, "local_files_only": True}, {"revision": "b" * 40}]


def test_load_pinned_refuses_a_missing_or_short_revision():
    with pytest.raises(ValueError):
        load_pinned(_recorder([]), "org/model", revision="main")
    with pytest.raises(ValueError):
        load_pinned(_recorder([]), "org/model")


def test_embedder_loads_the_pinned_revision_cache_first_with_safetensors_only(monkeypatch):
    calls = []

    def fake_st(name, **kwargs):
        calls.append((name, kwargs))
        return GOOD                    # a correct bge pipeline, so no second (download) call

    monkeypatch.setattr(embed, "SentenceTransformer", fake_st)
    embed._model.cache_clear()
    try:
        embed._model()
    finally:
        embed._model.cache_clear()     # later tests load the real model again

    assert len(calls) == 1
    name, kwargs = calls[0]
    assert name == EMBEDDING_MODEL
    assert kwargs["revision"] == EMBEDDING_REVISION
    assert kwargs["local_files_only"] is True
    assert kwargs["model_kwargs"] == {"use_safetensors": True}
    assert "trust_remote_code" not in kwargs


def test_chunker_tokenizer_loads_the_pinned_revision_cache_first(monkeypatch):
    calls = []
    monkeypatch.setattr(chunk.AutoTokenizer, "from_pretrained", _recorder(calls))
    chunk._tokenizer.cache_clear()
    try:
        chunk._tokenizer()
    finally:
        chunk._tokenizer.cache_clear()

    name, kwargs = calls[0]
    assert name == EMBEDDING_MODEL
    assert kwargs["revision"] == EMBEDDING_REVISION
    assert kwargs["local_files_only"] is True
    assert "trust_remote_code" not in kwargs


# --- Review fixes: a wrongly built bge is caught; load_pinned says why it downloads -------------------------
# sentence_transformers turns a missing modules.json in local-only mode into "build a default model" (mean pooling,
# no Normalize) without an error. bge must be CLS pooling + Normalize, or new vectors silently stop matching the
# stored ones and search gets worse with nothing in the log.

import logging  # noqa: E402

from sentence_transformers.sentence_transformer.modules import Normalize, Pooling, Transformer  # noqa: E402


class FakePipeline(list):
    """Stands in for a SentenceTransformer: a list of its modules."""


def _module(cls, **attrs):
    m = object.__new__(cls)          # a bare instance: enough for isinstance() and attribute checks
    for k, v in attrs.items():
        setattr(m, k, v)
    return m


GOOD = FakePipeline([_module(Transformer), _module(Pooling, pooling_mode="cls"), _module(Normalize)])
DEFAULT = FakePipeline([_module(Transformer), _module(Pooling, pooling_mode="mean")])   # what a partial cache builds


def test_the_real_bge_pipeline_passes_the_check():
    assert embed.is_bge_pipeline(GOOD)
    assert not embed.is_bge_pipeline(DEFAULT)
    assert not embed.is_bge_pipeline(FakePipeline([_module(Transformer), _module(Pooling, pooling_mode="cls")]))


def test_a_wrong_pipeline_from_the_cache_is_replaced_by_a_download(monkeypatch, caplog):
    calls = []

    def fake_st(name, **kwargs):
        calls.append(kwargs.get("local_files_only", False))
        return DEFAULT if kwargs.get("local_files_only") else GOOD

    monkeypatch.setattr(embed, "SentenceTransformer", fake_st)
    embed._model.cache_clear()
    try:
        with caplog.at_level(logging.WARNING):
            assert embed._model() is GOOD
    finally:
        embed._model.cache_clear()
    assert calls == [True, False]                    # cache first, then the pinned download
    assert "incomplete" in caplog.text


def test_a_wrong_pipeline_even_after_download_is_an_error(monkeypatch):
    monkeypatch.setattr(embed, "SentenceTransformer", lambda name, **kwargs: DEFAULT)
    embed._model.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="CLS"):
            embed._model()
    finally:
        embed._model.cache_clear()


def test_load_pinned_says_why_it_falls_back_to_a_download(caplog):
    def loader(name, **kwargs):
        if kwargs.get("local_files_only"):
            raise PermissionError("cannot read the cached file")    # not a plain miss: worth seeing in the log
        return "downloaded"

    with caplog.at_level(logging.WARNING):
        assert load_pinned(loader, "org/model", revision="c" * 40) == "downloaded"
    assert "org/model" in caplog.text and "PermissionError" in caplog.text
