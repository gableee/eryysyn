import logging
import uuid

from app.core.storage import BUCKET, supabase
from app.db.session import pool
from app.rag import injection   # the MODULE: tests swap injection.scan (or the threshold) for a fake
from app.rag.chunk import chunk_pages
from app.rag.embed import embed_passages
from app.rag.extract import extract_pages
from app.rag.models import EMBEDDING_MODEL

log = logging.getLogger(__name__)


def _vector_literal(vector: list[float]) -> str:
    """pgvector accepts text like '[0.1,0.2,...]' and we cast it with ::vector in SQL."""
    return "[" + ",".join(f"{x:.8f}" for x in vector) + "]"


# The five chunks.injection_* columns of a chunk that was NOT scanned (the detector failed): flag null, never "clean".
NOT_SCANNED = (None, None, None, None, None)


class BadDetectorOutput(ValueError):
    """The detector broke its contract. Its message never holds chunk text (lengths and indexes only)."""


def _check_flags(texts: list[str], flags: list) -> None:
    """Refuse output the database would reject (or the Reader could not use): a detector bug must give
    "not scanned", never a failed upload, and never a database error whose message carries the chunk text."""
    if len(flags) != len(texts):
        raise BadDetectorOutput(f"{len(flags)} results for {len(texts)} chunks")
    for i, (text, f) in enumerate(zip(texts, flags)):
        if f is None:
            continue
        if not (isinstance(f.start, int) and isinstance(f.end, int) and 0 <= f.start < f.end <= len(text)):
            raise BadDetectorOutput(f"chunk {i}: span outside the text")
        if f.score is not None and not 0.0 <= f.score <= 1.0:      # NaN fails this too
            raise BadDetectorOutput(f"chunk {i}: score outside 0..1")


def detect_injections(texts: list[str]) -> list[tuple]:
    """Scan every chunk text once (CPU) and return, per chunk, its migration-006 columns:
    (injection_flag, injection_score, injection_rule, injection_start, injection_end).

    Flagged: (True, score or None, rule or None, start, end) with the span to mark (the rule match, else the
    highest-scoring sentence). Not flagged: (False, None, None, None, None). Never raises: if the detector
    fails, every chunk is NOT_SCANNED and only the error type is logged (never chunk text).
    """
    try:
        flags = injection.scan(texts, injection.INJECTION_THRESHOLD, injection.INJECTION_USE_RULES)
        flags = injection.locate_spans(texts, flags)
        _check_flags(texts, flags)
    except Exception as exc:
        log.warning("Injection scan failed (%s); %d chunks stored as not scanned", type(exc).__name__, len(texts))
        return [NOT_SCANNED] * len(texts)
    return [
        (True, f.score, f.rule, f.start, f.end) if f is not None else (False, None, None, None, None)
        for f in flags
    ]


def index_document(document_id: uuid.UUID, workspace_id: uuid.UUID, pdf_bytes: bytes) -> None:
    """extract -> chunk -> embed + scan for injected instructions -> store. All or nothing: any error
    leaves no chunks behind (a failed scan is not an error: the chunks are stored as not scanned).

    Raises on failure. Callers decide what to do (the upload endpoint marks the document 'failed').
    """
    pages = extract_pages(pdf_bytes)
    chunks = chunk_pages(pages)
    if not chunks:
        raise ValueError("No extractable text (scanned PDF? OCR is not supported yet)")

    # The slow parts run BEFORE we open a transaction, so we don't hold a DB connection while embedding
    # or scanning. The scan never fails the upload: on a detector failure the chunks are stored not scanned.
    texts = [c.text for c in chunks]
    vectors = embed_passages(texts)
    marks = detect_injections(texts)

    rows = [
        (
            document_id,
            workspace_id,
            c.page,
            c.chunk_index,
            c.text,
            _vector_literal(v),
            EMBEDDING_MODEL,
            *mark,
        )
        for c, v, mark in zip(chunks, vectors, marks, strict=True)
    ]

    # One transaction: it commits only if every statement succeeds, otherwise it rolls back.
    with pool.connection() as conn:
        conn.execute("delete from chunks where document_id = %s", (document_id,))  # re-index = replace
        with conn.cursor() as cur:
            cur.executemany(
                "insert into chunks "
                "(document_id, workspace_id, page, chunk_index, text, embedding, embedding_model, "
                " injection_flag, injection_score, injection_rule, injection_start, injection_end) "
                "values (%s, %s, %s, %s, %s, %s::vector, %s, %s, %s, %s, %s, %s)",
                rows,
            )
        conn.execute("update documents set status = 'indexed' where id = %s", (document_id,))


def index_from_storage(document_id: uuid.UUID, workspace_id: uuid.UUID, storage_path: str) -> str:
    """Download the original, index it, and return the final status ('indexed' or 'failed')."""
    try:
        pdf_bytes = supabase.storage.from_(BUCKET).download(storage_path)
        index_document(document_id, workspace_id, pdf_bytes)
        return "indexed"
    except Exception as exc:
        # The error type only, never the message: a database error can quote the failing row (the chunk text,
        # "Failing row contains ..."), and the log must never hold document text.
        log.error("indexing failed for document %s (%s)", document_id, type(exc).__name__)
        with pool.connection() as conn:
            conn.execute("update documents set status = 'failed' where id = %s", (document_id,))
        return "failed"
