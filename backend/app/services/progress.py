"""Judge progress per document: how many passages are checked, which pages failed, and a time estimate.

The queue is global (one worker, all users), so the estimate counts pending passages of documents ahead of this one
whoever owns them. Only a number leaves that query, never another user's ids, filenames or text.
"""

import math
import uuid

from app.db.session import pool
from app.services import judge_worker

MIN_SAMPLES = 3     # fewer judged passages than this in the whole table: no estimate
RECENT = 20         # the mean is over this many most recently judged passages

_MEAN_SECONDS = (
    "select count(*), avg(judge_seconds) from ("
    " select judge_seconds from chunks where judge_seconds is not null "
    " order by judge_checked_at desc, id limit %s) recent"
)
_SAMPLES = "select count(*) from chunks where judge_seconds is not null"
# Pending passages of this document plus those of documents ahead of it, in the worker's order (created_at, id)
# and over the documents it works on (status 'indexed').
_QUEUED = (
    "select "
    " (select count(*) from chunks where document_id = %(doc)s and judge_state = 'pending') + "
    " (select count(*) from chunks c join documents d on d.id = c.document_id "
    "   join documents me on me.id = %(doc)s "
    "   where c.judge_state = 'pending' and d.status = 'indexed' "
    "   and (d.created_at, d.id) < (me.created_at, me.id))"
)


def estimate(document_id: uuid.UUID) -> int | None:
    """Seconds left until this document is fully checked, or None (nothing pending, or too few judged passages)."""
    with pool.connection() as conn:
        queued = conn.execute(_QUEUED, {"doc": document_id}).fetchone()[0]
        if not queued:
            return None
        if conn.execute(_SAMPLES).fetchone()[0] < MIN_SAMPLES:
            return None
        mean = conn.execute(_MEAN_SECONDS, (RECENT,)).fetchone()[1]
    if mean is None:
        return None
    return math.ceil(queued * float(mean))


def check_info(document_id: uuid.UUID) -> dict:
    """The `check` object of a document's JSON. The caller has already checked ownership."""
    if not judge_worker.enabled():
        # Judge off: the UI shows no counts and answers use every passage, so ask the database nothing. A query here
        # runs once per document on every Library load.
        return {"state": "off", "checked": 0, "total": 0, "failed_pages": [], "failed_passages": 0,
                "seconds_left": None, "worker": judge_worker.status()}
    with pool.connection() as conn:
        total, checked, pending, failed_passages = conn.execute(
            "select count(*), count(*) filter (where judge_state = 'checked'), "
            "count(*) filter (where judge_state = 'pending'), count(*) filter (where judge_state = 'failed') "
            "from chunks where document_id = %s",
            (document_id,),
        ).fetchone()
        failed = conn.execute(
            "select distinct page from chunks where document_id = %s and judge_state = 'failed' order by page",
            (document_id,),
        ).fetchall()
    state = "checking" if pending else "done"
    return {
        "state": state,
        "checked": checked,
        "total": total,
        "failed_pages": [r[0] for r in failed],     # distinct pages, sorted: the page list of the Library line
        "failed_passages": failed_passages,         # how many passages could not be checked: its count
        "seconds_left": estimate(document_id) if state == "checking" else None,
        "worker": judge_worker.status(),
    }
