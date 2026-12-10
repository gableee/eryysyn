"""Answer one question inside a chat: retrieve -> prompt -> model -> validate -> save.

Two parts:
  draft_answer()   = everything up to the validated answer. Saves nothing.
                     Also used by scripts/try_chat.py, so the debugging tool runs the SAME pipeline.
  answer_question() = draft_answer() + claim check + save in one transaction.
"""

import logging
import uuid
from dataclasses import dataclass, field
from typing import Literal

from psycopg.types.json import Jsonb

from app.core.config import settings
from app.db.session import pool
from app.llm import client as llm   # the MODULE, not the function: tests swap llm.generate for a fake
from app.rag.citations import ParsedAnswer, parse_answer
from app.rag.expand import build_expand_prompt, parse_expand
from app.rag.prompt import DATAMARK, DATAMARK_STRICT, REFUSAL, build_prompt, pick_marker, unmark
from app.rag import rewrite
from app.rag.rewrite import HISTORY_TURNS, History, build_rewrite_prompt, clean_rewrite
from app.rag.split import build_split_prompt, parse_split
from app.services import claim_check   # the MODULE: tests swap check_answer (or its model) for a fake
from app.services import judge_worker  # answering(): the background judge waits while the model writes
from app.services import progress      # the MODULE: tests swap estimate() for a fake
from app.services.claim_check import AnswerCheck
from app.services.retrieval import DEFAULT_K, SearchHit, merge_hits, search_for_answer

log = logging.getLogger(__name__)


class ConversationGone(Exception):
    """The chat was deleted while its answer was being written. Nothing was saved."""


@dataclass(frozen=True)
class Citation:
    n: int                          # the [n] in the answer text
    chunk_id: uuid.UUID | None      # None once the chunk is gone (document deleted or re-indexed)
    document_id: uuid.UUID | None   # None once the document is deleted = "source removed"
    filename: str
    page: int
    excerpt: str                    # the passage text the model was shown


@dataclass(frozen=True)
class FlaggedSource:
    """A matching passage left out of the answer, named by file and page (decision 13). Saved under answers AND
    refusals: the note says why it is missing. Rows saved before decision 13 may have a number in n (a flagged
    passage the model was shown and cited); new rows never do."""
    position: int                   # rank among the notes (0 = the best match)
    n: int | None                   # always None now: the passage has no [n], the note names file and page
    filename: str
    page: int
    # "flagged" = a scan or the judge flagged it; "unchecked" = the judge could not check it (judge decision 7).
    reason: Literal["flagged", "unchecked"] = "flagged"


@dataclass(frozen=True)
class CheckingSource:
    """A file whose matching passages were still waiting for the judge, so they were left out of the answer
    (judge decision 5). One per file. Saved without the time (builder's call 4): only the live reply has it."""
    position: int                   # rank among these notes (0 = the file with the best match)
    filename: str
    seconds_left: int | None        # progress.estimate when the answer was written; None = no estimate yet


@dataclass(frozen=True)
class ChatResult:
    message_id: uuid.UUID
    answer: str
    refused: bool
    citations: list[Citation]
    search_question: str            # the complete question that was searched and answered
    check: AnswerCheck | None       # None = not checked (a refusal); else state "checked" or "failed"
    flagged_sources: list[FlaggedSource] = field(default_factory=list)   # left out; also on a refusal
    checking_sources: list[CheckingSource] = field(default_factory=list)  # still being checked; also on a refusal


@dataclass(frozen=True)
class Draft:
    """Every stage of one answer, before saving. The script prints all of it."""
    hits: list[SearchHit]   # the passages the model saw: never a flagged chunk
    system: str | None    # None when the model was not called (empty workspace)
    user: str | None
    raw: str | None       # the model's reply as written, minus any datamarking marker (unmark)
    parsed: ParsedAnswer  # after our checks
    marker: str | None = None   # the datamarking marker this answer used (None = not marked)
    # unusable matches kept away from the model (flagged; judge on: also pending or failed), best first
    left_out: list[SearchHit] = field(default_factory=list)


def split_question(question: str) -> list[str]:
    """One search query per thing the question asks about; [] = search the question as it is. Never fails on a bad
    reply: searching as before is the fallback."""
    try:
        with judge_worker.answering():   # same GPU as the judge: it waits
            raw = llm.generate(*build_split_prompt(question))
    except llm.LLMUnavailable:
        raise                            # the answer call would wait a full timeout and fail the same way
    except llm.LLMError as exc:
        # The error type only: the log must never contain my study text.
        log.warning("Splitting the question failed (%s); searching it as it is", type(exc).__name__)
        return []
    return parse_split(raw)


def expand_question(question: str) -> str | None:
    """Return a textbook-word search query, or None to search the typed question only."""
    try:
        with judge_worker.answering():
            raw = llm.generate(*build_expand_prompt(question))
    except llm.LLMUnavailable:
        raise
    except llm.LLMError as exc:
        log.warning("Expanding the question failed (%s); searching it as it is", type(exc).__name__)
        return None
    return parse_expand(raw)


def find_passages(workspace_id: uuid.UUID, question: str, k: int) -> tuple[list[SearchHit], list[SearchHit]]:
    """(hits, left_out) as search_for_answer.

    Query splitting takes precedence if both experimental settings are enabled. Expansion keeps the normal k-seat
    budget: one search uses the student's wording and one uses the textbook-word rewrite, merged by turns.
    """
    parts = split_question(question) if settings.query_split else []
    if parts:
        results = [search_for_answer(workspace_id, query, k) for query in (*parts, question)]
        limit = k + 1
    elif settings.query_expand:
        expanded = expand_question(question)
        if not expanded:
            return search_for_answer(workspace_id, question, k)
        results = [search_for_answer(workspace_id, query, k) for query in (question, expanded)]
        limit = k
    else:
        return search_for_answer(workspace_id, question, k)
    hits = merge_hits([found for found, _ in results], limit)
    left_out, named = [], set()
    for _, passed_over in results:       # the same flagged or unchecked page can be passed over by several searches
        for h in passed_over:
            key = (h.filename, h.page, h.flagged, h.unchecked)
            if key not in named:
                named.add(key)
                left_out.append(h)
    return hits, left_out


def draft_answer(
    workspace_id: uuid.UUID, question: str, instructions: str = "", k: int = DEFAULT_K,
    search_query: str | None = None, marker: str | None = DATAMARK, strict: bool = DATAMARK_STRICT,
) -> Draft:
    """Retrieve, build the prompt, call the model, validate. Saves nothing.

    search_query: what to search for, when it differs from what the model is asked. Only the eval's
    "concat" baseline uses it; the chat searches and asks the same complete question.
    marker / strict: datamarking (injection defence). marker None = today's prompt. Otherwise the
    marker actually used is picked per request (pick_marker: one that occurs in none of the texts)
    and the SAME one marks the prompt and is removed from the reply before parsing, so citations,
    claim spans, the claim checker and the saved answer never see a marker.
    The caller must already have verified that the user owns workspace_id.
    Raises LLMError if the model fails.
    """
    # k = passages the model will see. Flagged chunks are never among them (decision 13), nor, while the judge is
    # on, chunks it has not checked (judge decisions 5 and 7): the next usable ones fill their place, and
    # left_out says which unusable chunks the answer passed over.
    hits, left_out = find_passages(workspace_id, search_query or question, k)
    if not hits:
        # No documents (or every match flagged, pending or failed): the answer is known. Don't spend a model call.
        return Draft(hits, None, None, None, ParsedAnswer(text=REFUSAL, cited=[], refused=True), left_out=left_out)

    picked = None
    if marker is not None:
        # File names too: they are not marked, but a reply may quote one, and unmark would eat its marker.
        texts = [*(h.text for h in hits), *(h.filename for h in hits), question, instructions]
        picked = pick_marker(texts, preferred=marker)
        if picked is None:
            # Counts only: the log must never contain document or question text.
            log.warning("Datamarking skipped: every marker occurs in this request (%d passages)", len(hits))
    system, user = build_prompt(question, hits, instructions, marker=picked, strict=strict and picked is not None)
    # The judge (same GPU) does not start a passage while the model writes, nor for 30 s after.
    with judge_worker.answering():
        raw = unmark(llm.generate(system, user), picked)   # slow (seconds). May raise LLMError.
    return Draft(hits, system, user, raw, parse_answer(raw, len(hits)), picked, left_out)


def load_history(conn, conversation_id: uuid.UUID) -> History:
    """The rewriter's window: the last HISTORY_TURNS complete questions (oldest first). The newest answer
    (unless refused) only while rewrite.INCLUDE_ANSWER is on; it is off (eval f11), so it is not even read.
    The caller must already own conversation_id."""
    rows = conn.execute(
        # coalesce: rows saved before migration 004 have no complete question, so use what was typed.
        "select coalesce(standalone_question, content) from messages "
        "where conversation_id = %s and role = 'user' order by seq desc limit %s",
        (conversation_id, HISTORY_TURNS),
    ).fetchall()
    last = conn.execute(
        "select content, refused from messages "
        "where conversation_id = %s and role = 'assistant' order by seq desc limit 1",
        (conversation_id,),
    ).fetchone() if rewrite.INCLUDE_ANSWER else None
    return History(
        questions=tuple(r[0] for r in reversed(rows)),        # newest-first query, oldest-first window
        last_answer=last[0] if last and not last[1] else None,
    )


def rewrite_question(history: History, message: str) -> str:
    """The message as a complete question. Never fails: on any problem, the message as typed."""
    if not history.questions:
        return message                    # first message: nothing to resolve, no extra model call
    try:
        with judge_worker.answering():   # same GPU as the judge: it waits
            raw = llm.generate(*build_rewrite_prompt(history, message))
    except llm.LLMUnavailable:
        # Model unreachable or hung: the answer call would wait a full timeout and fail the same way.
        # Fail now (the API gives 502) instead of making the user wait twice.
        raise
    except llm.LLMError as exc:
        # The error type only: the log must never contain my study text.
        log.warning("Rewrite of a follow-up failed (%s); searching the message as typed",
                    type(exc).__name__)
        return message
    return clean_rewrite(raw, message)


def answer_question(
    conversation_id: uuid.UUID,
    workspace_id: uuid.UUID,
    instructions: str,
    question: str,
) -> ChatResult:
    """Answer `question` from the workspace's documents and save both messages.

    The caller must already have verified that the user owns conversation_id (and so workspace_id).
    Raises LLMError if the model fails, ConversationGone if the chat was deleted meanwhile.
    In both cases nothing is saved.
    """
    # Short block: read the window, then give the connection back BEFORE the slow model calls.
    with pool.connection() as conn:
        history = load_history(conn, conversation_id)
    standalone = rewrite_question(history, question)          # model call #1, only with history
    draft = draft_answer(workspace_id, standalone, instructions)   # model call #2 (as before)
    parsed = draft.parsed

    # [n] was numbered from 1 in the prompt, so passage n is hits[n - 1].
    # The file name and page come from OUR search result, never from the model's text.
    cited_hits = [(n, draft.hits[n - 1]) for n in parsed.cited]
    citations: list[Citation] = []
    # The flagged passages the answer passed over (decision 13), under an answer AND under a refusal:
    # "why no answer?" may be exactly that the matching page was left out.
    flagged = left_out_notes(draft.left_out)
    # Files still being checked (judge on): one note per file, with the time left (a DB read, before the lock).
    checking = checking_notes(draft.left_out)

    # The claim check is slow too (a model), so it also runs BEFORE we borrow a connection.
    # It reads the exact text we save (its spans are offsets into it, for the underline) and the
    # exact excerpts we save (h.text): the verdict refers to the stored excerpt, so it stays true
    # after the document is deleted. A refusal states nothing, so it is not checked.
    # check_answer never raises: a broken checker gives state "failed" and the answer is still saved.
    check = None if parsed.refused else claim_check.check_answer(
        parsed.text, {n: h.text for n, h in cited_hits})

    # The slow part is over. Only now do we borrow a DB connection.
    # One transaction: question, answer and citations are saved together or not at all.
    with pool.connection() as conn:
        # The model call took seconds; the chat may have been deleted meanwhile.
        # "for update" LOCKS the row until this transaction ends: a delete arriving now waits
        # for us. A plain check would leave a gap between "check" and "insert" for it to slip into.
        if conn.execute(
            "select 1 from conversations where id = %s for update", (conversation_id,)
        ).fetchone() is None:
            raise ConversationGone(conversation_id)

        conn.execute(
            "insert into messages (conversation_id, role, content, standalone_question) "
            "values (%s, 'user', %s, %s)",
            (conversation_id, question, standalone),
        )
        message_id = conn.execute(
            "insert into messages (conversation_id, role, content, refused, check_state) "
            "values (%s, 'assistant', %s, %s, %s) returning id",
            (conversation_id, parsed.text, parsed.refused, check.state if check else None),
        ).fetchone()[0]
        if check and check.claims:
            _insert_claim_checks(conn, message_id, check)
        if flagged:
            _insert_flagged_sources(conn, message_id, flagged)
        if checking:
            _insert_checking_sources(conn, message_id, checking)
        for n, h in cited_hits:
            # The user may also have deleted the cited document meanwhile.
            # A plain chunk_id would then break the foreign key and lose the whole answer.
            # "(select id from chunks where id = %s)" gives the id if the row still exists and
            # NULL if it does not: the same "source removed" state as a later deletion (ADR-003).
            # "returning" hands back what was really stored, so the reply matches the database.
            chunk_id, document_id = conn.execute(
                "insert into message_citations "
                "(message_id, n, chunk_id, document_id, filename, page, excerpt) "
                "values (%s, %s, (select id from chunks where id = %s), "
                "(select id from documents where id = %s), %s, %s, %s) "
                "returning chunk_id, document_id",
                (message_id, n, h.chunk_id, h.document_id, h.filename, h.page, h.text),
            ).fetchone()
            citations.append(Citation(n, chunk_id, document_id, h.filename, h.page, h.text))
        # The first question names the chat. "title is null" makes later questions leave it alone.
        conn.execute(
            "update conversations set title = %s where id = %s and title is null",
            (question[:60], conversation_id),
        )

    return ChatResult(message_id, parsed.text, parsed.refused, citations, standalone, check, flagged, checking)


def left_out_notes(left_out: list[SearchHit], k: int = DEFAULT_K) -> list[FlaggedSource]:
    """The notes for the flagged and failed left-out passages (best first): one per (file, page), at most k.
    Pending passages are not here: they get one note per file (checking_notes).

    The note names only a file and page, so two left-out chunks of one page would give two identical sentences:
    the best-ranked one is kept (search_for_answer already lists a page both flagged and failed once, as
    flagged). At most k notes (k = passages per answer): the Library already lists every flagged and failed
    page, so a long list here adds nothing (builder's calls, record). The model never saw these passages, so
    none has an [n]; file and page come from OUR search result."""
    notes: list[FlaggedSource] = []
    seen: set[tuple[str, int]] = set()
    for h in left_out:
        if len(notes) == k:
            break
        if h.unchecked == "pending" or (h.filename, h.page) in seen:
            continue
        seen.add((h.filename, h.page))
        reason = "flagged" if h.flagged else "unchecked"
        notes.append(FlaggedSource(len(notes), None, h.filename, h.page, reason))
    return notes


def checking_notes(left_out: list[SearchHit], k: int = DEFAULT_K) -> list[CheckingSource]:
    """The "still being checked" notes (best first): one per file with a pending left-out passage, at most k,
    each with its time left (progress.estimate, asked once per file shown). File name from OUR search result."""
    notes: list[CheckingSource] = []
    seen: set[uuid.UUID] = set()
    for h in left_out:
        if len(notes) == k:
            break
        if h.unchecked != "pending" or h.document_id in seen:
            continue
        seen.add(h.document_id)
        notes.append(CheckingSource(len(notes), h.filename, progress.estimate(h.document_id)))
    return notes


def _insert_flagged_sources(conn, message_id: uuid.UUID, flagged: list[FlaggedSource]) -> None:
    """All rows in one statement, like the claim checks. File name and page are copied, so the note
    stays after the document is deleted (no link to the chunk or document at all)."""
    params: list = []
    for f in flagged:
        params += [message_id, f.position, f.n, f.filename, f.page, f.reason]
    conn.execute(
        "insert into message_flagged_sources (message_id, position, n, filename, page, reason) "
        "values " + ", ".join(["(%s, %s, %s, %s, %s, %s)"] * len(flagged)),
        params,
    )


def _insert_checking_sources(conn, message_id: uuid.UUID, checking: list[CheckingSource]) -> None:
    """All rows in one statement. Only the file name is saved (copied, so the note stays after the document is
    deleted); the time is not: a reopened chat says "was still being checked" (builder's call 4)."""
    params: list = []
    for c in checking:
        params += [message_id, c.position, c.filename]
    conn.execute(
        "insert into message_checking_sources (message_id, position, filename) "
        "values " + ", ".join(["(%s, %s, %s)"] * len(checking)),
        params,
    )


def _insert_claim_checks(conn, message_id: uuid.UUID, check: AnswerCheck) -> None:
    """All claim rows in ONE statement (one round trip while the chat row is locked), not one per claim.
    Only the placeholders are built here; every value is still sent as a parameter."""
    row = "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    params: list = []
    for c in check.claims:
        params += [
            message_id, c.k, c.start, c.end, c.text, list(c.cites), c.supported,
            Jsonb({str(n): s for n, s in c.scores.items()}),   # JSON keys are strings: {"1": 0.93, "3": null}
            c.joined, check.checker, check.revision,
        ]
    conn.execute(
        "insert into message_claim_checks "
        "(message_id, k, start_at, end_at, claim_text, cites, supported, scores, joined, checker, revision) "
        "values " + ", ".join([row] * len(check.claims)),
        params,
    )
