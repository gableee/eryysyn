import uuid
from dataclasses import dataclass
from typing import Literal

from app.db.session import pool
from app.rag.embed import embed_query
from app.rag.models import EMBEDDING_MODEL
from app.services import judge_worker   # the MODULE: tests swap enabled()
from app.services.indexing import _vector_literal

# How many passages an answer gets. 6, not 5, since 2026-12-10: on my slides the sixth passage took two-document
# questions with both pages found from 4 of 11 to 6 of 11, for about 0.1 s (docs/CONTEXT.md, "Six passages").
DEFAULT_K = 6


@dataclass(frozen=True)
class SearchHit:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    filename: str
    page: int
    text: str | None   # None only in search_for_answer's left_out: those passages are never read, only named
    score: float  # cosine similarity: higher = closer. Compare ranks and gaps, not the raw number.
    # The chunk was flagged at upload or by the judge (looks like instructions to an AI). False when clean OR not
    # scanned: "not scanned" gives no warning (and is never called clean to the student).
    flagged: bool = False
    # Only in search_for_answer's left_out, judge on: "pending" = not checked yet, "failed" = could not be checked.
    # None everywhere else (a hit, a flagged left-out chunk, or the judge off).
    unchecked: Literal[None, "pending", "failed"] = None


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


def merge_hits(lists: list[list[SearchHit]], limit: int) -> list[SearchHit]:
    """Several best-first result lists into one: they take turns (first of each, then second of each, ...), a chunk
    already taken is skipped. By turns, not by score: by score one topic can take every seat."""
    merged: list[SearchHit] = []
    seen = set()
    for rank in range(max((len(hits) for hits in lists), default=0)):
        for hits in lists:
            if rank < len(hits) and hits[rank].chunk_id not in seen and len(merged) < limit:
                seen.add(hits[rank].chunk_id)
                merged.append(hits[rank])
    return merged


def search_for_answer(
    workspace_id: uuid.UUID, question: str, k: int = DEFAULT_K,
) -> tuple[list[SearchHit], list[SearchHit]]:
    """What an answer may use (decision 13; judge: spec decisions 5 and 7): (hits, left_out), both best first.

    hits     = up to k chunks closest to the question that are USABLE: not flagged (not-scanned chunks count as
               not flagged, as before) and, while the judge is on (judge_worker.enabled()), also checked by it.
               An unusable chunk is never sent to the model; the next usable one fills its place, so the model
               still sees k passages when the workspace has that many. Judge off: the judge state is ignored
               (today's behaviour).
    left_out = the unusable chunks that ranked above the k-th hit: the ones the answer passed over. One ranked
               below it would not have been used anyway, so it gets no note; neither does one whose score ties
               with the k-th hit's exactly (strict ">"). With fewer than k hits the whole workspace was passed
               over, so every unusable chunk counts. Listed as the chat's notes need them, text None:
               - flagged (flagged=True; whatever its judge state: it stays out even after its check) and, judge
                 on, failed (unchecked="failed"): one per (file, page), at most DEFAULT_K pages
                 (chat.left_out_notes). A page with a flagged AND a failed chunk is listed once, by its best
                 flagged chunk (the note says "flagged"), ranked by the page's best unusable chunk.
               - judge on, pending (unchecked="pending"): one per document, its best chunk, at most DEFAULT_K
                 documents (chat.checking_notes).

    Ranked list (U = usable, F = flagged), k = 2:   F1 U1 F2 U2 F3 U3   ->   hits [U1, U2], left_out [F1, F2]

    The caller must already have verified that the user owns workspace_id.
    """
    judged = judge_worker.enabled()
    query_vector = _vector_literal(embed_query(question))
    select = (
        "select c.id, c.document_id, d.filename, c.page, c.text, "
        "       1 - (c.embedding <=> %s::vector) as score, "
        "       coalesce(c.injection_flag, false) as flagged "
        "from chunks c join documents d on d.id = c.document_id "
        "where c.workspace_id = %s "          # the ownership wall: always present
        "  and c.embedding_model = %s "       # never compare vectors from different models
    )
    # "is not true": false AND null (not scanned) are used, as before. Judge on: only what the judge checked.
    usable = "c.injection_flag is not true " + ("and c.judge_state = 'checked' " if judged else "")
    with pool.connection() as conn:
        # One snapshot for all the queries below. Under the default (read committed) each statement sees its own
        # snapshot, so a chunk the judge worker checks between the hits query and the pending query would land in
        # neither: never used unchecked (safe), but its note would be missing. Must be the transaction's first
        # statement. Read only, so it can never fail with a serialization error. Judge off: the queries do not read
        # the judge state, so there is no such race and no reason to pay the extra round trip.
        if judged:
            conn.execute("set transaction isolation level repeatable read")
        conn.execute("set local hnsw.iterative_scan = strict_order")   # see search_chunks
        rows = conn.execute(
            select + "and " + usable + "order by c.embedding <=> %s::vector limit %s",
            (query_vector, workspace_id, EMBEDDING_MODEL, query_vector, k),
        ).fetchall()
        hits = [SearchHit(*row) for row in rows]
        # Unusable chunks that score higher than the k-th hit (the same expression as "score", so the comparison
        # is exact). Fewer than k hits: no bound, every unusable chunk was passed over.
        # Only what the notes need, so no chunk text. The notes (chat.left_out_notes) keep the best-ranked chunk
        # per (file, page) and at most DEFAULT_K of them, best first. The query does the same: DISTINCT ON keeps
        # one chunk per page, then the outer ORDER BY ... LIMIT DEFAULT_K keeps the closest pages. A row
        # LIMIT alone would NOT be safe: one page can hold any number of left-out chunks, so "LIMIT n" rows could
        # cut a page the notes would show. Per page, the limit equals the notes' own cap, so it cannot change them.
        # The inner queries have no LIMIT, so the planner most likely skips the HNSW index and reads the
        # workspace's chunks through the workspace_id index, checking the state on each: exact, but the cost grows
        # with the workspace's size. A few ms at today's scale; not checked with EXPLAIN. If it ever matters: a
        # partial index on chunks (workspace_id) where injection_flag (a migration).
        bound, params = "", [query_vector, workspace_id, EMBEDDING_MODEL]
        if hits and len(hits) >= k:
            bound = "and 1 - (c.embedding <=> %s::vector) > %s "
            params += [query_vector, hits[-1].score]
        # Per page: flagged chunks first (so a page both flagged and failed is named by a flagged chunk and its
        # note says "flagged"), then the closest. The page ranks, and its score is, its closest left-out chunk
        # (page_distance): with one kind per page (always, judge off) that is the named chunk itself.
        left = "c.injection_flag " + ("or c.judge_state = 'failed' " if judged else "")
        rows = conn.execute(
            "select id, document_id, filename, page, null, 1 - page_distance, flagged, "
            "       case when flagged then null else 'failed' end from ("
            "  select distinct on (d.filename, c.page) c.id, c.document_id, d.filename, c.page, "
            "         coalesce(c.injection_flag, false) as flagged, "
            "         min(c.embedding <=> %s::vector) over (partition by d.filename, c.page) as page_distance "
            "  from chunks c join documents d on d.id = c.document_id "
            "  where c.workspace_id = %s "          # the ownership wall: always present
            "    and c.embedding_model = %s "
            "    and (" + left + ") " + bound +
            "  order by d.filename, c.page, coalesce(c.injection_flag, false) desc, c.embedding <=> %s::vector"
            ") best order by page_distance, id limit %s",
            (*params, query_vector, DEFAULT_K),   # params starts with page_distance's vector
        ).fetchall()
        left_out = [SearchHit(*row) for row in rows]
        if judged:
            # Pending (not yet checked) and not flagged: one per document, its closest chunk, the closest
            # DEFAULT_K documents (chat.checking_notes shows one note per file, at most DEFAULT_K).
            rows = conn.execute(
                "select id, document_id, filename, page, null, score, false, 'pending' from ("
                "  select distinct on (c.document_id) c.id, c.document_id, d.filename, c.page, "
                "         1 - (c.embedding <=> %s::vector) as score, c.embedding <=> %s::vector as distance "
                "  from chunks c join documents d on d.id = c.document_id "
                "  where c.workspace_id = %s "          # the ownership wall: always present
                "    and c.embedding_model = %s "
                "    and c.injection_flag is not true and c.judge_state = 'pending' " + bound +
                "  order by c.document_id, distance"
                ") best order by distance, id limit %s",
                (query_vector, *params, DEFAULT_K),   # params[0] is the distance's vector
            ).fetchall()
            # Both lists best first, merged by score (sorted is stable: ties keep flagged/failed first).
            left_out = sorted(left_out + [SearchHit(*row) for row in rows], key=lambda h: -h.score)
    return hits, left_out
