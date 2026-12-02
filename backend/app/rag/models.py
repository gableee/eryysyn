import logging
import re
from collections.abc import Callable
from typing import TypeVar

from huggingface_hub import constants as hf_constants
from transformers import AutoTokenizer

T = TypeVar("T")
log = logging.getLogger(__name__)

# One place for the embedding model. Chunker (tokenizer) and embedder must agree.
EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"

# Pinned to one commit, like the claim checkers (app/rag/check.py): a new commit on Hugging Face
# must never change search results or what we load without a change here. This is the snapshot
# every stored embedding was made with (2024-02-22). No remote code; weights from model.safetensors.
EMBEDDING_REVISION = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"

_COMMIT = re.compile(r"[0-9a-f]{40}")


def load_pinned(load: Callable[..., T], repo: str, *args, revision: str | None = None, **kwargs) -> T:
    """Load a Hugging Face model or file at a pinned commit, from the local cache first.

    Even with a pinned commit, transformers asks huggingface.co about it on every load: with the
    network unreachable, the bge tokenizer hung for 2 min 5 s (measured 2026-11-29). So: try the cache
    (no network at all); only on a cache miss (a fresh machine) download the same pinned commit.
    `revision` must be a full 40-hex commit, so a branch name like "main" can never slip in.
    """
    if revision is None or not _COMMIT.fullmatch(revision):
        raise ValueError(f"{repo}: revision must be a full 40-hex commit, got {revision!r}")
    try:
        return load(repo, *args, revision=revision, local_files_only=True, **kwargs)
    except OSError as exc:
        # Usually "not in the cache" (huggingface_hub's LocalEntryNotFoundError is an OSError; transformers reports
        # it as a plain OSError, so a narrower catch would break the normal first download). But an unreadable or
        # corrupt cached file is an OSError too: say which, so a slow or failing download is not a mystery.
        log.warning("%s: not loaded from the local cache (%s); downloading the pinned commit", repo, type(exc).__name__)
        return load(repo, *args, revision=revision, **kwargs)


# --- Tokenizers: pinned, cache first, and never silently empty ------------------------------------------------------
# transformers 5.22.2, measured 2026-12-01/02: with config.json in the cache but no tokenizer files (a model-only or
# AutoConfig-only load first, an interrupted download, a partial `hf download`), a cache-only AutoTokenizer load does
# NOT raise. It builds an empty tokenizer (5-104 entries) that turns every word into [UNK], or into nothing at all
# (RoBERTa). Seen for every pinned repo: bge (chunk sizes ~1.6x off), the four claim checkers (the same score for every
# claim) and the injection classifier (every injection scored ~0.00). No error anywhere, so we check the result.

class IncompleteTokenizerCache(OSError):
    """The cached tokenizer is empty: its files are missing. An OSError, so load_pinned falls back to a download."""


_PROBE = "the cell divides"  # plain words every real vocabulary knows
_MIN_VOCAB = 1000  # empty builds have 5-104 entries; the real ones 30k-250k


def is_real_tokenizer(tokenizer) -> bool:
    """A real vocabulary: big enough, and the probe words come out as known ids (none of them UNK)."""
    ids = tokenizer(_PROBE, add_special_tokens=False)["input_ids"]
    unk = tokenizer.unk_token_id
    return len(tokenizer) >= _MIN_VOCAB and bool(ids) and (unk is None or unk not in ids)


def _checked_auto_tokenizer(repo: str, **kwargs):
    cache_only = bool(kwargs.get("local_files_only"))
    try:
        tokenizer = AutoTokenizer.from_pretrained(repo, **kwargs)
    except ValueError as exc:
        # A cache with spm.model but no tokenizer.json raises ValueError ("tiktoken is required ..."), not OSError.
        # From the cache only, that is an incomplete cache too: let load_pinned try the download.
        if cache_only:
            missing = f"{repo}: tokenizer files incomplete in the cache ({type(exc).__name__})"
            raise IncompleteTokenizerCache(missing) from exc
        raise
    if is_real_tokenizer(tokenizer):
        return tokenizer
    if cache_only:
        raise IncompleteTokenizerCache(f"{repo}: tokenizer files missing from the cache")
    if hf_constants.is_offline_mode():
        raise RuntimeError(f"{repo}: tokenizer files missing from the cache and offline mode (HF_HUB_OFFLINE) is on; "
                           "refusing an empty tokenizer")
    raise RuntimeError(f"{repo}: tokenizer is still empty after downloading the pinned commit; refusing to use it")


def load_pinned_tokenizer(repo: str, *, revision: str | None, **kwargs):
    """AutoTokenizer at a pinned commit, cache first (load_pinned), refusing an empty tokenizer (see above)."""
    return load_pinned(_checked_auto_tokenizer, repo, revision=revision, **kwargs)
