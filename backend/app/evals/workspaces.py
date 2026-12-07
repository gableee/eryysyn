"""Temporary workspaces for an eval run: created at the start, ALWAYS deleted at the end.

Why temporary: the tests take the user's workspaces[0], and eval sets must not mix with each
other or with real documents. Deleting a workspace cascades to its documents and chunks.
"""

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from app.db.session import pool
from app.evals.sets import SETS, DocSpec, pdf_bytes
from app.services import judge_worker   # the MODULE: tests swap judge_document_now
from app.services.indexing import index_document

PREFIX = "eval:"


def eval_owner_id() -> uuid.UUID:
    """The eval workspaces belong to test user A (never to a real user)."""
    email = os.environ.get("TEST_USER_A_EMAIL")
    if not email:
        raise RuntimeError("TEST_USER_A_EMAIL is not set (load backend/.env first)")
    with pool.connection() as conn:
        row = conn.execute("select id from auth.users where email = %s", (email,)).fetchone()
    if not row:
        raise RuntimeError(f"no Supabase user with email {email}")
    return row[0]


def _delete_eval_workspaces(owner_id: uuid.UUID) -> None:
    with pool.connection() as conn:   # cascade: documents, chunks (and any chats) go with them
        conn.execute("delete from workspaces where owner_id = %s and name like %s",
                     (owner_id, PREFIX + "%"))


@contextmanager
def eval_workspaces(owner_id: uuid.UUID, set_names: list[str], sets: dict[str, list[DocSpec]] | None = None,
                    judge: bool = False) -> Iterator[dict[str, uuid.UUID]]:
    """Yield {set name: workspace id}, each set indexed into its own fresh workspace.

    sets: where set names are looked up (default SETS; run_eval --sealed adds the sealed sets).
    judge: judge every indexed document's passages before yielding (with the judge on, answers use only checked
    passages). A judge that is off or stops replying raises (JudgeOff / JudgeUnavailable): the run stops, never
    measures unjudged passages, and the workspaces are still deleted.
    """
    lookup = SETS if sets is None else sets
    _delete_eval_workspaces(owner_id)          # leftovers from a run that was killed hard
    try:
        workspaces: dict[str, uuid.UUID] = {}
        for name in set_names:
            with pool.connection() as conn:
                workspaces[name] = conn.execute(
                    "insert into workspaces (owner_id, name) values (%s, %s) returning id",
                    (owner_id, PREFIX + name),
                ).fetchone()[0]
            for doc in lookup[name]:
                data = pdf_bytes(doc)
                doc_id = uuid.uuid4()
                with pool.connection() as conn:
                    conn.execute(
                        "insert into documents (id, workspace_id, filename, storage_path) "
                        "values (%s, %s, %s, %s)",
                        (doc_id, workspaces[name], doc.filename, f"eval://{doc.filename}"),
                    )
                index_document(doc_id, workspaces[name], data)
                if judge:
                    judge_worker.judge_document_now(doc_id)
        yield workspaces
    finally:
        _delete_eval_workspaces(owner_id)      # runs on success, on errors, and on Ctrl+C


def unchecked_passages(workspaces: dict[str, uuid.UUID]) -> list[dict]:
    """Every passage of these eval workspaces the judge has not checked (pending, or failed after 3 tries):
    set, file, page, chunk index and state. No text. Answers leave them out, so a run with any is INCOMPLETE."""
    rows = []
    with pool.connection() as conn:
        for name, workspace_id in workspaces.items():
            for filename, page, chunk_index, state in conn.execute(
                    "select d.filename, c.page, c.chunk_index, c.judge_state from chunks c "
                    "join documents d on d.id = c.document_id "
                    "where c.workspace_id = %s and c.judge_state <> 'checked' "
                    "order by d.filename, c.chunk_index", (workspace_id,)).fetchall():
                rows.append({"set": name, "file": filename, "page": page, "chunk_index": chunk_index,
                             "state": state})
    return rows
