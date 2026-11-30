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
    monkeypatch.setattr(embed, "SentenceTransformer", _recorder(calls))
    embed._model.cache_clear()
    try:
        embed._model()
    finally:
        embed._model.cache_clear()     # later tests load the real model again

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
