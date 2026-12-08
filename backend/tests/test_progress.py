"""Judge progress and the time estimate per document (app/services/progress.py, the `check` object).

Real database, test users A and B. enabled()/status() are faked; judge_state/judge_seconds are set with plain UPDATEs.
"""

import math
import os
import time

import pytest

from app.db.session import pool
from app.services import judge_worker, progress
from tests.test_indexing import make_pdf
from tests.test_isolation import auth, client, login

PAGES = tuple(f"Page number {i} talks about subject {i} in some detail." for i in range(1, 5))


@pytest.fixture(scope="module")
def user_a():
    token = login(os.environ["TEST_USER_A_EMAIL"], os.environ["TEST_USER_A_PASSWORD"])
    return token, client.get("/workspaces", headers=auth(token)).json()[0]["id"]


@pytest.fixture(scope="module")
def user_b():
    token = login(os.environ["TEST_USER_B_EMAIL"], os.environ["TEST_USER_B_PASSWORD"])
    return token, client.get("/workspaces", headers=auth(token)).json()[0]["id"]


@pytest.fixture(autouse=True)
def judge_on(monkeypatch):
    monkeypatch.setattr(judge_worker, "enabled", lambda: True)
    monkeypatch.setattr(judge_worker, "status", lambda: "running")


def _upload(who, *pages, name="progress.pdf"):
    token, ws = who
    up = client.post(f"/workspaces/{ws}/documents", headers=auth(token),
                     files={"file": (name, make_pdf(*pages), "application/pdf")})
    assert up.status_code == 201 and up.json()["status"] == "indexed"
    return up.json()


def _delete(who, doc):
    client.delete(f"/documents/{doc}", headers=auth(who[0]))


def _set(doc, state, seconds=None, where="true", ahead_checked=False):
    """Plain UPDATE of this document's passages. judge_checked_at far in the future = 'most recently judged'."""
    with pool.connection() as conn:
        conn.execute(
            f"update chunks set judge_state = %s, judge_seconds = %s, "
            f"judge_checked_at = case when %s::float8 is null then null else now() + interval '10 years' end "
            f"where document_id = %s and {where}", (state, seconds, seconds, doc))


def _chunks(doc):
    with pool.connection() as conn:
        return conn.execute("select id, page from chunks where document_id = %s order by chunk_index",
                            (doc,)).fetchall()


def _listed(who, doc):
    token, ws = who
    rows = client.get(f"/workspaces/{ws}/documents", headers=auth(token)).json()
    return next(r for r in rows if r["id"] == doc)


def _recent_mean():
    with pool.connection() as conn:
        rows = conn.execute("select judge_seconds from chunks where judge_seconds is not null "
                            "order by judge_checked_at desc, id limit 20").fetchall()
    return sum(r[0] for r in rows) / len(rows)


def test_counts_and_failed_pages_in_list_upload_and_reindex(user_a):
    up = _upload(user_a, *PAGES)
    doc = up["id"]
    try:
        assert up["check"]["state"] == "checking" and up["check"]["total"] == len(_chunks(doc))
        chunks = _chunks(doc)
        pages = sorted({p for _, p in chunks})
        assert len(pages) >= 3
        _set(doc, "checked", 1.0, "page = %d" % pages[0])
        _set(doc, "failed", None, "page in (%d, %d)" % (pages[2], pages[1]))
        want_checked = sum(1 for _, p in chunks if p == pages[0])
        for check in (_listed(user_a, doc)["check"],):
            assert check["checked"] == want_checked
            assert check["total"] == len(chunks)
            assert check["failed_pages"] == sorted([pages[1], pages[2]])
            assert check["worker"] == "running"
        _set(doc, "checked", 1.0)
        assert _listed(user_a, doc)["check"]["state"] == "done"
        assert _listed(user_a, doc)["check"]["seconds_left"] is None
        # re-index resets the passages: the response carries a check object too
        r = client.post(f"/documents/{doc}/index", headers=auth(user_a[0])).json()
        assert r["check"]["total"] == len(_chunks(doc)) and r["check"]["state"] == "checking"
    finally:
        _delete(user_a, doc)


def test_failed_passages_counts_passages_not_pages(user_a):
    """The Library says "3 passages (pages X and Y)": the count is passages, the list is pages."""
    long_page = " ".join(f"Sentence {i} describes the long test page and its topic number {i} in detail." for i in range(30))  # fits one page (~450 tokens: 2+ passages)
    doc = _upload(user_a, long_page, *PAGES[:2], name="progress-failed.pdf")["id"]
    try:
        chunks = _chunks(doc)
        by_page: dict[int, list] = {}
        for cid, page in chunks:
            by_page.setdefault(page, []).append(cid)
        p1 = next(p for p, ids in sorted(by_page.items()) if len(ids) >= 2)
        p2 = next(p for p in sorted(by_page) if p != p1)
        failed = [*by_page[p1][:2], by_page[p2][0]]
        _set(doc, "failed", None, "id in (%s)" % ", ".join(f"'{c}'" for c in failed))
        check = _listed(user_a, doc)["check"]
        assert check["failed_passages"] == 3
        assert check["failed_pages"] == sorted([p1, p2])
        _set(doc, "checked", 1.0)
        check = _listed(user_a, doc)["check"]
        assert check["failed_passages"] == 0 and check["failed_pages"] == []
    finally:
        _delete(user_a, doc)


def test_state_off_when_the_judge_is_disabled(user_a, monkeypatch):
    doc = _upload(user_a, *PAGES)["id"]
    try:
        _set(doc, "failed", None, "page = 1")            # left over from a time the judge was on
        assert _listed(user_a, doc)["check"]["failed_pages"] == [1]
        monkeypatch.setattr(judge_worker, "enabled", lambda: False)
        monkeypatch.setattr(judge_worker, "status", lambda: "off_setting")
        c = _listed(user_a, doc)["check"]
        assert c["state"] == "off" and c["worker"] == "off_setting" and c["seconds_left"] is None
        # judge off: answers DO use those passages, so the Library must not say they are not used
        assert c["failed_pages"] == [] and c["failed_passages"] == 0
    finally:
        _delete(user_a, doc)


def test_no_estimate_with_fewer_than_3_judged_passages(user_a, monkeypatch):
    doc = _upload(user_a, *PAGES)["id"]
    try:
        _set(doc, "pending", None)
        monkeypatch.setattr(progress, "MIN_SAMPLES", 10**9)      # stands in for a table with < 3 judged chunks
        assert progress.estimate(doc) is None
        assert _listed(user_a, doc)["check"]["seconds_left"] is None
    finally:
        _delete(user_a, doc)


def test_the_formula_and_nothing_pending_means_none(user_a):
    doc = _upload(user_a, *PAGES)["id"]
    try:
        chunks = _chunks(doc)
        # three judged passages (fixed seconds, newest of the table), the rest pending
        for (cid, _), secs in zip(chunks[:3], (2.0, 3.0, 4.0)):
            with pool.connection() as conn:
                conn.execute("update chunks set judge_state = 'checked', judge_seconds = %s, "
                             "judge_checked_at = now() + interval '10 years' where id = %s", (secs, cid))
        pending = len(chunks) - 3
        _set(doc, "pending", None, "judge_seconds is null")
        assert pending >= 1
        import uuid
        queued_here = pending
        with pool.connection() as conn:
            ahead = conn.execute(
                "select count(*) from chunks c join documents d on d.id = c.document_id "
                "join documents me on me.id = %s where c.judge_state = 'pending' and d.status = 'indexed' "
                "and (d.created_at, d.id) < (me.created_at, me.id)", (doc,)).fetchone()[0]
        expected = math.ceil((queued_here + ahead) * _recent_mean())
        assert progress.estimate(uuid.UUID(doc)) == expected
        assert _listed(user_a, doc)["check"]["seconds_left"] == expected
        _set(doc, "checked", 1.0, "judge_seconds is null")
        assert progress.estimate(uuid.UUID(doc)) is None
    finally:
        _delete(user_a, doc)


def test_a_document_behind_another_gets_the_larger_estimate(user_a):
    first = _upload(user_a, *PAGES, name="first.pdf")["id"]
    time.sleep(0.01)
    second = _upload(user_a, *PAGES, name="second.pdf")["id"]
    try:
        seed = _chunks(first)[:3]
        for (cid, _), secs in zip(seed, (2.0, 3.0, 4.0)):
            with pool.connection() as conn:
                conn.execute("update chunks set judge_state = 'checked', judge_seconds = %s, "
                             "judge_checked_at = now() + interval '10 years' where id = %s", (secs, cid))
        import uuid
        a, b = progress.estimate(uuid.UUID(first)), progress.estimate(uuid.UUID(second))
        assert a is not None and b is not None and b > a
    finally:
        _delete(user_a, second)
        _delete(user_a, first)


def test_user_b_never_sees_user_a_documents_or_counts(user_a, user_b):
    doc_a = _upload(user_a, *PAGES, name="secret-a-name.pdf")["id"]
    time.sleep(0.01)
    doc_b = _upload(user_b, *PAGES, name="b.pdf")["id"]
    try:
        for (cid, _), secs in zip(_chunks(doc_b)[:3], (2.0, 3.0, 4.0)):
            with pool.connection() as conn:
                conn.execute("update chunks set judge_state = 'checked', judge_seconds = %s, "
                             "judge_checked_at = now() + interval '10 years' where id = %s", (secs, cid))
        # B cannot list A's workspace
        r = client.get(f"/workspaces/{user_a[1]}/documents", headers=auth(user_b[0]))
        assert r.status_code == 200 and r.json() == []
        # B's own list: only B's document, no trace of A's id, name or counts
        r = client.get(f"/workspaces/{user_b[1]}/documents", headers=auth(user_b[0]))
        body = r.text
        assert doc_a not in body and "secret-a-name" not in body
        mine = next(x for x in r.json() if x["id"] == doc_b)
        assert mine["check"]["total"] == len(_chunks(doc_b))      # B's own counts, never A's
        behind_a = mine["check"]["seconds_left"]
        # the queue is global: A's pending passages ahead of B's document make B's estimate larger, as a number only
        _set(doc_a, "checked", 1.0)
        assert behind_a is not None and behind_a > _listed(user_b, doc_b)["check"]["seconds_left"]
    finally:
        _delete(user_b, doc_b)
        _delete(user_a, doc_a)


def test_judge_off_the_list_runs_no_check_query(user_a, monkeypatch):
    """The judge is off by default: the Library must not pay database round trips per document for it."""
    docs = [_upload(user_a, PAGES[0], name=f"off-{i}.pdf")["id"] for i in range(2)]
    try:
        monkeypatch.setattr(judge_worker, "enabled", lambda: False)
        monkeypatch.setattr(judge_worker, "status", lambda: "off_setting")

        class NoQueries:
            def connection(self):
                raise AssertionError("progress queried the database with the judge off")

        monkeypatch.setattr(progress, "pool", NoQueries())   # the list endpoint has its own `pool` name
        for doc in docs:
            assert _listed(user_a, doc)["check"] == {
                "state": "off", "checked": 0, "total": 0, "failed_pages": [], "failed_passages": 0,
                "seconds_left": None, "worker": "off_setting",
            }
    finally:
        monkeypatch.undo()
        for doc in docs:
            _delete(user_a, doc)
