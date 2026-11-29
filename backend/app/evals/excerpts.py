"""Rebuild the exact passages behind saved eval answers, offline (no database, no Ollama).

A results file keeps, per question, what search returned: [filename, page, score] for each passage, in the
order the model saw them as [1], [2], ... It does not keep the passage texts (they come from the PDFs, which
are not committed). So we redo the search here, in memory, the same way the app does:

    set's PDFs -> extract_pages -> chunk_pages -> embed_passages     (what indexing stores)
    question   -> embed_query (bge query prefix)                       (what search sends)
    score      =  cosine = dot product of the normalized vectors       (what pgvector's <=> gives, as 1 - distance)
    top k by score, within the set's own documents only                (one workspace per set)

The chunker and the embedder changed between runs, so a rebuild can differ from what a run really showed. A
question is only kept when the offline top k gives back EVERY saved (filename, page, round(score, 3)), in
order. Anything else is skipped (and counted), never guessed.
"""

import json
import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from app.evals.sets import SETS, pdf_bytes
from app.rag.chunk import chunk_pages
from app.rag.embed import embed_passages, embed_query
from app.rag.extract import extract_pages

log = logging.getLogger(__name__)

RESULTS = Path(__file__).resolve().parents[2] / "evals" / "results"   # backend/evals/results


@dataclass(frozen=True)
class Hit:
    filename: str
    page: int
    text: str
    score: float


@dataclass(frozen=True)
class _Index:
    chunks: tuple[tuple[str, int, str], ...]   # (filename, page, text), one per stored chunk
    vectors: np.ndarray                        # one row per chunk, normalized


def _as_stored(vectors: list[list[float]]) -> np.ndarray:
    """What pgvector keeps: indexing writes each value with 8 decimals, pgvector stores float32."""
    return np.array([[float(f"{x:.8f}") for x in v] for v in vectors], dtype=np.float32)


@lru_cache(maxsize=None)
def _index(set_name: str) -> _Index:
    """Index one set in memory, exactly as services/indexing.index_document does (minus the database)."""
    chunks: list[tuple[str, int, str]] = []
    for doc in SETS[set_name]:
        for c in chunk_pages(extract_pages(pdf_bytes(doc))):
            chunks.append((doc.filename, c.page, c.text))
    return _Index(tuple(chunks), _as_stored(embed_passages([text for _, _, text in chunks])))


def top_k(set_name: str, question: str, k: int) -> list[Hit]:
    """The k chunks of the set closest to the question, best first (what search_chunks returns)."""
    index = _index(set_name)
    query = _as_stored([embed_query(question)])[0]
    scores = index.vectors @ query
    order = sorted(range(len(scores)), key=lambda i: -scores[i])[:k]   # stable: ties keep chunk order
    return [Hit(*index.chunks[i], float(scores[i])) for i in order]


def _rebuild(result_file: Path) -> tuple[dict[str, list[str]], list[str]]:
    """(question id -> passage texts in [n] order, ids skipped because the rebuild does not match)."""
    if "_followup-" in result_file.stem:
        return {}, []   # follow-ups searched a rewritten question that depends on a live model call
    rebuilt: dict[str, list[str]] = {}
    skipped: list[str] = []
    for r in json.loads(result_file.read_text())["results"]:
        saved = r.get("retrieved") or []
        if not saved:
            skipped.append(r["id"])
            continue
        hits = top_k(r["set"], r["q"], len(saved))
        if [[h.filename, h.page, round(h.score, 3)] for h in hits] == [list(s) for s in saved]:
            rebuilt[r["id"]] = [h.text for h in hits]
        else:
            skipped.append(r["id"])
    return rebuilt, skipped


def rebuild_passages(result_file: Path) -> dict[str, list[str]]:
    """Question id -> passage texts in [n] order, for every question whose saved search is reproduced exactly."""
    rebuilt, skipped = _rebuild(result_file)
    if skipped:
        log.info("%s: %d rebuilt, %d skipped (search not reproduced)", result_file.name, len(rebuilt), len(skipped))
    return rebuilt


def rebuild_report(result_files: list[Path]) -> dict[str, dict[str, list[str]]]:
    """Per results file: {"rebuilt": [ids], "skipped": [ids]} (for the record)."""
    report = {}
    for f in result_files:
        rebuilt, skipped = _rebuild(f)
        report[f.name] = {"rebuilt": sorted(rebuilt), "skipped": sorted(skipped)}
    return report
