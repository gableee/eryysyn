"""A scanned PDF (pictures only, just page numbers as text) uploads and says "indexed", but holds nothing to read.
The Library must say so: the student would otherwise think the answer is simply not in the file."""

import os

import pytest

from app.api import documents
from tests.test_indexing import make_pdf
from tests.test_isolation import auth, client, login


@pytest.mark.parametrize("status, words, expected", [
    ("indexed", 8, False),                       # only page numbers
    ("indexed", documents.NO_TEXT_WORDS - 1, False),
    ("indexed", documents.NO_TEXT_WORDS, True),
    ("indexed", 5000, True),
    ("failed", 0, None),                         # not known: nothing was stored
    ("uploaded", 0, None),
])
def test_readable_only_for_an_indexed_document(status, words, expected):
    assert documents.readable(status, words) is expected


@pytest.fixture(scope="module")
def user_a():
    token = login(os.environ["TEST_USER_A_EMAIL"], os.environ["TEST_USER_A_PASSWORD"])
    return token, client.get("/workspaces", headers=auth(token)).json()[0]["id"]


def _upload(who, name, *pages):
    token, ws = who
    r = client.post(f"/workspaces/{ws}/documents", headers=auth(token),
                    files={"file": (name, make_pdf(*pages), "application/pdf")})
    assert r.status_code == 201
    return r.json()


def _listed(who, doc_id):
    token, ws = who
    return next(d for d in client.get(f"/workspaces/{ws}/documents", headers=auth(token)).json() if d["id"] == doc_id)


def test_a_pages_only_pdf_is_marked_unreadable_and_a_real_one_is_not(user_a):
    scanned = _upload(user_a, "scanned-readable-test.pdf", "1", "2", "3")
    real = _upload(user_a, "real-readable-test.pdf", *["Enzymes break down starch into simple sugars in the mouth. " * 3] * 3)
    try:
        assert scanned["status"] == "indexed" and scanned["readable"] is False       # the upload answer says it too
        assert real["status"] == "indexed" and real["readable"] is True
        assert _listed(user_a, scanned["id"])["readable"] is False
        assert _listed(user_a, real["id"])["readable"] is True
    finally:
        for doc in (scanned, real):
            client.delete(f"/documents/{doc['id']}", headers=auth(user_a[0]))
