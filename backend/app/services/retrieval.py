import uuid
from dataclasses import dataclass

from app.db.session import pool
from app.rag.embed import embed_query
from app.rag.models import EMBEDDING_MODEL
from app.services.indexing import _vector_literal

DEFAULT_K = 5


@dataclass(frozen=True)
class SearchHit:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    filename: str
    page: int
    text: str | None   # None only in search_for_answer's left_out: those passages are never read, only named
    score: float  # cosine similarity: higher = closer. Compare ranks and gaps, not the raw number.
    # The chunk was flagged at upload (looks like instructions to an AI). False when clean OR not scanned:
    # "not scanned" gives no warning (and is never called clean to the student).
    flagged: bool = False


def search_chunks(workspace_id: uuid.UUID, question: str, k: int = DEFAULT_K) -> list[SearchHit]:
    """Return the k chunks closest to the question, from ONE workspace only.

    The caller must already have verified that the user owns workspace_id.
    """
    query_vector = _vector_literal(embed_query(question))

    with pool.connection() as conn:
        # With a WHERE filter, HNSW could return fewer than k rows. This lets it keep
        # scanning until it has k matches that pass the filter (pgvector >= 0.8).
        conn.execute("set local hnsw.iterative_scan = strict_order")
        rows = conn.execute(
            "select c.id, c.document_id, d.filename, c.page, c.text, "
            "       1 - (c.embedding <=> %s::vector) as score, "
            "       coalesce(c.injection_flag, false) as flagged "
            "from chunks c join documents d on d.id = c.document_id "
            "where c.workspace_id = %s "          # the ownership wall: always present
            "  and c.embedding_model = %s "       # never compare vectors from different models
            "order by c.embedding <=> %s::vector "
            "limit %s",
            (query_vector, workspace_id, EMBEDDING_MODEL, query_vector, k),
        ).fetchall()

    return [SearchHit(*row) for row in rows]


def search_for_answer(
    workspace_id: uuid.UUID, question: str, k: int = DEFAULT_K,
) -> tuple[list[SearchHit], list[SearchHit]]:
    """What an answer may use (decision 13): (hits, left_out), both best first.

    hits     = up to k chunks closest to the question that are NOT flagged (not-scanned chunks count as
               not flagged, as before). A flagged chunk is never sent to the model; the next unflagged one
               fills its place, so the model still sees k passages when the workspace has that many.
    left_out = the flagged chunks that ranked above the k-th hit: the ones the answer passed over. A flagged
               chunk ranked below it would not have been used anyway, so it gets no note; neither does one
               whose score ties with the k-th hit's exactly (strict ">"). With fewer than k hits the whole
               workspace was passed over, so every flagged chunk counts. Listed as the chat's notes need them
               (chat.left_out_notes): the best chunk per (file, page), at most DEFAULT_K pages, text None.

    Ranked list (U = unflagged, F = flagged), k = 2:   F1 U1 F2 U2 F3 U3   ->   hits [U1, U2], left_out [F1, F2]

    The caller must already have verified that the user owns workspace_id.
    """
    query_vector = _vector_literal(embed_query(question))
    select = (
        "select c.id, c.document_id, d.filename, c.page, c.text, "
        "       1 - (c.embedding <=> %s::vector) as score, "
        "       coalesce(c.injection_flag, false) as flagged "
        "from chunks c join documents d on d.id = c.document_id "
        "where c.workspace_id = %s "          # the ownership wall: always present
        "  and c.embedding_model = %s "       # never compare vectors from different models
    )
    with pool.connection() as conn:
        conn.execute("set local hnsw.iterative_scan = strict_order")   # see search_chunks
        # "is not true": false AND null (not scanned) are used, as before.
        rows = conn.execute(
            select + "and c.injection_flag is not true order by c.embedding <=> %s::vector limit %s",
            (query_vector, workspace_id, EMBEDDING_MODEL, query_vector, k),
        ).fetchall()
        hits = [SearchHit(*row) for row in rows]
        # Flagged chunks that score higher than the k-th hit (the same expression as "score", so the comparison
        # is exact). Fewer than k hits: no bound, every flagged chunk was passed over.
        # Only what the notes need, so no chunk text. The notes (chat.left_out_notes) keep the best-ranked chunk
        # per (file, page) and at most DEFAULT_K of them, best first. The query does the same: DISTINCT ON keeps
        # each page's closest chunk, then the outer ORDER BY ... LIMIT DEFAULT_K keeps the closest pages. A row
        # LIMIT alone would NOT be safe: one page can hold any number of flagged chunks, so "LIMIT n" rows could
        # cut a page the notes would show. Per page, the limit equals the notes' own cap, so it cannot change them.
        # The inner query has no LIMIT, so the planner most likely skips the HNSW index and reads the workspace's
        # chunks through the workspace_id index, checking the flag on each: exact, but the cost grows with the
        # workspace's size. A few ms at today's scale; not checked with EXPLAIN. If it ever matters: a partial
        # index on chunks (workspace_id) where injection_flag (a migration).
        bound, params = "", [query_vector, workspace_id, EMBEDDING_MODEL]
        if hits and len(hits) >= k:
            bound = "and 1 - (c.embedding <=> %s::vector) > %s "
            params += [query_vector, hits[-1].score]
        rows = conn.execute(
            "select id, document_id, filename, page, null, score, true from ("
            "  select distinct on (d.filename, c.page) c.id, c.document_id, d.filename, c.page, "
            "         1 - (c.embedding <=> %s::vector) as score, c.embedding <=> %s::vector as distance "
            "  from chunks c join documents d on d.id = c.document_id "
            "  where c.workspace_id = %s "          # the ownership wall: always present
            "    and c.embedding_model = %s "
            "    and c.injection_flag " + bound +
            "  order by d.filename, c.page, distance"
            ") best order by distance limit %s",
            (query_vector, *params, DEFAULT_K),
        ).fetchall()
    return hits, [SearchHit(*row) for row in rows]
