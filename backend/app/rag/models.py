import logging
import re
from collections.abc import Callable
from typing import TypeVar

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
