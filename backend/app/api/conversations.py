"""HTTP endpoints for chats. Thin on purpose: check ownership, call the service, shape the JSON."""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from app.core.auth import get_current_user_id
from app.db.session import pool
from app.llm.client import LLMError
from app.services.chat import ConversationGone, answer_question

router = APIRouter(tags=["conversations"])


def _no_nul(value: str | None) -> str | None:
    """Postgres text cannot store the NUL character (\\x00); inserting one raises an error (500).
    Reject it during validation instead, so the client gets 422 before any work is done."""
    if value is not None and "\x00" in value:
        raise ValueError("must not contain NUL (\\x00) characters")
    return value


class ConversationCreate(BaseModel):
    instructions: str = Field(default="", max_length=500)
    _check_nul = field_validator("instructions")(_no_nul)


class ConversationUpdate(BaseModel):
    # None = "the client did not send this field" = leave it unchanged
    title: str | None = Field(default=None, min_length=1, max_length=200)
    instructions: str | None = Field(default=None, max_length=500)
    _check_nul = field_validator("title", "instructions")(_no_nul)


class QuestionRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    _check_nul = field_validator("question")(_no_nul)


def _require_workspace(conn, workspace_id: uuid.UUID, user_id: str) -> None:
    """404 (not 403) so we don't reveal that the workspace exists."""
    owned = conn.execute(
        "select 1 from workspaces where id = %s and owner_id = %s",
        (workspace_id, user_id),
    ).fetchone()
    if not owned:
        raise HTTPException(404, "Workspace not found")


def _require_conversation(conn, conversation_id: uuid.UUID, user_id: str) -> tuple[uuid.UUID, str]:
    """Return (workspace_id, instructions) if the user owns the chat, else 404.

    A conversation has no owner column. Ownership comes from its workspace, so we join.
    Every conversation endpoint calls this first: it is the ownership wall.
    """
    row = conn.execute(
        "select c.workspace_id, c.instructions from conversations c "
        "join workspaces w on w.id = c.workspace_id "
        "where c.id = %s and w.owner_id = %s",
        (conversation_id, user_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Conversation not found")
    return row[0], row[1]


def _conversation_json(row) -> dict:
    return {"id": str(row[0]), "title": row[1], "instructions": row[2], "created_at": row[3]}


def _citation_json(n, chunk_id, document_id, filename, page, excerpt) -> dict:
    return {
        "n": n,
        "chunk_id": str(chunk_id) if chunk_id else None,           # None = chunk gone (deleted or re-indexed)
        "document_id": str(document_id) if document_id else None,  # None = source removed
        "filename": filename,
        "page": page,
        "excerpt": excerpt,
    }


def _flagged_json(n, filename, page, reason) -> dict:
    """A matching passage left out of the answer (decision 13): n is None, the note names the file and page.
    reason "flagged" = a scan or the judge flagged it; "unchecked" = the judge could not check it. A number in n =
    an answer saved before decision 13 that showed and cited it as [n]. Copied with the answer: it stays after
    the document is deleted. The frontend owns the wording."""
    return {"n": n, "filename": filename, "page": page, "reason": reason}


def _checking_json(filename) -> dict:
    """A file whose matching passages were still being checked by the judge, so the answer did not use them.
    Saved without a time (builder's call 4); the live reply adds "seconds_left"."""
    return {"filename": filename}


def _claim_json(k, start, end, text, cites, supported) -> dict:
    return {"k": k, "start": start, "end": end, "text": text, "cites": list(cites), "supported": supported}


def _check_json(state: str | None, claims: list[dict]) -> dict | None:
    """None = not checked (a question, a refusal, an answer saved before migration 005).
    Scores, checker name and revision are stored for audits, not sent."""
    if state is None:
        return None
    return {"state": state, "claims": sorted(claims, key=lambda c: c["k"])}


@router.post("/workspaces/{workspace_id}/conversations", status_code=201)
def create_conversation(
    workspace_id: uuid.UUID,
    body: ConversationCreate,
    user_id: str = Depends(get_current_user_id),
):
    with pool.connection() as conn:
        _require_workspace(conn, workspace_id, user_id)
        row = conn.execute(
            "insert into conversations (workspace_id, instructions) values (%s, %s) "
            "returning id, title, instructions, created_at",
            (workspace_id, body.instructions),
        ).fetchone()
    return _conversation_json(row)


@router.get("/workspaces/{workspace_id}/conversations")
def list_conversations(
    workspace_id: uuid.UUID,
    user_id: str = Depends(get_current_user_id),
):
    with pool.connection() as conn:
        _require_workspace(conn, workspace_id, user_id)
        rows = conn.execute(
            "select id, title, created_at from conversations "
            "where workspace_id = %s order by created_at desc",
            (workspace_id,),
        ).fetchall()
    return [{"id": str(r[0]), "title": r[1], "created_at": r[2]} for r in rows]


@router.get("/conversations/{conversation_id}")
def get_conversation(
    conversation_id: uuid.UUID,
    user_id: str = Depends(get_current_user_id),
):
    with pool.connection() as conn:
        _require_conversation(conn, conversation_id, user_id)
        conv = conn.execute(
            "select id, title, instructions, created_at from conversations where id = %s",
            (conversation_id,),
        ).fetchone()
        messages = conn.execute(
            "select id, role, content, refused, created_at, standalone_question, check_state from messages "
            "where conversation_id = %s order by seq",       # seq, not created_at: see migration 002
            (conversation_id,),
        ).fetchall()
        citations = conn.execute(
            "select mc.message_id, mc.n, mc.chunk_id, mc.document_id, mc.filename, mc.page, mc.excerpt "
            "from message_citations mc join messages m on m.id = mc.message_id "
            "where m.conversation_id = %s order by mc.n",
            (conversation_id,),
        ).fetchall()
        # Same wall as citations: only rows of messages in this (already owned) conversation.
        claims = conn.execute(
            "select cc.message_id, cc.k, cc.start_at, cc.end_at, cc.claim_text, cc.cites, cc.supported "
            "from message_claim_checks cc join messages m on m.id = cc.message_id "
            "where m.conversation_id = %s order by cc.k",
            (conversation_id,),
        ).fetchall()
        # Same wall again. In retrieval order (position), as the model saw them.
        flagged = conn.execute(
            "select fs.message_id, fs.n, fs.filename, fs.page, fs.reason "
            "from message_flagged_sources fs join messages m on m.id = fs.message_id "
            "where m.conversation_id = %s order by fs.position",
            (conversation_id,),
        ).fetchall()
        # Same wall again: the "still being checked" notes.
        checking = conn.execute(
            "select cs.message_id, cs.filename "
            "from message_checking_sources cs join messages m on m.id = cs.message_id "
            "where m.conversation_id = %s order by cs.position",
            (conversation_id,),
        ).fetchall()

    # Group citations under their message: {message_id: [citation, ...]}
    by_message: dict[uuid.UUID, list[dict]] = {}
    for message_id, *fields in citations:
        by_message.setdefault(message_id, []).append(_citation_json(*fields))
    claims_by_message: dict[uuid.UUID, list[dict]] = {}
    for message_id, *fields in claims:
        claims_by_message.setdefault(message_id, []).append(_claim_json(*fields))
    flagged_by_message: dict[uuid.UUID, list[dict]] = {}
    for message_id, *fields in flagged:
        flagged_by_message.setdefault(message_id, []).append(_flagged_json(*fields))
    checking_by_message: dict[uuid.UUID, list[dict]] = {}
    for message_id, *fields in checking:
        checking_by_message.setdefault(message_id, []).append(_checking_json(*fields))

    return {
        **_conversation_json(conv),
        "messages": [
            {
                "id": str(m[0]),
                "role": m[1],
                "content": m[2],
                "refused": m[3],
                "created_at": m[4],
                "search_question": m[5],      # what a user message was searched as; null on answers
                "citations": by_message.get(m[0], []),
                "check": _check_json(m[6], claims_by_message.get(m[0], [])),
                # [] for questions, refusals, clean answers and answers saved before migration 006
                "flagged_sources": flagged_by_message.get(m[0], []),
                # [] unless the judge was still checking a matching file (and before migration 007)
                "checking_sources": checking_by_message.get(m[0], []),
            }
            for m in messages
        ],
    }


@router.patch("/conversations/{conversation_id}")
def update_conversation(
    conversation_id: uuid.UUID,
    body: ConversationUpdate,
    user_id: str = Depends(get_current_user_id),
):
    with pool.connection() as conn:
        _require_conversation(conn, conversation_id, user_id)
        # coalesce(new, old): when the client did not send a field, new is NULL and the old value stays.
        row = conn.execute(
            "update conversations set title = coalesce(%s, title), "
            "instructions = coalesce(%s, instructions) "
            "where id = %s returning id, title, instructions, created_at",
            (body.title, body.instructions, conversation_id),
        ).fetchone()
    return _conversation_json(row)


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(
    conversation_id: uuid.UUID,
    user_id: str = Depends(get_current_user_id),
):
    with pool.connection() as conn:
        _require_conversation(conn, conversation_id, user_id)
        # messages and their citations go with it (on delete cascade)
        conn.execute("delete from conversations where id = %s", (conversation_id,))


@router.post("/conversations/{conversation_id}/messages", status_code=201)
def ask_question(
    conversation_id: uuid.UUID,
    body: QuestionRequest,
    user_id: str = Depends(get_current_user_id),
):
    # Ownership check in its own short block: the connection goes back to the pool
    # BEFORE the slow model call, so a 30-second answer does not hold a DB connection.
    with pool.connection() as conn:
        workspace_id, instructions = _require_conversation(conn, conversation_id, user_id)

    try:
        result = answer_question(conversation_id, workspace_id, instructions, body.question)
    except LLMError:
        # 502 Bad Gateway = "a service I depend on failed". Nothing was saved.
        raise HTTPException(502, "The model is not available. Try again.")
    except ConversationGone:
        # The chat was deleted while the model was writing. Nothing was saved.
        raise HTTPException(404, "Conversation not found")

    return {
        "message_id": str(result.message_id),
        "answer": result.answer,
        "refused": result.refused,
        "search_question": result.search_question,
        "citations": [
            _citation_json(c.n, c.chunk_id, c.document_id, c.filename, c.page, c.excerpt)
            for c in result.citations
        ],
        "check": _check_json(
            result.check.state,
            [_claim_json(c.k, c.start, c.end, c.text, c.cites, c.supported) for c in result.check.claims],
        ) if result.check else None,
        "flagged_sources": [_flagged_json(f.n, f.filename, f.page, f.reason) for f in result.flagged_sources],
        # Live only: the time left (None = no estimate yet). A reopened chat has the file name only.
        "checking_sources": [
            {**_checking_json(c.filename), "seconds_left": c.seconds_left} for c in result.checking_sources
        ],
    }
