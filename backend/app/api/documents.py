import uuid
from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile
from app.core.auth import get_current_user_id
from app.core.storage import supabase, BUCKET
from app.db.session import pool
from app.services.indexing import index_from_storage
from app.services.progress import check_info

router = APIRouter(tags=["documents"])
MAX_BYTES = 20 * 1024 * 1024  # 20 MB

# The pages of document d with a chunk flagged at upload (looks like instructions to an AI): sorted, unique.
# NULL = not scanned: the document has no chunks (failed, or never indexed) or any chunk was not scanned
# (the detector failed, or it was indexed before migration 006). Never shown as "clean".
_FLAGGED_PAGES = (
    "(select case when count(*) = 0 or bool_or(c.injection_flag is null) then null "
    "  else coalesce(array_agg(distinct c.page order by c.page) filter (where c.injection_flag), '{}') end "
    " from chunks c where c.document_id = d.id)"
)


# The words in all of document d's chunks. A scanned PDF (pictures; the only text is the page numbers) still indexes
# and shows "Ready", but holds almost none. Counted in the same query as the flagged pages: no extra database trip.
_WORDS = (
    "(select coalesce(sum(cardinality(regexp_split_to_array(btrim(c.text), '\\s+'))), 0) "
    " from chunks c where c.document_id = d.id)"
)
NO_TEXT_WORDS = 40   # an indexed document with fewer words than this has nothing a student can ask about


def readable(status: str, words: int) -> bool | None:
    """False = indexed but (almost) no text: probably scanned, and OCR is not supported. True = it has text.
    None = not known (nothing is stored unless the document is indexed)."""
    if status != "indexed":
        return None
    return words >= NO_TEXT_WORDS


def _flagged_pages(document_id: uuid.UUID) -> tuple[list[int] | None, bool | None]:
    """(flagged pages, readable) for one document whose ownership the caller has already checked. 404 if it was
    deleted meanwhile (another tab), not a 500."""
    with pool.connection() as conn:
        row = conn.execute(
            f"select {_FLAGGED_PAGES}, {_WORDS}, d.status from documents d where d.id = %s", (document_id,)
        ).fetchone()
    if row is None:
        raise HTTPException(404, "Document not found")
    return row[0], readable(row[2], row[1])


@router.post("/workspaces/{workspace_id}/documents", status_code=201)
def upload_document(
    workspace_id: uuid.UUID,
    file: UploadFile,
    user_id: str = Depends(get_current_user_id),
):
    # 1. ownership check
    with pool.connection() as conn:
        owned = conn.execute(
            "select 1 from workspaces where id = %s and owner_id = %s",
            (workspace_id, user_id),
        ).fetchone()
    if not owned:
        raise HTTPException(404, "Workspace not found")

    # 2. validate size and type
    data = file.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "File too large")
    if not data.startswith(b"%PDF"):
        raise HTTPException(415, "Not a PDF")

    # 3. save the original, then the row
    doc_id = uuid.uuid4()
    path = f"{workspace_id}/{doc_id}.pdf"
    supabase.storage.from_(BUCKET).upload(
        path, data, {"content-type": "application/pdf"}
    )
    try:
        with pool.connection() as conn:
            conn.execute(
                "insert into documents (id, workspace_id, filename, storage_path) "
                "values (%s, %s, %s, %s)",
                (doc_id, workspace_id, file.filename, path),
            )
    except Exception:
        supabase.storage.from_(BUCKET).remove([path])  # no orphaned files
        raise

    # 4. index synchronously. If it fails the document stays, marked 'failed', and can be retried.
    status = index_from_storage(doc_id, workspace_id, path)

    flagged_pages, is_readable = _flagged_pages(doc_id)
    return {"id": str(doc_id), "filename": file.filename, "status": status,
            "flagged_pages": flagged_pages, "readable": is_readable, "check": check_info(doc_id)}


@router.post("/documents/{document_id}/index")
def reindex_document(
    document_id: uuid.UUID,
    user_id: str = Depends(get_current_user_id),
):
    """Retry (or redo) indexing. Replaces any existing chunks of this document."""
    with pool.connection() as conn:
        row = conn.execute(
            "select d.workspace_id, d.storage_path from documents d "
            "join workspaces w on w.id = d.workspace_id "
            "where d.id = %s and w.owner_id = %s",
            (document_id, user_id),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Document not found")
    status = index_from_storage(document_id, row[0], row[1])
    flagged_pages, is_readable = _flagged_pages(document_id)
    return {"id": str(document_id), "status": status, "flagged_pages": flagged_pages, "readable": is_readable,
            "check": check_info(document_id)}


LINK_SECONDS = 600  # PDF.js keeps fetching parts while you read; the whole file arrives well within 10 minutes


@router.get("/documents/{document_id}/file")
def get_document_file(
    document_id: uuid.UUID,
    response: Response,
    user_id: str = Depends(get_current_user_id),
):
    """A short-lived signed link to the stored PDF, for the Reader. Only the owner gets one;
    missing and not-yours are the same 404 (no way to probe other people's ids). Never stored.

    Also `flagged`: the text the Reader marks amber, [{"page", "text"}] per flagged chunk, where text is the
    flagged part of the chunk (the rule's match, else its highest-scoring sentence) for the Reader's text
    matching. Here because this is the one per-document call the Reader already makes."""
    with pool.connection() as conn:
        row = conn.execute(
            "select d.storage_path from documents d "
            "join workspaces w on w.id = d.workspace_id "
            "where d.id = %s and w.owner_id = %s",
            (document_id, user_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Document not found")
        # substr counts characters from 1; injection_start/end are 0-based offsets into chunks.text (Python str).
        flagged = conn.execute(
            "select page, substr(text, injection_start + 1, injection_end - injection_start) from chunks "
            "where document_id = %s and injection_flag and injection_start is not null "
            "order by page, chunk_index",
            (document_id,),
        ).fetchall()
    # Storage down, or a reply without a link: a clear 502 the Reader turns into "Try again",
    # never a bare 500 or {"url": null}
    try:
        signed = supabase.storage.from_(BUCKET).create_signed_url(row[0], LINK_SECONDS)
        url = signed.get("signedURL") or signed.get("signedUrl")
    except Exception:
        url = None
    if not url:
        raise HTTPException(502, "The file is not available right now. Try again.")
    response.headers["Cache-Control"] = "no-store"   # a capability link: no browser or proxy keeps a copy
    return {"url": url, "expires_in": LINK_SECONDS,
            "flagged": [{"page": page, "text": text} for page, text in flagged]}


@router.get("/workspaces/{workspace_id}/documents")
def list_documents(
    workspace_id: uuid.UUID,
    user_id: str = Depends(get_current_user_id),
):
    with pool.connection() as conn:
        rows = conn.execute(
            f"select d.id, d.filename, d.status, d.created_at, {_FLAGGED_PAGES}, {_WORDS} "
            "from documents d join workspaces w on w.id = d.workspace_id "
            "where d.workspace_id = %s and w.owner_id = %s "
            "order by d.created_at desc",
            (workspace_id, user_id),
        ).fetchall()
    return [
        {"id": str(r[0]), "filename": r[1], "status": r[2], "created_at": r[3], "flagged_pages": r[4],
         "readable": readable(r[2], r[5]), "check": check_info(r[0])}
        for r in rows
    ]


@router.delete("/documents/{document_id}", status_code=204)
def delete_document(
    document_id: uuid.UUID,
    user_id: str = Depends(get_current_user_id),
):
    with pool.connection() as conn:
        row = conn.execute(
            "select d.storage_path from documents d "
            "join workspaces w on w.id = d.workspace_id "
            "where d.id = %s and w.owner_id = %s",
            (document_id, user_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Document not found")
        conn.execute("delete from documents where id = %s", (document_id,))
    supabase.storage.from_(BUCKET).remove([row[0]])