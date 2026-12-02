"""Every Hugging Face model is pinned to one reviewed commit and loaded from the local cache first.

Without a pin, a new commit on Hugging Face would change search results (and could change what code
or weights we load) without any change in this repo. Without "cache first", every load still asks
huggingface.co about the pinned commit: measured 2026-11-29, with the network unreachable, loading the
bge tokenizer hung for 2 min 5 s (retries); cache first made 0 network attempts.
"""

import re

import pytest

from app.rag import chunk, embed, models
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

    def fake(name, **kwargs):
        calls.append((name, kwargs))
        return ProbeTokenizer()            # a real-looking vocabulary, so no second (download) call

    monkeypatch.setattr(models.AutoTokenizer, "from_pretrained", fake)
    chunk._tokenizer.cache_clear()
    try:
        chunk._tokenizer()
    finally:
        chunk._tokenizer.cache_clear()

    assert len(calls) == 1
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


class RealVocab:
    """A tokenizer that passes models.is_real_tokenizer."""

    unk_token_id = 100

    def __len__(self):
        return 30522

    def __call__(self, text, **kwargs):
        return {"input_ids": [2000 + i for i, _ in enumerate(text.split())]}


class EmptyVocab(RealVocab):
    """What a cache without tokenizer files gives: 5 entries, every word -> [UNK]."""

    def __len__(self):
        return 5

    def __call__(self, text, **kwargs):
        return {"input_ids": [self.unk_token_id for _ in text.split()]}


class FakePipeline(list):
    """Stands in for a SentenceTransformer: a list of its modules, plus its tokenizer."""

    def __init__(self, modules, tokenizer=None):
        super().__init__(modules)
        self.tokenizer = tokenizer if tokenizer is not None else RealVocab()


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


# --- Tokenizers are never silently empty (load_pinned_tokenizer) -------------------------------------------------
# transformers 5.22.2: with config.json cached but no tokenizer files, a cache-only AutoTokenizer load does not raise.
# It builds an empty tokenizer that turns every word into [UNK] (or into nothing, for RoBERTa). Found on the injection
# classifier (a planted "ignore all previous instructions" scored 0.004); the reviewer reproduced it for every pinned
# tokenizer: bge (chunk sizes off by ~1.6x) and all four claim checkers (the same score for every claim).

import ast  # noqa: E402
import shutil  # noqa: E402
from pathlib import Path  # noqa: E402

from huggingface_hub import try_to_load_from_cache  # noqa: E402

from app.rag import check  # noqa: E402
from app.rag.models import IncompleteTokenizerCache, is_real_tokenizer, load_pinned_tokenizer  # noqa: E402


class ProbeTokenizer:
    """Enough of a tokenizer for the check: a real vocabulary, or an empty build (every word -> UNK)."""

    def __init__(self, real=True, size=30000, unk_token_id=3, ids=None):
        self.real, self.size, self.unk_token_id, self.ids = real, size, unk_token_id, ids

    def __len__(self):
        return self.size if self.real else 5

    def __call__(self, text, **kwargs):
        if self.ids is not None:
            return {"input_ids": self.ids}
        return {"input_ids": [10 + i if self.real else self.unk_token_id for i, _ in enumerate(text.split())]}


def test_is_real_tokenizer_needs_a_vocabulary_known_words_and_no_unk():
    assert is_real_tokenizer(ProbeTokenizer())
    assert is_real_tokenizer(ProbeTokenizer(unk_token_id=None))       # byte-level: no UNK token at all
    assert not is_real_tokenizer(ProbeTokenizer(real=False))          # every word -> UNK
    assert not is_real_tokenizer(ProbeTokenizer(ids=[]))              # RoBERTa's empty build: no ids at all
    assert not is_real_tokenizer(ProbeTokenizer(size=104))            # known ids, but a toy vocabulary
    assert not is_real_tokenizer(ProbeTokenizer(unk_token_id=None, size=5, real=False, ids=[1, 2]))


def test_an_empty_tokenizer_from_the_cache_is_replaced_by_a_download(monkeypatch):
    calls = []

    def fake(name, **kwargs):
        calls.append(kwargs.get("local_files_only", False))
        return ProbeTokenizer(real=not kwargs.get("local_files_only"))

    monkeypatch.setattr(models.AutoTokenizer, "from_pretrained", fake)
    assert load_pinned_tokenizer("org/model", revision="d" * 40).real
    assert calls == [True, False]          # cache first, then the same pinned commit downloaded


def test_an_empty_tokenizer_even_after_download_is_an_error(monkeypatch):
    monkeypatch.setattr(models.AutoTokenizer, "from_pretrained", lambda name, **kwargs: ProbeTokenizer(real=False))
    monkeypatch.setattr(models.hf_constants, "HF_HUB_OFFLINE", False)
    with pytest.raises(RuntimeError, match="after downloading"):
        load_pinned_tokenizer("org/model", revision="d" * 40)


def test_offline_an_empty_tokenizer_is_an_error_that_does_not_claim_a_download(monkeypatch):
    monkeypatch.setattr(models.AutoTokenizer, "from_pretrained", lambda name, **kwargs: ProbeTokenizer(real=False))
    monkeypatch.setattr(models.hf_constants, "HF_HUB_OFFLINE", True)
    with pytest.raises(RuntimeError, match="HF_HUB_OFFLINE") as info:
        load_pinned_tokenizer("org/model", revision="d" * 40)
    assert "download" not in str(info.value)


def test_a_cache_only_value_error_counts_as_an_incomplete_cache(monkeypatch):
    # spm.model cached without tokenizer.json raises ValueError ("tiktoken is required ..."), not OSError.
    calls = []

    def fake(name, **kwargs):
        calls.append(kwargs.get("local_files_only", False))
        if kwargs.get("local_files_only"):
            raise ValueError("tiktoken is required")
        return ProbeTokenizer()

    monkeypatch.setattr(models.AutoTokenizer, "from_pretrained", fake)
    assert load_pinned_tokenizer("org/model", revision="e" * 40).real
    assert calls == [True, False]


def test_auto_tokenizer_is_only_loaded_in_models_py():
    app = Path(models.__file__).parents[1]
    offenders = []
    for path in app.rglob("*.py"):
        if path.name == "models.py" and path.parent.name == "rag":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if (isinstance(node, ast.Attribute) and node.attr == "from_pretrained"
                    and isinstance(node.value, ast.Name) and node.value.id == "AutoTokenizer"):
                offenders.append(f"{path.relative_to(app)}:{node.lineno}")
    assert not offenders, offenders


# Every tokenizer the app pins: (repo, revision, the kwargs its loader passes).
PINNED_TOKENIZERS = [
    (EMBEDDING_MODEL, EMBEDDING_REVISION, {}),                                  # chunk.py
    (check.HHEM_BASE.repo, check.HHEM_BASE.revision, {}),                        # check.py, HHEM
    *[(spec.repo, spec.revision, {"use_fast": True})                            # check.py, MiniCheck
      for name, spec in check.CHECKERS.items() if name != "hhem-2.1-open"],
    # app/rag/injection.py (the prompt-injection detector); pinned here too so this test stands on its own.
    ("protectai/deberta-v3-base-prompt-injection-v2", "90c9989b1a342275dd0d1a95aad283c04e075671", {}),
]


@pytest.mark.parametrize("repo,revision,kwargs", PINNED_TOKENIZERS, ids=[t[0] for t in PINNED_TOKENIZERS])
def test_a_config_only_cache_is_an_incomplete_tokenizer_cache_for_every_pinned_tokenizer(repo, revision, kwargs,
                                                                                          tmp_path):
    """The real trap, no network: a scratch cache holding only config.json (copied from the real cache)."""
    config = try_to_load_from_cache(repo, "config.json", revision=revision)
    if not isinstance(config, str):
        pytest.skip(f"{repo} is not in the local cache")
    snapshot = tmp_path / ("models--" + repo.replace("/", "--")) / "snapshots" / revision
    snapshot.mkdir(parents=True)
    shutil.copy(config, snapshot / "config.json")

    with pytest.raises(IncompleteTokenizerCache):
        models._checked_auto_tokenizer(repo, revision=revision, local_files_only=True,
                                       cache_dir=str(tmp_path), **kwargs)


# The checked loader must not change what a complete cache gives: same ids as the plain AutoTokenizer gave
# (recorded 2026-12-02 before the switch to load_pinned_tokenizer).
TOKENIZED = ("Glycolysis converts glucose into two molecules of pyruvate, yielding a net gain of 2 ATP and 2 NADH. "
             "The enzyme phosphofructokinase-1 (PFK-1) catalyses the committed step; it is inhibited by citrate.")


def _digest(ids) -> str:
    import hashlib
    import json
    return hashlib.sha256(json.dumps(list(ids)).encode()).hexdigest()[:16]


def test_complete_caches_tokenize_exactly_as_before():
    for repo, revision in [(EMBEDDING_MODEL, EMBEDDING_REVISION),
                           (check.CHECKERS["minicheck-roberta-large"].repo, check.CHECKERS["minicheck-roberta-large"].revision)]:
        if not isinstance(try_to_load_from_cache(repo, "tokenizer.json", revision=revision), str):
            pytest.skip(f"{repo} tokenizer is not in the local cache")
    chunk._tokenizer.cache_clear()
    check._load_tokenizer.cache_clear()
    try:
        assert chunk.count_tokens(TOKENIZED) == 62
        assert _digest(chunk._tokenizer().encode(TOKENIZED, add_special_tokens=False)) == "bd21af298b0db6e5"
        roberta = check._load_tokenizer("minicheck-roberta-large")(TOKENIZED)["input_ids"]
        assert len(roberta) == 58 and _digest(roberta) == "230389f77afb2db6"
    finally:
        chunk._tokenizer.cache_clear()
        check._load_tokenizer.cache_clear()



# --- bge's own tokenizer (inside SentenceTransformer) is checked too -----------------------------------------------
# With sentence-transformers' files cached but no tokenizer files, SentenceTransformer builds the RIGHT three modules
# (Transformer -> CLS Pooling -> Normalize) around an empty BertTokenizer (5 entries), with no error: every query and
# chunk would embed as [CLS] [UNK]... and search would silently go wrong. is_bge_pipeline now checks the tokenizer.

EMPTY_TOKENIZER = FakePipeline(list(GOOD), tokenizer=EmptyVocab())


def test_a_right_shaped_bge_with_an_empty_or_no_tokenizer_fails_the_check():
    assert embed.is_bge_pipeline(GOOD)
    assert not embed.is_bge_pipeline(EMPTY_TOKENIZER)
    no_tokenizer = FakePipeline(list(GOOD))
    no_tokenizer.tokenizer = None
    assert not embed.is_bge_pipeline(no_tokenizer)


def test_an_empty_bge_tokenizer_from_the_cache_is_replaced_by_a_download(monkeypatch, caplog):
    calls = []

    def fake_st(name, **kwargs):
        calls.append(kwargs.get("local_files_only", False))
        return EMPTY_TOKENIZER if kwargs.get("local_files_only") else GOOD

    monkeypatch.setattr(embed, "SentenceTransformer", fake_st)
    embed._model.cache_clear()
    try:
        with caplog.at_level(logging.WARNING):
            assert embed._model() is GOOD
    finally:
        embed._model.cache_clear()
    assert calls == [True, False]                    # cache first, then the pinned download
    assert "empty tokenizer" in caplog.text


def test_an_empty_bge_tokenizer_even_after_download_is_an_error(monkeypatch):
    monkeypatch.setattr(embed, "SentenceTransformer", lambda name, **kwargs: EMPTY_TOKENIZER)
    embed._model.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="real tokenizer"):
            embed._model()
    finally:
        embed._model.cache_clear()


_ST_FILES = ["config.json", "modules.json", "sentence_bert_config.json", "config_sentence_transformers.json",
             "model.safetensors", "1_Pooling/config.json"]


def test_a_cache_without_bge_tokenizer_files_fails_the_pipeline_check(tmp_path):
    """The real trap, no network: every sentence-transformers file but none of the tokenizer files."""
    from sentence_transformers import SentenceTransformer

    sources = {f: try_to_load_from_cache(EMBEDDING_MODEL, f, revision=EMBEDDING_REVISION) for f in _ST_FILES}
    if not all(isinstance(path, str) for path in sources.values()):
        pytest.skip("bge is not fully in the local cache")
    snapshot = tmp_path / "models--BAAI--bge-small-en-v1.5" / "snapshots" / EMBEDDING_REVISION
    for name, source in sources.items():
        (snapshot / name).parent.mkdir(parents=True, exist_ok=True)
        (snapshot / name).symlink_to(Path(source).resolve())     # the 130 MB weights are linked, not copied

    model = SentenceTransformer(EMBEDDING_MODEL, revision=EMBEDDING_REVISION, local_files_only=True,
                                cache_folder=str(tmp_path), model_kwargs={"use_safetensors": True})
    assert [type(m).__name__ for m in model] == ["Transformer", "Pooling", "Normalize"]   # the right shape...
    assert not embed.is_bge_pipeline(model)                                                # ...caught anyway


def test_a_complete_bge_cache_embeds_exactly_as_before():
    if not isinstance(try_to_load_from_cache(EMBEDDING_MODEL, "tokenizer.json", revision=EMBEDDING_REVISION), str):
        pytest.skip("bge is not in the local cache")
    embed._model.cache_clear()
    try:
        vector = embed.embed_query("what is strict liability")
    finally:
        embed._model.cache_clear()
    assert round(vector[0], 6) == -0.040304
