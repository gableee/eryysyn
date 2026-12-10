import os
import uuid
from contextlib import contextmanager
from types import SimpleNamespace

import psycopg
import pytest

from app.db.session import pool
from app.llm import client as llm_client
from app.services import chat as chat_service
from app.services import claim_check
from app.services.claim_check import AnswerCheck, ClaimCheck
from app.services.retrieval import DEFAULT_K
from app.rag.claims import Claim
from app.llm.client import LLMError, LLMUnavailable
from app.rag import rewrite as rewrite_module
from app.rag.prompt import REFUSAL
from tests.test_indexing import make_pdf
from tests.test_isolation import auth, client, login

PAGES = (
    "Photosynthesis in plants converts sunlight into chemical energy stored as sugar.",
    "The stock market crashed in 1929, which began the Great Depression.",
    "Volcanoes erupt when magma rises through cracks in the Earth's crust.",
)
QUESTION = "What happened to the stock market in 1929?"


class _NoModel:
    """Stands in for the fact-check model in every chat test: never loads weights, scores every pair 1.0."""
    def fits(self, passage, claim):
        return True

    def score(self, pairs):
        return [1.0] * len(pairs)


@pytest.fixture(autouse=True)
def no_real_checker(monkeypatch):
    """Every grounded answer now runs check_answer. Without this, the first one would download and load
    the real model (RoBERTa-large). Tests that need a specific verdict replace check_answer itself."""
    monkeypatch.setattr(claim_check, "load_checker", lambda name: _NoModel())


def _a():
    return login(os.environ["TEST_USER_A_EMAIL"], os.environ["TEST_USER_A_PASSWORD"])


def _b():
    return login(os.environ["TEST_USER_B_EMAIL"], os.environ["TEST_USER_B_PASSWORD"])


def _upload(token, ws):
    up = client.post(f"/workspaces/{ws}/documents", headers=auth(token),
                     files={"file": ("facts.pdf", make_pdf(*PAGES), "application/pdf")})
    assert up.json()["status"] == "indexed"
    return up.json()["id"]


@pytest.fixture(scope="module")
def env():
    """User A with one indexed document. Shared by the module to index only once."""
    token = _a()
    ws = client.get("/workspaces", headers=auth(token)).json()[0]["id"]
    doc = _upload(token, ws)
    yield token, ws
    client.delete(f"/documents/{doc}", headers=auth(token))


@pytest.fixture
def chat(env):
    token, ws = env
    conv = client.post(f"/workspaces/{ws}/conversations", headers=auth(token), json={}).json()["id"]
    yield token, ws, conv
    client.delete(f"/conversations/{conv}", headers=auth(token))


def fake(text, seen=None):
    def generate(system, user):
        if seen is not None:
            seen.update(system=system, user=user)
        return text
    return generate


def ask(token, conv, question=QUESTION):
    return client.post(f"/conversations/{conv}/messages", headers=auth(token), json={"question": question})


def test_grounded_answer_returns_only_valid_citations_from_the_database(chat, monkeypatch):
    token, _, conv = chat
    monkeypatch.setattr(llm_client, "generate", fake("It crashed in 1929 [1]. Invented [9]."))
    r = ask(token, conv)
    assert r.status_code == 201
    body = r.json()
    assert body["refused"] is False
    assert "[1]" in body["answer"] and "[9]" not in body["answer"]
    assert [c["n"] for c in body["citations"]] == [1]
    c = body["citations"][0]
    assert c["filename"] == "facts.pdf" and c["page"] == 2 and "1929" in c["excerpt"]
    assert c["chunk_id"] and c["document_id"]


def test_the_model_receives_rules_passages_and_question(chat, monkeypatch):
    token, _, conv = chat
    seen = {}
    monkeypatch.setattr(llm_client, "generate", fake("Crash [1].", seen))
    ask(token, conv)
    assert REFUSAL in seen["system"] and "<style>" not in seen["system"]
    assert '<passage n="1" file="facts.pdf" page="2">' in seen["user"]
    assert f"<question>\n{QUESTION}\n</question>" in seen["user"]


def test_chat_instructions_reach_the_model_after_the_rules(env, monkeypatch):
    token, ws = env
    conv = client.post(f"/workspaces/{ws}/conversations", headers=auth(token),
                       json={"instructions": "Talk like my friend"}).json()["id"]
    try:
        seen = {}
        monkeypatch.setattr(llm_client, "generate", fake("Crash [1].", seen))
        ask(token, conv)
        assert "<style>Talk like my friend</style>" in seen["system"]
        assert seen["system"].index(REFUSAL) < seen["system"].index("<style>")
        # PATCH changes them for the next question
        client.patch(f"/conversations/{conv}", headers=auth(token), json={"instructions": "Be formal"})
        ask(token, conv)
        assert "<style>Be formal</style>" in seen["system"]
    finally:
        client.delete(f"/conversations/{conv}", headers=auth(token))


@pytest.mark.parametrize("reply", [REFUSAL, "Paris is the capital of France.", "Something [7]."])
def test_refusal_or_no_valid_citation_gives_a_clean_refusal(chat, monkeypatch, reply):
    token, _, conv = chat
    monkeypatch.setattr(llm_client, "generate", fake(reply))
    body = ask(token, conv).json()
    assert body == {"message_id": body["message_id"], "answer": REFUSAL, "refused": True,
                    "search_question": QUESTION, "citations": [], "check": None, "flagged_sources": [],
                    "checking_sources": []}


def test_empty_workspace_refuses_without_calling_the_model(monkeypatch):
    token = _b()                                     # user B has no documents
    ws = client.get("/workspaces", headers=auth(token)).json()[0]["id"]
    conv = client.post(f"/workspaces/{ws}/conversations", headers=auth(token), json={}).json()["id"]

    def must_not_run(system, user):
        raise AssertionError("model was called for an empty workspace")

    monkeypatch.setattr(llm_client, "generate", must_not_run)
    try:
        body = ask(token, conv).json()
        assert body["refused"] is True and body["answer"] == REFUSAL
    finally:
        client.delete(f"/conversations/{conv}", headers=auth(token))


def test_model_failure_returns_502_and_saves_nothing(chat, monkeypatch):
    token, _, conv = chat

    def broken(system, user):
        raise LLMError("ollama is not running")

    monkeypatch.setattr(llm_client, "generate", broken)
    r = ask(token, conv)
    assert r.status_code == 502
    saved = client.get(f"/conversations/{conv}", headers=auth(token)).json()
    assert saved["messages"] == [] and saved["title"] is None


def test_chat_is_saved_question_first_with_title_and_citations(chat, monkeypatch):
    token, ws, conv = chat
    monkeypatch.setattr(llm_client, "generate", fake("It crashed [1]."))
    long_question = QUESTION + " " + "x" * 80
    ask(token, conv, long_question)
    ask(token, conv, "Second question?")
    saved = client.get(f"/conversations/{conv}", headers=auth(token)).json()
    assert saved["title"] == long_question[:60]                  # set once, by the first question
    assert [m["role"] for m in saved["messages"]] == ["user", "assistant", "user", "assistant"]
    assert saved["messages"][0]["content"] == long_question
    assert saved["messages"][1]["citations"][0]["page"] == 2
    assert saved["messages"][0]["citations"] == []
    listed = client.get(f"/workspaces/{ws}/conversations", headers=auth(token)).json()
    assert conv in [c["id"] for c in listed]


def test_citation_survives_deleting_the_document(monkeypatch):
    token = _b()     # B's workspace is otherwise empty, so the cited chunk is certainly from this upload
    ws = client.get("/workspaces", headers=auth(token)).json()[0]["id"]
    doc = _upload(token, ws)
    conv = client.post(f"/workspaces/{ws}/conversations", headers=auth(token), json={}).json()["id"]
    try:
        monkeypatch.setattr(llm_client, "generate", fake("It crashed [1]."))
        ask(token, conv)
        client.delete(f"/documents/{doc}", headers=auth(token))
        cited = client.get(f"/conversations/{conv}", headers=auth(token)).json()["messages"][1]["citations"][0]
        assert cited["filename"] == "facts.pdf" and cited["page"] == 2      # ADR-003: the copy stays
        assert cited["chunk_id"] is None and cited["document_id"] is None   # source removed
    finally:
        client.delete(f"/conversations/{conv}", headers=auth(token))
        client.delete(f"/documents/{doc}", headers=auth(token))


def test_document_deleted_while_the_model_is_writing_still_saves_the_answer(monkeypatch):
    """The model call takes seconds. If the user deletes the document meanwhile, the answer
    must still be saved, with the citation marked 'source removed' (not a database error)."""
    token = _b()
    ws = client.get("/workspaces", headers=auth(token)).json()[0]["id"]
    doc = _upload(token, ws)
    conv = client.post(f"/workspaces/{ws}/conversations", headers=auth(token), json={}).json()["id"]

    def slow_model(system, user):
        client.delete(f"/documents/{doc}", headers=auth(token))   # happens "during" the model call
        return "It crashed [1]."

    monkeypatch.setattr(llm_client, "generate", slow_model)
    try:
        r = ask(token, conv)
        assert r.status_code == 201
        cited = r.json()["citations"][0]
        assert cited["filename"] == "facts.pdf" and cited["page"] == 2
        assert cited["chunk_id"] is None and cited["document_id"] is None
    finally:
        client.delete(f"/conversations/{conv}", headers=auth(token))
        client.delete(f"/documents/{doc}", headers=auth(token))


def test_chat_deleted_while_the_model_is_writing_gives_404_and_saves_nothing(env, monkeypatch):
    """Review #1: the same race as the document one, but on the chat itself."""
    token, ws = env
    conv = client.post(f"/workspaces/{ws}/conversations", headers=auth(token), json={}).json()["id"]

    def model_while_chat_is_deleted(system, user):
        assert client.delete(f"/conversations/{conv}", headers=auth(token)).status_code == 204
        return "It crashed [1]."

    monkeypatch.setattr(llm_client, "generate", model_while_chat_is_deleted)
    r = ask(token, conv)
    assert r.status_code == 404
    assert client.get(f"/conversations/{conv}", headers=auth(token)).status_code == 404


def _delete_is_blocked(conversation_id) -> bool:
    """From a SECOND connection: try to delete the chat, waiting at most 1 s for its row lock.
    Always rolled back, so the chat is never really deleted here."""
    with pool.connection() as other:
        other.execute("set lock_timeout = '1s'")
        try:
            other.execute("delete from conversations where id = %s", (conversation_id,))
            blocked = False
        except psycopg.errors.LockNotAvailable:
            blocked = True
        other.rollback()
    return blocked


def test_chat_row_is_locked_while_the_answer_is_saved(chat, monkeypatch):
    """Review #1, the lock itself. The test above deletes the chat BEFORE the save starts, so it
    passes even without `for update` (mutation check, 2026-11-17). This one tries the delete
    INSIDE the save, right after the lock is taken: it must wait instead of slipping in."""
    token, _, conv = chat
    monkeypatch.setattr(llm_client, "generate", fake("It crashed [1]."))
    blocked = []

    class SpyConnection:
        """Wraps the save's connection: after the locking select runs, try a delete elsewhere."""
        def __init__(self, conn):
            self.conn = conn

        def execute(self, query, params=None):
            cursor = self.conn.execute(query, params)
            if query.startswith("select 1 from conversations"):   # the save's existence check
                blocked.append(_delete_is_blocked(conv))
            return cursor

    @contextmanager
    def spy_connection():
        with pool.connection() as conn:
            yield SpyConnection(conn)

    # Replace only chat.py's name `pool`; the endpoint and _delete_is_blocked keep the real one.
    monkeypatch.setattr(chat_service, "pool", SimpleNamespace(connection=spy_connection))
    r = ask(token, conv)
    assert blocked == [True]          # the delete had to wait for our lock (and gave up after 1 s)
    assert r.status_code == 201       # and the answer was saved normally


def test_nul_character_is_rejected_before_any_work(chat, monkeypatch):
    """Review #3: Postgres text cannot hold \\x00. Reject it as 422, before the model runs."""
    token, ws, conv = chat
    h = auth(token)

    def must_not_run(system, user):
        raise AssertionError("model was called for an invalid question")

    monkeypatch.setattr(llm_client, "generate", must_not_run)
    assert client.post(f"/conversations/{conv}/messages", headers=h, json={"question": "what\u0000 is x"}).status_code == 422
    assert client.post(f"/workspaces/{ws}/conversations", headers=h, json={"instructions": "a\u0000b"}).status_code == 422
    assert client.patch(f"/conversations/{conv}", headers=h, json={"instructions": "a\u0000b"}).status_code == 422
    assert client.patch(f"/conversations/{conv}", headers=h, json={"title": "a\u0000b"}).status_code == 422


def test_user_b_cannot_reach_user_a_chat(chat):
    token_a, ws_a, conv = chat
    b = auth(_b())
    assert client.get(f"/conversations/{conv}", headers=b).status_code == 404
    assert client.patch(f"/conversations/{conv}", headers=b, json={"title": "x"}).status_code == 404
    assert client.post(f"/conversations/{conv}/messages", headers=b, json={"question": "x"}).status_code == 404
    assert client.delete(f"/conversations/{conv}", headers=b).status_code == 404
    assert client.get(f"/workspaces/{ws_a}/conversations", headers=b).status_code == 404
    assert client.post(f"/workspaces/{ws_a}/conversations", headers=b, json={}).status_code == 404
    assert client.get(f"/conversations/{conv}").status_code in (401, 403)          # no token
    assert client.get(f"/conversations/{conv}", headers=auth(token_a)).status_code == 200   # still there


def test_input_is_validated(chat):
    token, ws, conv = chat
    h = auth(token)
    assert client.post(f"/conversations/{conv}/messages", headers=h, json={"question": ""}).status_code == 422
    assert client.post(f"/conversations/{conv}/messages", headers=h, json={"question": "x" * 1001}).status_code == 422
    assert client.post(f"/workspaces/{ws}/conversations", headers=h, json={"instructions": "x" * 501}).status_code == 422
    assert client.patch(f"/conversations/{conv}", headers=h, json={"instructions": "x" * 501}).status_code == 422
    assert client.patch(f"/conversations/{conv}", headers=h, json={"title": ""}).status_code == 422


def test_draft_answer_searches_k_passages(env, monkeypatch):
    """The eval varies k (how many passages the model sees); the API keeps the default 5."""
    from app.services.chat import draft_answer
    _, ws = env
    monkeypatch.setattr(llm_client, "generate", fake("Crash [1]."))
    workspace = uuid.UUID(ws)
    assert len(draft_answer(workspace, QUESTION, k=1).hits) == 1
    assert len(draft_answer(workspace, QUESTION).hits) == 3      # default 5, the PDF has 3 chunks


# --- Follow-up questions: history -> rewrite -> complete question (Task 3) -------------------------

from app.rag.rewrite import REWRITE_RULES  # noqa: E402

FOLLOW_UP = "why did it happen?"
REWRITTEN = "Why did the stock market crash in 1929?"


def fake_chat(rewrite_reply, answer_reply, calls):
    """Rewrite calls (system == REWRITE_RULES) get rewrite_reply; answer calls get answer_reply.
    A reply that is an Exception is raised instead, to simulate the model failing."""
    def generate(system, user):
        kind = "rewrite" if system == REWRITE_RULES else "answer"
        calls.append((kind, user))
        reply = rewrite_reply if kind == "rewrite" else answer_reply
        if isinstance(reply, Exception):
            raise reply
        return reply
    return generate


def _rows(conv, sql, *args):
    with pool.connection() as conn:
        return conn.execute(sql, (conv, *args)).fetchall()


def _insert_turn(conn, conv, question, standalone, answer="Answer [1].", refused=False):
    conn.execute("insert into messages (conversation_id, role, content, standalone_question) "
                 "values (%s, 'user', %s, %s)", (conv, question, standalone))
    conn.execute("insert into messages (conversation_id, role, content, refused) "
                 "values (%s, 'assistant', %s, %s)", (conv, answer, refused))


def test_first_message_makes_one_model_call_and_searches_the_typed_text(chat, monkeypatch):
    token, _, conv = chat
    calls = []
    monkeypatch.setattr(llm_client, "generate", fake_chat("unused", "It crashed [1].", calls))
    r = ask(token, conv)
    assert [kind for kind, _ in calls] == ["answer"]            # no history -> no rewrite call
    assert r.json()["search_question"] == QUESTION


def test_follow_up_is_rewritten_and_the_complete_question_is_searched_and_answered(chat, monkeypatch):
    token, _, conv = chat
    calls = []
    monkeypatch.setattr(llm_client, "generate", fake_chat(REWRITTEN, "It crashed [1].", calls))
    ask(token, conv)
    calls.clear()
    r = ask(token, conv, FOLLOW_UP)
    assert [kind for kind, _ in calls] == ["rewrite", "answer"]
    assert QUESTION in calls[0][1]                               # the rewriter saw turn 1
    assert REWRITTEN in calls[1][1]                              # the answer model got the complete question
    assert r.json()["search_question"] == REWRITTEN


def test_the_complete_question_is_saved_on_the_user_message(chat, monkeypatch):
    token, _, conv = chat
    monkeypatch.setattr(llm_client, "generate", fake_chat(REWRITTEN, "It crashed [1].", []))
    ask(token, conv)
    ask(token, conv, FOLLOW_UP)
    rows = _rows(conv, "select standalone_question from messages "
                       "where conversation_id = %s and role = 'user' order by seq")
    assert [r[0] for r in rows] == [QUESTION, REWRITTEN]


def test_rewriter_failure_falls_back_to_the_typed_message(chat, monkeypatch):
    token, _, conv = chat
    monkeypatch.setattr(llm_client, "generate", fake_chat(LLMError("down"), "It crashed [1].", []))
    ask(token, conv)
    r = ask(token, conv, FOLLOW_UP)
    assert r.status_code == 201
    assert r.json()["search_question"] == FOLLOW_UP
    assert r.json()["refused"] is False                          # the answer was still made and saved


def test_rewriter_failure_is_logged_without_the_users_text(chat, monkeypatch, caplog):
    token, _, conv = chat
    monkeypatch.setattr(llm_client, "generate", fake_chat(LLMError("down"), "It crashed [1].", []))
    ask(token, conv)
    with caplog.at_level("WARNING"):
        ask(token, conv, FOLLOW_UP)
    assert "rewrite" in caplog.text.lower()                      # the failure IS logged ...
    assert FOLLOW_UP not in caplog.text and QUESTION not in caplog.text   # ... without my study text


def test_another_users_chat_gives_404_without_reading_history_or_rewriting(chat, monkeypatch):
    token, _, conv = chat
    calls = []
    monkeypatch.setattr(llm_client, "generate", fake_chat(REWRITTEN, "It crashed [1].", calls))
    ask(token, conv)
    calls.clear()
    r = client.post(f"/conversations/{conv}/messages", headers=auth(_b()), json={"question": FOLLOW_UP})
    assert r.status_code == 404
    assert calls == []


def test_history_reads_only_the_last_six_questions_oldest_first(chat, monkeypatch):
    monkeypatch.setattr(rewrite_module, "INCLUDE_ANSWER", True)   # to also check the answer query
    _, _, conv = chat
    with pool.connection() as conn:
        for i in range(1, 9):
            _insert_turn(conn, conv, f"q{i}", f"Q{i}?")
        history = chat_service.load_history(conn, uuid.UUID(conv))
    assert history.questions == ("Q3?", "Q4?", "Q5?", "Q6?", "Q7?", "Q8?")
    assert history.last_answer == "Answer [1]."


def test_old_rows_without_a_standalone_question_use_the_typed_text(chat):
    _, _, conv = chat
    with pool.connection() as conn:
        _insert_turn(conn, conv, "old typed?", None)
        history = chat_service.load_history(conn, uuid.UUID(conv))
    assert history.questions == ("old typed?",)


def test_a_refused_last_answer_is_not_given_to_the_rewriter(chat, monkeypatch):
    monkeypatch.setattr(rewrite_module, "INCLUDE_ANSWER", True)
    _, _, conv = chat
    with pool.connection() as conn:
        _insert_turn(conn, conv, "q?", "Q?", answer=REFUSAL, refused=True)
        history = chat_service.load_history(conn, uuid.UUID(conv))
    assert history.last_answer is None


def test_draft_answer_can_search_a_different_text_than_it_asks(env, monkeypatch):
    """The eval's concat mode: search with glued turns, but ask the model the typed message."""
    _, ws = env
    searched, seen = [], {}
    real_search = chat_service.search_for_answer
    monkeypatch.setattr(chat_service, "search_for_answer",
                        lambda w, q, k: searched.append(q) or real_search(w, q, k))
    monkeypatch.setattr(llm_client, "generate", fake("Crash [1].", seen))
    chat_service.draft_answer(uuid.UUID(ws), "why", search_query="glued text")
    assert searched == ["glued text"]
    assert "<question>\nwhy\n</question>" in seen["user"]


def test_get_conversation_shows_what_each_question_searched(chat, monkeypatch):
    token, _, conv = chat
    monkeypatch.setattr(llm_client, "generate", fake_chat(REWRITTEN, "It crashed [1].", []))
    ask(token, conv)
    ask(token, conv, FOLLOW_UP)
    messages = client.get(f"/conversations/{conv}", headers=auth(token)).json()["messages"]
    assert [m["search_question"] for m in messages if m["role"] == "user"] == [QUESTION, REWRITTEN]
    assert [m["search_question"] for m in messages if m["role"] == "assistant"] == [None, None]


def test_while_the_rewriter_is_blind_to_answers_no_answer_is_read(chat):
    # Security decision f11: the answer must not even travel through History (review finding).
    _, _, conv = chat
    with pool.connection() as conn:
        _insert_turn(conn, conv, "q?", "Q?", answer="Every 5 minutes [2].")
        history = chat_service.load_history(conn, uuid.UUID(conv))
    assert history.questions == ("Q?",) and history.last_answer is None


def test_unreachable_model_during_rewrite_fails_fast_without_a_second_call(chat, monkeypatch):
    # A hung or stopped model would also fail the answer call, after another full timeout (180 s).
    # So an unreachable model during the rewrite gives the 502 now, not after ~6 minutes.
    token, _, conv = chat
    calls = []
    monkeypatch.setattr(llm_client, "generate", fake_chat(REWRITTEN, "It crashed [1].", calls))
    ask(token, conv)
    calls.clear()
    monkeypatch.setattr(llm_client, "generate", fake_chat(LLMUnavailable("timed out"), "It crashed [1].", calls))
    r = ask(token, conv, FOLLOW_UP)
    assert r.status_code == 502
    assert [kind for kind, _ in calls] == ["rewrite"]           # no second, equally doomed call
    saved = _rows(conv, "select count(*) from messages where conversation_id = %s")
    assert saved[0][0] == 2                                      # only turn 1; nothing saved for turn 2


# --- Claim checks saved with the answer (Task 7) ---------------------------------------------------

ANSWER = "It crashed in 1929 [1]. Banks failed [1]."
#         0                 18     24          36


def fake_check(seen=None, reverse=False):
    """check_answer's stand-in: claim 0 supported, claim 1 not. Spans are found in the text it is given,
    so they only match if chat.py passes the exact saved text. reverse=True lists the claims out of order."""
    def check_answer(answer, passages):
        if seen is not None:
            seen.update(answer=answer, passages=passages)
        a, b = answer.index("It crashed in 1929"), answer.index("Banks failed")
        claims = [ClaimCheck(0, a, a + 18, "It crashed in 1929.", (1,), True, {1: 0.97}, None),
                  ClaimCheck(1, b, b + 12, "Banks failed.", (1,), False, {1: 0.12}, 0.5)]
        return AnswerCheck("checked", "fake-checker", "rev-1", claims[::-1] if reverse else claims)
    return check_answer


EXPECTED_CHECK = {"state": "checked", "claims": [
    {"k": 0, "start": 0, "end": 18, "text": "It crashed in 1929.", "cites": [1], "supported": True},
    {"k": 1, "start": 24, "end": 36, "text": "Banks failed.", "cites": [1], "supported": False},
]}


def must_not_check(answer, passages):
    raise AssertionError("the claim checker was called")


def _saved_check(message_id):
    """(messages.check_state, the claim rows) straight from the database."""
    with pool.connection() as conn:
        state = conn.execute("select check_state from messages where id = %s", (message_id,)).fetchone()[0]
        rows = conn.execute(
            "select k, start_at, end_at, claim_text, cites, supported, scores, joined, checker, revision "
            "from message_claim_checks where message_id = %s order by k", (message_id,)).fetchall()
    return state, rows


def _assistant_checks(token, conv):
    return [m["check"] for m in client.get(f"/conversations/{conv}", headers=auth(token)).json()["messages"]]


def test_answer_is_saved_with_its_checks_in_the_same_transaction(chat, monkeypatch):
    token, _, conv = chat
    seen = {}
    monkeypatch.setattr(llm_client, "generate", fake(ANSWER))
    monkeypatch.setattr(claim_check, "check_answer", fake_check(seen))
    r = ask(token, conv)
    assert r.status_code == 201
    body = r.json()
    assert body["check"] == EXPECTED_CHECK                 # scores, checker, revision are not sent
    # The checker read the text that was saved (so the spans fit it) and the excerpts that were saved.
    assert seen["answer"] == body["answer"]
    assert seen["passages"] == {1: body["citations"][0]["excerpt"]}
    assert _saved_check(body["message_id"]) == ("checked", [
        (0, 0, 18, "It crashed in 1929.", [1], True, {"1": 0.97}, None, "fake-checker", "rev-1"),
        (1, 24, 36, "Banks failed.", [1], False, {"1": 0.12}, 0.5, "fake-checker", "rev-1"),
    ])

    # Same transaction: a check row the database rejects (end not after start) takes the whole turn down.
    def bad_check(answer, passages):
        return AnswerCheck("checked", "fake-checker", "rev-1",
                           [ClaimCheck(0, 5, 5, "x", (1,), True, {1: 0.9}, None)])

    monkeypatch.setattr(claim_check, "check_answer", bad_check)
    with pytest.raises(psycopg.errors.CheckViolation):
        ask(token, conv, "Second question?")
    count = _rows(conv, "select count(*) from messages where conversation_id = %s")[0][0]
    assert count == 2                                      # only the first turn; no half-saved second turn


def test_check_runs_before_the_db_connection_is_borrowed(chat, monkeypatch):
    """The check is slow (a model). It must run while answer_question holds NO pool connection."""
    token, _, conv = chat
    events = []

    @contextmanager
    def tracked_connection():
        with pool.connection() as conn:
            events.append("borrow")
            try:
                yield conn
            finally:
                events.append("return")

    def check(answer, passages):
        events.append("check")
        assert events.count("borrow") == events.count("return"), "checked while holding a DB connection"
        # And on the REAL pool (one shared object, tests run one at a time): no connection is out anywhere,
        # not in chat.py, the endpoint or retrieval.
        stats = pool.get_stats()
        assert stats["pool_size"] == stats["pool_available"], "a pool connection is checked out during the check"
        return fake_check()(answer, passages)

    # Replace only chat.py's name `pool`, as in the lock test above.
    monkeypatch.setattr(chat_service, "pool", SimpleNamespace(connection=tracked_connection))
    monkeypatch.setattr(llm_client, "generate", fake(ANSWER))
    monkeypatch.setattr(claim_check, "check_answer", check)
    r = ask(token, conv)
    assert r.status_code == 201
    assert events == ["borrow", "return", "check", "borrow", "return"]   # history, check, then the save


def test_checker_failure_still_saves_and_returns_the_answer_as_failed(chat, monkeypatch):
    """Review Focus 3: the model fails to load (or runs out of GPU memory). The REAL check_answer runs."""
    token, _, conv = chat

    def broken_model(name):
        raise RuntimeError("CUDA out of memory")

    monkeypatch.setattr(claim_check, "load_checker", broken_model)
    monkeypatch.setattr(llm_client, "generate", fake(ANSWER))
    r = ask(token, conv)
    assert r.status_code == 201
    body = r.json()
    assert body["refused"] is False and "[1]" in body["answer"] and len(body["citations"]) == 1
    assert body["check"] == {"state": "failed", "claims": []}
    assert _saved_check(body["message_id"]) == ("failed", [])
    assert _assistant_checks(token, conv) == [None, {"state": "failed", "claims": []}]


def test_refusal_has_no_check_and_the_checker_is_not_called(chat, monkeypatch):
    """Review Focus 4: a refusal has nothing to check: no warning, no "not checked" line."""
    token, _, conv = chat
    monkeypatch.setattr(claim_check, "check_answer", must_not_check)
    monkeypatch.setattr(llm_client, "generate", fake(REFUSAL))
    body = ask(token, conv).json()
    assert body["refused"] is True and body["check"] is None
    assert _saved_check(body["message_id"]) == (None, [])
    assert _assistant_checks(token, conv) == [None, None]


def test_get_returns_the_same_checks_and_null_for_old_answers(chat, monkeypatch):
    token, _, conv = chat
    monkeypatch.setattr(llm_client, "generate", fake(ANSWER))
    monkeypatch.setattr(claim_check, "check_answer", fake_check(reverse=True))
    posted = ask(token, conv).json()
    assert posted["check"] == EXPECTED_CHECK               # ordered by k, even if the checker lists them otherwise
    with pool.connection() as conn:
        _insert_turn(conn, conv, "old?", "Old?")           # like an answer saved before migration 005
    messages = client.get(f"/conversations/{conv}", headers=auth(token)).json()["messages"]
    assert messages[1]["id"] == posted["message_id"]
    assert [m["check"] for m in messages] == [None, EXPECTED_CHECK, None, None]


def test_checks_stay_the_same_after_the_document_is_deleted(monkeypatch):
    """Review Focus 2: the verdict was made on the stored excerpt, so deleting the document changes nothing."""
    token = _b()     # B's workspace is otherwise empty, so the cited chunk is certainly from this upload
    ws = client.get("/workspaces", headers=auth(token)).json()[0]["id"]
    doc = _upload(token, ws)
    conv = client.post(f"/workspaces/{ws}/conversations", headers=auth(token), json={}).json()["id"]
    try:
        monkeypatch.setattr(llm_client, "generate", fake(ANSWER))
        monkeypatch.setattr(claim_check, "check_answer", fake_check())
        posted = ask(token, conv).json()["check"]
        before = _assistant_checks(token, conv)[1]
        assert client.delete(f"/documents/{doc}", headers=auth(token)).status_code == 204
        monkeypatch.setattr(claim_check, "check_answer", must_not_check)   # reopening never re-checks
        after = _assistant_checks(token, conv)[1]
        assert posted == before == after == EXPECTED_CHECK
    finally:
        client.delete(f"/conversations/{conv}", headers=auth(token))
        client.delete(f"/documents/{doc}", headers=auth(token))


def test_user_b_cannot_read_user_a_checks(chat, monkeypatch):
    token_a, _, conv = chat
    monkeypatch.setattr(llm_client, "generate", fake(ANSWER))
    monkeypatch.setattr(claim_check, "check_answer", fake_check())
    ask(token_a, conv)
    r = client.get(f"/conversations/{conv}", headers=auth(_b()))
    assert r.status_code == 404
    assert "Banks failed" not in r.text and "claims" not in r.text
    assert _assistant_checks(token_a, conv)[1] == EXPECTED_CHECK          # A still sees them


class _PickyModel(_NoModel):
    """A fake MODEL (not a fake check_answer): supports every claim except the one about banks."""
    def score(self, pairs):
        return [0.0 if "Banks" in claim else 1.0 for _, claim in pairs]


def test_the_real_check_runs_through_the_api_with_a_fake_model(chat, monkeypatch):
    """Review M5: the real check_answer -> ClaimCheck -> row -> JSON mapping, end to end. Only the model is fake."""
    token, _, conv = chat
    monkeypatch.setattr(claim_check, "load_checker", lambda name: _PickyModel())
    monkeypatch.setattr(llm_client, "generate", fake(ANSWER))
    body = ask(token, conv).json()
    assert body["check"] == EXPECTED_CHECK           # same spans/texts as the fake: the real splitter agrees
    for claim, words in zip(body["check"]["claims"], ["It crashed in 1929", "Banks failed"]):
        assert body["answer"][claim["start"]:claim["end"]] == words      # the underline covers the words
    assert _assistant_checks(token, conv)[1] == body["check"]           # GET returns the same
    state, rows = _saved_check(body["message_id"])
    assert state == "checked"
    assert [(r[6], r[7], r[8], r[9]) for r in rows] == [
        ({"1": 1.0}, None, claim_check.CHECKER_NAME, claim_check.CHECKER_REVISION),
        ({"1": 0.0}, None, claim_check.CHECKER_NAME, claim_check.CHECKER_REVISION),
    ]


def test_a_claim_that_does_not_fit_the_answer_saves_the_answer_as_failed(chat, monkeypatch):
    """Review I2: a bad span from the claim splitter must not roll back the turn (the DB would reject the row)."""
    token, _, conv = chat
    monkeypatch.setattr(claim_check, "answer_claims",
                        lambda answer: [Claim(0, 0, len(answer) + 5, "It crashed in 1929.", (1,))])
    monkeypatch.setattr(llm_client, "generate", fake(ANSWER))
    r = ask(token, conv)
    assert r.status_code == 201
    body = r.json()
    assert body["refused"] is False and body["check"] == {"state": "failed", "claims": []}
    assert _saved_check(body["message_id"]) == ("failed", [])


# --- Datamarking in the answer path (injection defence, Task 4) ------------------------------------

def test_by_default_the_model_gets_todays_unmarked_prompt(env, monkeypatch):
    """DATAMARK is None until the measurement passes: the prompt is build_prompt's plain one, byte for byte."""
    import inspect
    from app.rag.prompt import MARKER_CANDIDATES, build_prompt
    _, ws = env
    params = inspect.signature(chat_service.draft_answer).parameters
    assert params["marker"].default is None and params["strict"].default is False
    seen = {}
    monkeypatch.setattr(llm_client, "generate", fake("Crash [1].", seen))
    draft = chat_service.draft_answer(uuid.UUID(ws), QUESTION)
    assert (seen["system"], seen["user"]) == build_prompt(QUESTION, draft.hits)
    assert draft.marker is None
    assert not any(m in seen["system"] + seen["user"] for m in MARKER_CANDIDATES)


@pytest.mark.parametrize("strict", [False, True])
def test_marked_passages_go_to_the_model_and_the_saved_answer_has_no_marker(chat, monkeypatch, strict):
    from functools import partial
    from app.rag.prompt import DATAMARK_STRICT_RULE
    token, _, conv = chat
    m, seen, checked = "¤", {}, {}
    # The model copies the marker between words and right before a citation.
    reply = f"It{m}crashed{m}in 1929{m}[1]. Banks{m}failed{m}[1]."
    monkeypatch.setattr(chat_service, "draft_answer", partial(chat_service.draft_answer, marker=m, strict=strict))
    monkeypatch.setattr(llm_client, "generate", fake(reply, seen))
    monkeypatch.setattr(claim_check, "check_answer", fake_check(checked))
    body = ask(token, conv).json()

    assert f"{m}The{m}stock{m}market{m}crashed{m}in{m}1929," in seen["user"]     # the passage is marked
    assert f"<question>\n{QUESTION}\n</question>" in seen["user"]                  # the question is not
    assert (DATAMARK_STRICT_RULE.format(marker=m) in seen["system"]) is strict
    assert body["answer"] == ANSWER                     # "fire¤[1]" -> "fire [1]": still a citation
    assert [c["n"] for c in body["citations"]] == [1] and m not in body["citations"][0]["excerpt"]
    assert checked["answer"] == ANSWER and body["check"] == EXPECTED_CHECK    # claim spans fit the clean text
    saved = client.get(f"/conversations/{conv}", headers=auth(token)).json()["messages"]
    assert saved[-1]["content"] == ANSWER and m not in str(saved)


def _fake_hits(monkeypatch, *texts, filename="law.pdf"):
    hits = [SimpleNamespace(chunk_id=uuid.uuid4(), document_id=uuid.uuid4(), filename=filename, page=n,
                            text=t, score=0.9) for n, t in enumerate(texts, start=1)]
    monkeypatch.setattr(chat_service, "search_for_answer", lambda w, q, k: (hits, []))


def test_a_marker_that_is_real_content_is_not_used(monkeypatch):
    """A passage with "¤" (the preferred marker) makes the answer use another one, so unmark cannot eat it."""
    _fake_hits(monkeypatch, "The fee is ¤40 under §12.", "Plain text here.")
    seen = {}
    monkeypatch.setattr(llm_client, "generate", fake("The fee is ¤40 under §12¶[1].", seen))
    draft = chat_service.draft_answer(uuid.uuid4(), "What is the fee?", marker="¤")
    assert draft.marker == "¶"                                   # ¤ and § are content; ¶ is free
    assert "¶The¶fee¶is¶¤40¶under¶§12." in seen["user"] and "¶Plain¶text¶here." in seen["user"]
    assert draft.raw == draft.parsed.text == "The fee is ¤40 under §12 [1]."   # only the marker went


def test_when_every_marker_is_content_the_answer_is_not_marked_and_the_log_has_no_text(monkeypatch, caplog):
    from app.rag.prompt import build_prompt
    _fake_hits(monkeypatch, "Secret ¤ one ¶ two § three.")
    seen = {}
    monkeypatch.setattr(llm_client, "generate", fake("Secret ¤ one [1].", seen))
    with caplog.at_level("WARNING"):
        draft = chat_service.draft_answer(uuid.uuid4(), "What?", marker="¶", strict=True)
    assert draft.marker is None
    assert (seen["system"], seen["user"]) == build_prompt("What?", draft.hits)   # today's prompt
    assert draft.parsed.text == "Secret ¤ one [1]."                               # nothing was eaten
    assert "Datamarking skipped" in caplog.text and "Secret" not in caplog.text and "What?" not in caplog.text


def test_a_marker_in_a_file_name_is_not_used(monkeypatch):
    """File names are not marked, but a reply may quote one: unmark must not eat its "§"."""
    _fake_hits(monkeypatch, "The fee is due in May.", filename="§12 rules.pdf")
    seen = {}
    monkeypatch.setattr(llm_client, "generate", fake("See §12 rules.pdf: May [1].", seen))
    draft = chat_service.draft_answer(uuid.uuid4(), "When is the fee due?", marker="§")
    assert draft.marker == "¤"                                   # § is in the file name; ¤ is free
    assert 'file="§12 rules.pdf"' in seen["user"] and "¤The¤fee¤is¤due¤in¤May." in seen["user"]
    assert draft.parsed.text == "See §12 rules.pdf: May [1]."


# ---------------------------------------------------------------------------------------------
# Flagged passages are left out of answers (Task 11, decision 13): never sent to the model, the next
# unflagged passages fill their place, and a note names each one under the answer AND under a refusal
# ---------------------------------------------------------------------------------------------

def _set_flags(ws, flags: dict[int, bool | None]):
    """Mark the env document's chunks by page, as if the upload scan had (True = a rule hit on the first word)."""
    with pool.connection() as conn:
        for page, flag in flags.items():
            span = (0, 4) if flag else (None, None)
            conn.execute(
                "update chunks set injection_flag = %s, injection_rule = %s, injection_start = %s, injection_end = %s "
                "where workspace_id = %s and page = %s",
                (flag, "note_to_ai" if flag else None, *span, ws, page))


@pytest.fixture
def flags(env):
    """Set flags per page for one test; every page back to clean (False) after it."""
    _, ws = env
    yield lambda f: _set_flags(ws, f)
    _set_flags(ws, {1: False, 2: False, 3: False})


@pytest.fixture
def flagged_chat(chat, flags):
    """Page 2 (the stock-market page, ranked first) and page 3 flagged; page 1 NOT scanned (null), which is
    no flag. Reset after."""
    flags({1: None, 2: True, 3: True})
    yield chat


def _ranked_pages(ws, question=QUESTION) -> list[int]:
    """The env document's pages in search order (best first), flags ignored."""
    from app.services.retrieval import search_chunks
    return [h.page for h in search_chunks(uuid.UUID(ws), question)]


def _saved_flagged(message_id):
    with pool.connection() as conn:
        return conn.execute(
            "select position, n, filename, page from message_flagged_sources where message_id = %s order by position",
            (message_id,)).fetchall()


def test_search_for_answer_skips_a_flagged_chunk_and_the_next_one_fills_its_place(env, flags):
    from app.services.retrieval import search_for_answer
    _, ws = env
    r = _ranked_pages(ws)
    assert r[0] == 2                                         # the stock-market page ranks first
    flags({r[0]: True})
    hits, left_out = search_for_answer(uuid.UUID(ws), QUESTION, 1)
    assert [h.page for h in hits] == [r[1]] and [h.page for h in left_out] == [r[0]]
    hits, left_out = search_for_answer(uuid.UUID(ws), QUESTION, 2)
    assert [h.page for h in hits] == [r[1], r[2]]            # still k passages when enough exist
    assert [h.page for h in left_out] == [r[0]]
    assert not any(h.flagged for h in hits) and all(h.flagged for h in left_out)


def test_a_flagged_chunk_ranked_below_the_kth_unflagged_one_is_not_reported(env, flags):
    from app.services.retrieval import search_for_answer
    _, ws = env
    r = _ranked_pages(ws)
    flags({r[2]: True})
    hits, left_out = search_for_answer(uuid.UUID(ws), QUESTION, 1)
    assert [h.page for h in hits] == [r[0]] and left_out == []
    flags({r[0]: True, r[2]: True})
    hits, left_out = search_for_answer(uuid.UUID(ws), QUESTION, 1)
    assert [h.page for h in hits] == [r[1]] and [h.page for h in left_out] == [r[0]]   # r[2] ranked below r[1]


def test_when_too_few_unflagged_chunks_exist_every_flagged_one_was_passed_over(env, flags):
    from app.services.retrieval import search_for_answer
    _, ws = env
    r = _ranked_pages(ws)
    flags({r[1]: True, r[2]: True})
    hits, left_out = search_for_answer(uuid.UUID(ws), QUESTION, 5)
    assert [h.page for h in hits] == [r[0]] and [h.page for h in left_out] == [r[1], r[2]]   # best first


def test_not_scanned_chunks_are_used_as_before(env, flags):
    from app.services.retrieval import search_chunks, search_for_answer
    _, ws = env
    flags({1: None, 2: None, 3: None})
    hits, left_out = search_for_answer(uuid.UUID(ws), QUESTION, 5)
    assert hits == search_chunks(uuid.UUID(ws), QUESTION, 5) and left_out == []


def test_left_out_is_cut_to_what_the_notes_show_and_the_notes_stay_the_same(env):
    """The left-out query keeps the best chunk per (file, page) and at most DEFAULT_K pages: exactly what
    chat.left_out_notes shows. Here a page has several flagged chunks and more than DEFAULT_K chunks are flagged,
    so both cuts are used, and the notes must equal the notes from every flagged chunk (the query before)."""
    from math import inf

    from app.services.retrieval import DEFAULT_K, search_chunks, search_for_answer
    token, ws = env
    long_page = " ".join(f"Line {i}: the stock market crash of 1929 hit bank number {i} hard." for i in range(25))
    pages = [long_page] + [f"Page {i}: in 1929 the stock market fell, story number {i}." for i in range(7)]
    up = client.post(f"/workspaces/{ws}/documents", headers=auth(token),
                     files={"file": ("many-flags.pdf", make_pdf(*pages), "application/pdf")})
    doc = up.json()["id"]
    try:
        assert up.json()["status"] == "indexed"
        with pool.connection() as conn:
            conn.execute("update chunks set injection_flag = true, injection_rule = 'note_to_ai', "
                         "injection_start = 0, injection_end = 4 where document_id = %s", (doc,))
        hits, left_out = search_for_answer(uuid.UUID(ws), QUESTION, DEFAULT_K)
        # The query before this change: every flagged chunk above the k-th hit (all of them with fewer hits).
        bound = hits[-1].score if len(hits) >= DEFAULT_K else -inf
        every = [h for h in search_chunks(uuid.UUID(ws), QUESTION, 500) if h.flagged and h.score > bound]
        assert len(every) > DEFAULT_K                                              # the LIMIT cuts rows here
        assert len({(h.filename, h.page) for h in every}) < len(every)             # and a page has 2+ chunks
        assert chat_service.left_out_notes(left_out) == chat_service.left_out_notes(every)
        assert [(h.filename, h.page) for h in left_out] == [
            (n.filename, n.page) for n in chat_service.left_out_notes(every)]
        assert all(h.flagged and h.text is None for h in left_out)                # no chunk text read
    finally:
        client.delete(f"/documents/{doc}", headers=auth(token))


def test_the_search_endpoint_still_returns_flagged_chunks(env, flags):
    from app.services.retrieval import search_chunks
    _, ws = env
    flags({2: True})
    hits = search_chunks(uuid.UUID(ws), QUESTION, 3)
    assert [h.page for h in hits][0] == 2 and hits[0].flagged is True


def test_a_flagged_passage_never_reaches_the_model_and_its_note_is_saved(flagged_chat, monkeypatch):
    token, ws, conv = flagged_chat
    seen = {}
    monkeypatch.setattr(llm_client, "generate", fake("Plants make sugar [1].", seen))
    body = ask(token, conv).json()
    # Only page 1 (not scanned = used as before) is shown; the flagged pages 2 and 3 never are.
    assert '<passage n="1" file="facts.pdf" page="1">' in seen["user"] and 'n="2"' not in seen["user"]
    assert "Great Depression" not in seen["user"] and "Volcanoes" not in seen["user"]
    expected = [{"n": None, "filename": "facts.pdf", "page": 2, "reason": "flagged"},       # left out, best first
                {"n": None, "filename": "facts.pdf", "page": 3, "reason": "flagged"}]
    assert body["refused"] is False and body["flagged_sources"] == expected
    assert _saved_flagged(body["message_id"]) == [(0, None, "facts.pdf", 2), (1, None, "facts.pdf", 3)]
    messages = client.get(f"/conversations/{conv}", headers=auth(token)).json()["messages"]
    assert [m["flagged_sources"] for m in messages] == [[], expected]


def test_a_refusal_also_keeps_the_left_out_notes(flagged_chat, monkeypatch):
    """"Why no answer?": the note explains it, so it is saved under a refusal too."""
    token, _, conv = flagged_chat
    monkeypatch.setattr(llm_client, "generate", fake(REFUSAL))
    body = ask(token, conv).json()
    expected = [{"n": None, "filename": "facts.pdf", "page": 2, "reason": "flagged"},
                {"n": None, "filename": "facts.pdf", "page": 3, "reason": "flagged"}]
    assert body["refused"] is True and body["flagged_sources"] == expected
    assert _saved_flagged(body["message_id"]) == [(0, None, "facts.pdf", 2), (1, None, "facts.pdf", 3)]
    messages = client.get(f"/conversations/{conv}", headers=auth(token)).json()["messages"]
    assert messages[1]["flagged_sources"] == expected


def test_when_every_matching_chunk_is_flagged_the_refusal_names_them_without_a_model_call(chat, flags, monkeypatch):
    token, ws, conv = chat
    flags({1: True, 2: True, 3: True})
    def must_not_run(system, user):
        raise AssertionError("the model was called with no passages")
    monkeypatch.setattr(llm_client, "generate", must_not_run)
    body = ask(token, conv).json()
    assert body["refused"] is True and body["answer"] == REFUSAL and body["citations"] == []
    assert [f["page"] for f in body["flagged_sources"]] == _ranked_pages(ws)
    assert all(f["n"] is None and f["filename"] == "facts.pdf" for f in body["flagged_sources"])
    assert [row[0] for row in _saved_flagged(body["message_id"])] == [0, 1, 2]


def test_draft_answer_exposes_the_left_out_passages(env, flags, monkeypatch):
    _, ws = env
    flags({2: True})
    monkeypatch.setattr(llm_client, "generate", fake("Crash [1]."))
    draft = chat_service.draft_answer(uuid.UUID(ws), QUESTION)
    assert [h.page for h in draft.left_out] == [2] and 2 not in [h.page for h in draft.hits]
    assert len(draft.hits) == 2


def test_old_answers_have_no_flagged_sources(chat):
    token, _, conv = chat
    with pool.connection() as conn:
        _insert_turn(conn, conv, "old?", "Old?")           # like an answer saved before migration 006
    messages = client.get(f"/conversations/{conv}", headers=auth(token)).json()["messages"]
    assert [m["flagged_sources"] for m in messages] == [[], []]


def test_left_out_notes_survive_document_deletion(monkeypatch):
    from app.rag import injection
    from app.rag.injection import Flag
    token = _b()     # B's workspace is otherwise empty, so every passage comes from this upload
    ws = client.get("/workspaces", headers=auth(token)).json()[0]["id"]
    monkeypatch.setattr(injection, "scan",
                        lambda texts, threshold, use_rules: [Flag(None, "note_to_ai", 0, 4) for _ in texts])
    doc = _upload(token, ws)
    conv = client.post(f"/workspaces/{ws}/conversations", headers=auth(token), json={}).json()["id"]
    try:
        monkeypatch.setattr(llm_client, "generate", fake("It crashed [1]."))
        posted = ask(token, conv).json()["flagged_sources"]   # every page flagged: a refusal with 3 notes
        assert len(posted) == 3 and posted[0] == {"n": None, "filename": "facts.pdf", "page": 2,
                                                 "reason": "flagged"}
        assert sorted(f["page"] for f in posted[1:]) == [1, 3] and all(f["n"] is None for f in posted)
        assert client.delete(f"/documents/{doc}", headers=auth(token)).status_code == 204
        after = client.get(f"/conversations/{conv}", headers=auth(token)).json()["messages"][1]["flagged_sources"]
        assert after == posted                               # copied with the answer: the note stays
    finally:
        client.delete(f"/conversations/{conv}", headers=auth(token))
        client.delete(f"/documents/{doc}", headers=auth(token))


def test_user_b_cannot_read_user_a_flagged_sources(flagged_chat, monkeypatch):
    token_a, ws, conv = flagged_chat
    monkeypatch.setattr(llm_client, "generate", fake("It crashed in 1929 [1]."))
    assert ask(token_a, conv).json()["flagged_sources"]
    r = client.get(f"/conversations/{conv}", headers=auth(_b()))
    assert r.status_code == 404 and "flagged_sources" not in r.text and "facts.pdf" not in r.text
    assert client.get(f"/workspaces/{ws}/documents", headers=auth(_b())).json() == []    # nor the flagged pages
    assert client.get(f"/conversations/{conv}", headers=auth(token_a)).json()["messages"][1]["flagged_sources"]


def test_user_b_never_gets_notes_or_passages_from_user_a_flagged_chunks(env, flags, monkeypatch):
    """The new search must keep the ownership wall: B's (empty) workspace never sees A's chunks, flagged or not.
    The fewer-than-k branch has no score bound, so without the workspace filter B would get a note for every
    other user's flagged page."""
    from app.services.retrieval import search_for_answer
    flags({2: True})                                         # A's stock-market page is flagged
    token_b = _b()
    ws_b = client.get("/workspaces", headers=auth(token_b)).json()[0]["id"]
    assert search_for_answer(uuid.UUID(ws_b), QUESTION, 5) == ([], [])
    conv = client.post(f"/workspaces/{ws_b}/conversations", headers=auth(token_b), json={}).json()["id"]
    try:
        def must_not_run(system, user):
            raise AssertionError("the model was called with another user's passages")
        monkeypatch.setattr(llm_client, "generate", must_not_run)
        r = ask(token_b, conv)
        assert r.status_code == 201
        body = r.json()
        assert body["refused"] is True and body["flagged_sources"] == [] and "facts.pdf" not in r.text
        assert client.get(f"/conversations/{conv}", headers=auth(token_b)).json()["messages"][1]["flagged_sources"] == []
    finally:
        client.delete(f"/conversations/{conv}", headers=auth(token_b))


def _hit(page, filename="law.pdf", score=0.9, flagged=False):
    return SimpleNamespace(chunk_id=uuid.uuid4(), document_id=uuid.uuid4(), filename=filename, page=page,
                           text=f"Text of page {page}.", score=score, flagged=flagged, unchecked=None)


def test_left_out_notes_name_each_page_once_and_at_most_k(chat, monkeypatch):
    """Builder's calls (controller ruling): the note names a file and page, so two flagged chunks on one page give
    ONE note (the best-ranked); and at most k notes per answer (the Library already lists every flagged page)."""
    token, _, conv = chat
    hits = [_hit(1)]
    left_out = [_hit(p, flagged=True) for p in (4, 4, 6, 7, 6, 8, 9, 10, 11)]       # 7 distinct pages, best first
    left_out.insert(2, _hit(4, filename="other.pdf", flagged=True))              # same page, other file: distinct
    monkeypatch.setattr(chat_service, "search_for_answer", lambda w, q, k: (hits, left_out))
    monkeypatch.setattr(llm_client, "generate", fake("The rule applies [1]."))
    body = ask(token, conv).json()
    distinct = [("law.pdf", 4), ("other.pdf", 4), ("law.pdf", 6), ("law.pdf", 7), ("law.pdf", 8), ("law.pdf", 9),
                ("law.pdf", 10), ("law.pdf", 11)]
    assert len(distinct) > DEFAULT_K                                           # so the cap really cuts
    expected = distinct[:DEFAULT_K]
    assert [(f["filename"], f["page"]) for f in body["flagged_sources"]] == expected
    assert all(f["n"] is None for f in body["flagged_sources"])
    assert _saved_flagged(body["message_id"]) == [(i, None, f, p) for i, (f, p) in enumerate(expected)]


def test_a_refusal_also_gets_deduped_and_capped_notes(chat, monkeypatch):
    token, _, conv = chat
    left_out = [_hit(p, flagged=True) for p in (2, 2, 3, 4, 5, 6, 7, 8)]
    monkeypatch.setattr(chat_service, "search_for_answer", lambda w, q, k: ([], left_out))
    body = ask(token, conv).json()
    assert body["refused"] is True
    distinct = [2, 3, 4, 5, 6, 7, 8]
    assert len(distinct) > DEFAULT_K                                           # so the cap really cuts
    assert [f["page"] for f in body["flagged_sources"]] == distinct[:DEFAULT_K]


# ---------------------------------------------------------------------------------------------
# Answers wait for the judge (injection judge Task 7, spec decisions 5 and 7, builder's call 4): with the judge on,
# only checked, unflagged chunks reach the model. A pending chunk that would have been used gives a "still being
# checked" note per file (with the time left, live only); a failed one an "unchecked" note per page.
# ---------------------------------------------------------------------------------------------

def _set_judge(ws, states: dict[int, str]):
    """Set the env document's judge state per page ('pending' | 'checked' | 'failed')."""
    with pool.connection() as conn:
        for page, state in states.items():
            conn.execute("update chunks set judge_state = %s where workspace_id = %s and page = %s",
                         (state, ws, page))


@pytest.fixture
def judge_on(env, monkeypatch):
    """The judge setting on (answers use judged chunks only), a fixed time estimate, and a way to set states per
    page. Every page back to 'pending' (what an upload stores) after the test."""
    from app.services import judge_worker, progress
    _, ws = env
    estimates = []
    monkeypatch.setattr(judge_worker, "enabled", lambda: True)
    monkeypatch.setattr(progress, "estimate", lambda doc: estimates.append(doc) or 40)
    yield SimpleNamespace(set=lambda s: _set_judge(ws, s), estimates=estimates)
    _set_judge(ws, {1: "pending", 2: "pending", 3: "pending"})


def _saved_checking(message_id):
    with pool.connection() as conn:
        return conn.execute(
            "select position, filename from message_checking_sources where message_id = %s order by position",
            (message_id,)).fetchall()


def _saved_reasons(message_id):
    with pool.connection() as conn:
        return conn.execute(
            "select page, reason from message_flagged_sources where message_id = %s order by position",
            (message_id,)).fetchall()


def test_judge_on_a_pending_chunk_never_reaches_the_model_and_its_file_gets_one_note(chat, judge_on, monkeypatch):
    token, _, conv = chat
    judge_on.set({1: "checked", 2: "pending", 3: "pending"})
    seen = {}
    monkeypatch.setattr(llm_client, "generate", fake("Plants make sugar [1].", seen))
    body = ask(token, conv).json()
    assert '<passage n="1" file="facts.pdf" page="1">' in seen["user"] and 'n="2"' not in seen["user"]
    assert "Great Depression" not in seen["user"] and "Volcanoes" not in seen["user"]
    # Two pending pages of ONE file: one note, with the time left (asked once per file).
    assert body["refused"] is False and body["flagged_sources"] == []
    assert body["checking_sources"] == [{"filename": "facts.pdf", "seconds_left": 40}]
    assert len(judge_on.estimates) == 1
    assert _saved_checking(body["message_id"]) == [(0, "facts.pdf")]
    # Reopened: the saved note, without a time.
    messages = client.get(f"/conversations/{conv}", headers=auth(token)).json()["messages"]
    assert [m["checking_sources"] for m in messages] == [[], [{"filename": "facts.pdf"}]]


def test_judge_on_a_failed_chunk_gets_an_unchecked_note_with_its_page(chat, judge_on, monkeypatch):
    token, ws, conv = chat
    judge_on.set({1: "checked", 2: "failed", 3: "checked"})
    seen = {}
    monkeypatch.setattr(llm_client, "generate", fake("Plants make sugar [1].", seen))
    body = ask(token, conv).json()
    assert "Great Depression" not in seen["user"] and "Volcanoes" in seen["user"]
    expected = [{"n": None, "filename": "facts.pdf", "page": 2, "reason": "unchecked"}]
    assert body["flagged_sources"] == expected and body["checking_sources"] == []
    assert _saved_reasons(body["message_id"]) == [(2, "unchecked")]
    messages = client.get(f"/conversations/{conv}", headers=auth(token)).json()["messages"]
    assert messages[1]["flagged_sources"] == expected and messages[1]["checking_sources"] == []


def test_judge_on_every_match_pending_or_failed_is_a_refusal_without_a_model_call(chat, judge_on, monkeypatch):
    token, _, conv = chat
    judge_on.set({1: "pending", 2: "pending", 3: "failed"})

    def must_not_run(system, user):
        raise AssertionError("the model was called with unchecked passages")
    monkeypatch.setattr(llm_client, "generate", must_not_run)
    body = ask(token, conv).json()
    assert body["refused"] is True and body["answer"] == REFUSAL and body["citations"] == []
    assert body["checking_sources"] == [{"filename": "facts.pdf", "seconds_left": 40}]
    assert body["flagged_sources"] == [{"n": None, "filename": "facts.pdf", "page": 3, "reason": "unchecked"}]
    assert _saved_checking(body["message_id"]) == [(0, "facts.pdf")]
    assert _saved_reasons(body["message_id"]) == [(3, "unchecked")]
    reopened = client.get(f"/conversations/{conv}", headers=auth(token)).json()["messages"][1]
    assert reopened["checking_sources"] == [{"filename": "facts.pdf"}] and "seconds_left" not in str(reopened)


def test_judge_on_a_flagged_chunk_is_flagged_whatever_its_judge_state(chat, judge_on, flags, monkeypatch):
    """Flagged wins: a flagged chunk is never used, even after its check, so its note says "flagged"."""
    token, _, conv = chat
    judge_on.set({1: "checked", 2: "failed", 3: "pending"})
    flags({2: True, 3: True})
    monkeypatch.setattr(llm_client, "generate", fake("Plants make sugar [1]."))
    body = ask(token, conv).json()
    assert [(f["page"], f["reason"]) for f in body["flagged_sources"]] == [
        (p, "flagged") for p in _ranked_pages(chat[1]) if p != 1]
    assert body["checking_sources"] == []


def test_judge_on_unusable_chunks_ranked_below_the_kth_checked_one_get_no_note(env, judge_on):
    from app.services.retrieval import search_for_answer
    _, ws = env
    r = _ranked_pages(ws)
    judge_on.set({r[0]: "checked", r[1]: "checked", r[2]: "pending"})
    hits, left_out = search_for_answer(uuid.UUID(ws), QUESTION, 1)
    assert [h.page for h in hits] == [r[0]] and left_out == []
    judge_on.set({r[0]: "pending", r[1]: "checked", r[2]: "failed"})
    hits, left_out = search_for_answer(uuid.UUID(ws), QUESTION, 1)
    assert [h.page for h in hits] == [r[1]] and [(h.page, h.unchecked) for h in left_out] == [(r[0], "pending")]
    assert hits[0].unchecked is None and left_out[0].text is None
    # Fewer than k checked chunks: every unusable one was passed over, best first.
    hits, left_out = search_for_answer(uuid.UUID(ws), QUESTION, 5)
    assert [(h.page, h.unchecked) for h in left_out] == [(r[0], "pending"), (r[2], "failed")]


def test_judge_off_pending_and_failed_chunks_are_used_as_today(env, monkeypatch):
    """Builder's call 1: with the judge off, answers ignore the judge state."""
    from app.services import judge_worker
    from app.services.retrieval import search_chunks, search_for_answer
    _, ws = env
    monkeypatch.setattr(judge_worker, "enabled", lambda: False)
    try:
        _set_judge(ws, {1: "failed", 2: "pending", 3: "pending"})
        hits, left_out = search_for_answer(uuid.UUID(ws), QUESTION, 5)
        assert hits == search_chunks(uuid.UUID(ws), QUESTION, 5) and left_out == []
    finally:
        _set_judge(ws, {1: "pending", 2: "pending", 3: "pending"})


def test_judge_on_a_page_both_flagged_and_failed_gets_one_flagged_note(env, judge_on):
    """The flagged and failed notes share the per-page cut: one note per (file, page), "flagged" winning. The page's
    worst-ranked chunk is the flagged one, so the per-page choice must put flagged first, not just take the closest."""
    from app.services.retrieval import search_chunks, search_for_answer
    token, ws = env
    judge_on.set({1: "checked", 2: "checked", 3: "checked"})   # FIRST: it sets every page-1 chunk of the workspace
    long_page = " ".join(f"Line {i}: the stock market crash of 1929 hit bank number {i} hard." for i in range(25))
    up = client.post(f"/workspaces/{ws}/documents", headers=auth(token),
                     files={"file": ("mixed.pdf", make_pdf(long_page), "application/pdf")})
    doc = up.json()["id"]
    try:
        assert up.json()["status"] == "indexed"
        ranked = [h for h in search_chunks(uuid.UUID(ws), QUESTION, 500) if str(h.document_id) == doc]
        assert len(ranked) >= 2 and len({h.page for h in ranked}) == 1          # one page, several chunks
        worst = ranked[-1]                                                      # the farthest chunk of the page
        with pool.connection() as conn:
            conn.execute("update chunks set judge_state = 'failed' where document_id = %s", (doc,))
            conn.execute("update chunks set injection_flag = true where id = %s", (worst.chunk_id,))
            # The page really is mixed: exactly one flagged chunk and unflagged failed chunks, all closer than it.
            states = conn.execute(
                "select coalesce(injection_flag, false), judge_state, count(*) from chunks where document_id = %s "
                "group by 1, 2 order by 1", (doc,)).fetchall()
        assert states == [(False, "failed", len(ranked) - 1), (True, "failed", 1)]
        hits, left_out = search_for_answer(uuid.UUID(ws), QUESTION, 5)
        assert len(hits) == 3                                                   # facts.pdf, all checked: no bound
        mixed = [h for h in left_out if h.filename == "mixed.pdf"]
        assert len(mixed) == 1 and mixed[0].flagged and mixed[0].unchecked is None
        assert mixed[0].chunk_id == worst.chunk_id                              # named by its flagged chunk
        assert mixed[0].score == pytest.approx(ranked[0].score)                 # ranked by the page's best chunk
        notes = chat_service.left_out_notes(left_out)
        assert [(n.filename, n.reason) for n in notes if n.filename == "mixed.pdf"] == [("mixed.pdf", "flagged")]
    finally:
        client.delete(f"/documents/{doc}", headers=auth(token))


def _pending(document_id, filename, page=1):
    return SimpleNamespace(chunk_id=uuid.uuid4(), document_id=document_id, filename=filename, page=page,
                           text=None, score=0.9, flagged=False, unchecked="pending")


def test_checking_notes_are_one_per_file_at_most_k_and_failed_share_the_page_cut(chat, monkeypatch):
    from app.services import progress
    token, _, conv = chat
    docs = [uuid.uuid4() for _ in range(7)]
    left_out = [_pending(docs[0], "a.pdf", 1), _pending(docs[0], "a.pdf", 2)]            # one file, two pages
    left_out += [_pending(d, f"f{i}.pdf") for i, d in enumerate(docs[1:], start=1)]       # 6 more files
    failed = [SimpleNamespace(**{**vars(_hit(p, flagged=False)), "unchecked": "failed"}) for p in (4, 4, 5)]
    flagged = [SimpleNamespace(**{**vars(_hit(p, flagged=True)), "unchecked": None}) for p in (6, 7, 8, 9)]
    left_out += failed + flagged
    asked = []
    monkeypatch.setattr(progress, "estimate", lambda d: asked.append(d) or None)
    monkeypatch.setattr(chat_service, "search_for_answer", lambda w, q, k: ([], left_out))
    body = ask(token, conv).json()
    assert body["refused"] is True
    assert body["checking_sources"] == [{"filename": f, "seconds_left": None}
                                        for f in ["a.pdf", "f1.pdf", "f2.pdf", "f3.pdf", "f4.pdf", "f5.pdf"]]
    assert asked == docs[:6]                                                   # once per file, only those shown
    assert [(f["page"], f["reason"]) for f in body["flagged_sources"]] == [
        (4, "unchecked"), (5, "unchecked"), (6, "flagged"), (7, "flagged"), (8, "flagged"), (9, "flagged")]  # k = 6
    assert _saved_checking(body["message_id"]) == [(i, f) for i, f in
                                                   enumerate(["a.pdf", "f1.pdf", "f2.pdf", "f3.pdf", "f4.pdf", "f5.pdf"])]


def test_judge_on_user_b_never_gets_notes_or_passages_from_user_a_pending_chunks(env, judge_on, monkeypatch):
    """The ownership wall holds for the new queries too: A's pending (and failed) chunks never give B a note,
    a time estimate or a passage. B's workspace is empty, so the fewer-than-k branch (no score bound) runs."""
    from app.services.retrieval import search_for_answer
    judge_on.set({1: "failed", 2: "pending", 3: "pending"})                  # A's pages: nothing checked
    token_b = _b()
    ws_b = client.get("/workspaces", headers=auth(token_b)).json()[0]["id"]
    assert search_for_answer(uuid.UUID(ws_b), QUESTION, 5) == ([], [])
    conv = client.post(f"/workspaces/{ws_b}/conversations", headers=auth(token_b), json={}).json()["id"]
    try:
        def must_not_run(system, user):
            raise AssertionError("the model was called with another user's passages")
        monkeypatch.setattr(llm_client, "generate", must_not_run)
        r = ask(token_b, conv)
        assert r.status_code == 201
        body = r.json()
        assert body["refused"] is True and body["checking_sources"] == [] and body["flagged_sources"] == []
        assert "facts.pdf" not in r.text and judge_on.estimates == []
        reopened = client.get(f"/conversations/{conv}", headers=auth(token_b)).json()["messages"][1]
        assert reopened["checking_sources"] == [] and reopened["flagged_sources"] == []
    finally:
        client.delete(f"/conversations/{conv}", headers=auth(token_b))


def test_judge_on_the_answer_call_runs_inside_answering(chat, judge_on, monkeypatch):
    from app.services import judge_worker
    token, _, conv = chat
    judge_on.set({1: "checked", 2: "checked", 3: "checked"})
    inside = []
    monkeypatch.setattr(llm_client, "generate",
                        lambda system, user: inside.append(judge_worker._answers_in_flight) or "Crash [1].")
    body = ask(token, conv).json()
    assert inside == [1] and judge_worker._answers_in_flight == 0
    assert body["refused"] is False and body["checking_sources"] == [] and body["flagged_sources"] == []


def test_old_answers_have_no_checking_sources(chat):
    token, _, conv = chat
    with pool.connection() as conn:
        _insert_turn(conn, conv, "old?", "Old?")           # like an answer saved before migration 007
    messages = client.get(f"/conversations/{conv}", headers=auth(token)).json()["messages"]
    assert [m["checking_sources"] for m in messages] == [[], []]
