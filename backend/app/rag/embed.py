import logging
from functools import lru_cache

from sentence_transformers import SentenceTransformer
from sentence_transformers.sentence_transformer.modules import Normalize, Pooling, Transformer

from app.rag.models import EMBEDDING_MODEL, EMBEDDING_REVISION, is_real_tokenizer, load_pinned

log = logging.getLogger(__name__)

# bge needs this prefix on QUESTIONS only (not on chunks). Skipping it silently lowers quality.
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

# safetensors only: the repo also ships pytorch_model.bin (a pickle file, which can run code).
_LOAD_KWARGS = {"revision": EMBEDDING_REVISION, "model_kwargs": {"use_safetensors": True}}


def is_bge_pipeline(model) -> bool:
    """bge is Transformer -> CLS pooling -> Normalize, with its real tokenizer. Any other build embeds differently
    from the stored vectors.

    The tokenizer check matters on its own: with sentence-transformers' files cached but no tokenizer files, the
    pipeline has the right three modules and an empty BertTokenizer (5 entries, every word -> [UNK]), with no error
    (measured 2026-12-02, sentence-transformers 6.2.0 / transformers 5.22.2).
    """
    modules = list(model)
    tokenizer = getattr(model, "tokenizer", None)
    return (len(modules) == 3
            and isinstance(modules[0], Transformer)
            and isinstance(modules[1], Pooling) and getattr(modules[1], "pooling_mode", None) == "cls"
            and isinstance(modules[2], Normalize)
            and tokenizer is not None and is_real_tokenizer(tokenizer))


@lru_cache(maxsize=1)
def _model() -> SentenceTransformer:
    # Loaded once, on first use. Uses the GPU if there is one, otherwise the CPU.
    model = load_pinned(SentenceTransformer, EMBEDDING_MODEL, **_LOAD_KWARGS)
    if is_bge_pipeline(model):
        return model
    # sentence_transformers turns a missing modules.json in local-only mode into "build a default model"
    # (mean pooling, no Normalize), and missing tokenizer files into an empty tokenizer, WITHOUT an error.
    # Either would make vectors that silently stop matching the stored ones, so: download the pinned
    # commit, and refuse to run if it is still wrong.
    log.warning("bge from the local cache is incomplete (not CLS pooling + Normalize, or an empty tokenizer); "
                "downloading the pinned commit")
    model = SentenceTransformer(EMBEDDING_MODEL, **_LOAD_KWARGS)
    if not is_bge_pipeline(model):
        raise RuntimeError("bge must be Transformer -> CLS pooling -> Normalize with a real tokenizer; "
                           "refusing a different build")
    return model


def embed_passages(texts: list[str]) -> list[list[float]]:
    """Embed chunk texts. Vectors are normalized, so cosine similarity = dot product."""
    vectors = _model().encode(texts, normalize_embeddings=True, batch_size=32)
    return vectors.tolist()


def embed_query(question: str) -> list[float]:
    """Embed a user question (with the bge query prefix)."""
    vector = _model().encode(QUERY_PREFIX + question, normalize_embeddings=True)
    return vector.tolist()
