"""check_answer: every cited sentence against its stored passages, one batched call, strict, never raises."""

import logging
import math
import os

import pytest

from app.rag.check import CHECKERS
from app.rag.claims import Claim
from app.services import claim_check
from app.services.claim_check import THRESHOLD, check_answer


class FakeChecker:
    """Scores by lookup: (passage, claim) -> score; unknown pairs get 0.0. Pairs listed in `too_long` are NaN."""

    def __init__(self, scores=None, too_long=(), max_chars=10_000):
        self.scores = scores or {}
        self.too_long = set(too_long)
        self.max_chars = max_chars
        self.calls: list[list[tuple[str, str]]] = []

    def fits(self, passage, claim):
        return len(passage) + len(claim) <= self.max_chars

    def score(self, pairs):
        self.calls.append(list(pairs))
        return [math.nan if p in self.too_long else self.scores.get(p, 0.0) for p in pairs]


@pytest.fixture
def use(monkeypatch):
    def _use(checker):
        monkeypatch.setattr(claim_check, "load_checker", lambda name: checker)
        return checker
    return _use


def test_supported_when_the_score_reaches_the_threshold(use):
    use(FakeChecker({("P1", "Gas burns."): THRESHOLD}))
    result = check_answer("Gas burns [1].", {1: "P1"})
    assert result.state == "checked"
    assert result.checker == "minicheck-roberta-large"
    assert result.revision == CHECKERS["minicheck-roberta-large"].revision
    [c] = result.claims
    assert c.supported is True and c.scores == {1: round(THRESHOLD, 6)} and c.joined is None
    assert (c.k, c.text, c.cites) == (0, "Gas burns.", (1,))
    assert "Gas burns [1]."[c.start:c.end] == "Gas burns"      # the span as the chat underlines it


def test_scores_are_rounded_to_six_decimals_before_the_comparison(use):
    # the measurement picked THRESHOLD on scores rounded this way
    use(FakeChecker({("P1", "Gas burns."): THRESHOLD - 4e-7}))   # rounds to THRESHOLD
    [c] = check_answer("Gas burns [1].", {1: "P1"}).claims
    assert c.scores == {1: THRESHOLD} and c.supported is True
    use(FakeChecker({("P1", "Gas burns."): THRESHOLD - 6e-7}))   # rounds below it
    assert check_answer("Gas burns [1].", {1: "P1"}).claims[0].supported is False


def test_just_below_the_threshold_is_not_supported(use):
    use(FakeChecker({("P1", "Gas burns."): THRESHOLD - 0.001}))
    assert check_answer("Gas burns [1].", {1: "P1"}).claims[0].supported is False


def test_one_supporting_passage_is_enough_for_a_multi_cite_claim(use):
    use(FakeChecker({("P1", "Gas burns."): 0.1, ("P2", "Gas burns."): 0.9}))
    [c] = check_answer("Gas burns [1][2].", {1: "P1", 2: "P2"}).claims
    assert c.supported is True and c.scores == {1: 0.1, 2: 0.9}


def test_joined_passages_can_support_when_no_single_one_does(use):
    use(FakeChecker({("P1", "Gas burns."): 0.1, ("P2", "Gas burns."): 0.2, ("P1\n\nP2", "Gas burns."): 0.95}))
    [c] = check_answer("Gas burns [1][2].", {1: "P1", 2: "P2"}).claims
    assert c.supported is True and c.joined == 0.95


def test_joined_is_not_tried_when_too_long_for_the_checker(use):
    fake = use(FakeChecker({("P1", "Gas burns."): 0.1, ("P2", "Gas burns."): 0.2}, max_chars=len("P1Gas burns.") + 1))
    [c] = check_answer("Gas burns [1][2].", {1: "P1", 2: "P2"}).claims
    assert c.joined is None and c.supported is False
    assert all(p != "P1\n\nP2" for p, _ in fake.calls[0])


def test_all_claims_of_an_answer_go_to_the_checker_in_one_call(use):
    fake = use(FakeChecker())
    check_answer("A is one [1]. B is two [1][2]. C is three [2].", {1: "P1", 2: "P2"})
    assert len(fake.calls) == 1
    assert len(fake.calls[0]) == 1 + 3 + 1   # singles 1 + 2 + 1, plus the one joined pair


def test_a_claim_that_cannot_be_scored_is_not_supported(use):
    use(FakeChecker({("P1", "Gas burns."): 1.0}, too_long=[("P1", "Gas burns.")]))
    [c] = check_answer("Gas burns [1].", {1: "P1"}).claims
    assert c.supported is False and c.scores == {1: None}


def test_a_cited_passage_that_is_missing_cannot_be_scored(use):
    use(FakeChecker({("P2", "Gas burns."): 0.9}))
    [c] = check_answer("Gas burns [1][2].", {2: "P2"}).claims
    assert c.scores == {1: None, 2: 0.9} and c.supported is True
    [c] = check_answer("Gas burns [1].", {}).claims
    assert c.scores == {1: None} and c.supported is False and c.joined is None


def test_empty_claims_and_uncited_sentences_are_skipped(use):
    assert check_answer("[1]", {1: "P1"}).claims == []          # a lone marker states nothing
    result = check_answer("Hello there. [1]", {1: "P1"})
    assert [c.text for c in result.claims] == ["Hello there."]
    result = check_answer("Plain sentence without a citation.", {1: "P1"})
    assert result.state == "checked" and result.claims == []


def test_duplicate_cites_count_once(use):
    fake = use(FakeChecker())
    check_answer("Gas burns [1][1].", {1: "P1"})
    assert fake.calls[0] == [("P1", "Gas burns.")]


def test_checker_failure_gives_state_failed_and_no_claims(use, caplog):
    class Boom(FakeChecker):
        def score(self, pairs):
            raise RuntimeError("CUDA out of memory SECRET PASSAGE TEXT")

    use(Boom())
    with caplog.at_level(logging.DEBUG):
        result = check_answer("Gas burns [1].", {1: "SECRET PASSAGE TEXT"})
    assert result.state == "failed" and result.claims == []
    assert result.checker == "minicheck-roberta-large"
    assert result.revision == CHECKERS["minicheck-roberta-large"].revision
    assert "RuntimeError" in caplog.text
    assert "SECRET PASSAGE TEXT" not in caplog.text and "Gas burns" not in caplog.text and "CUDA" not in caplog.text


def test_a_load_failure_is_also_a_failed_state(monkeypatch):
    def broken(name):
        raise OSError("no network")

    monkeypatch.setattr(claim_check, "load_checker", broken)
    assert check_answer("Gas burns [1].", {1: "P1"}).state == "failed"


def test_previous_sentence_mode_is_used_only_if_the_record_picked_it(use, monkeypatch):
    answer = "Gas is a fuel [1]. It burns fast [1]."
    monkeypatch.setattr(claim_check, "CONTEXT_MODE", "claim")
    fake = use(FakeChecker())
    check_answer(answer, {1: "P1"})
    assert ("P1", "It burns fast.") in fake.calls[0] and ("P1", "Gas is a fuel. It burns fast.") not in fake.calls[0]

    monkeypatch.setattr(claim_check, "CONTEXT_MODE", "previous+claim")
    fake = use(FakeChecker())
    check_answer(answer, {1: "P1"})
    assert ("P1", "Gas is a fuel. It burns fast.") in fake.calls[0]
    assert ("P1", "Gas is a fuel.") in fake.calls[0]          # a non-pronoun claim stays alone

    fake = use(FakeChecker(max_chars=len("P1It burns fast.") + 1))   # previous+claim does not fit: claim alone
    check_answer(answer, {1: "P1"})
    assert ("P1", "It burns fast.") in fake.calls[0]
    assert ("P1", "Gas is a fuel. It burns fast.") not in fake.calls[0]


def test_pronoun_mode_on_a_multi_cite_claim_uses_previous_for_every_pair_incl_joined(use, monkeypatch):
    monkeypatch.setattr(claim_check, "CONTEXT_MODE", "previous+claim")
    fake = use(FakeChecker())
    check_answer("Gas is a fuel [1]. It burns fast [1][2].", {1: "P1", 2: "P2"})
    full = "Gas is a fuel. It burns fast."
    assert {("P1", full), ("P2", full), ("P1\n\nP2", full)} <= set(fake.calls[0])


def test_a_nan_joined_score_is_none_and_does_not_pass(use):
    fake_pairs = {("P1", "Gas burns."): 0.1, ("P2", "Gas burns."): 0.2}
    use(FakeChecker(fake_pairs, too_long=[("P1\n\nP2", "Gas burns.")]))
    [c] = check_answer("Gas burns [1][2].", {1: "P1", 2: "P2"}).claims
    assert c.joined is None and c.supported is False


def test_a_wrong_number_of_scores_is_a_failure(use, caplog):
    class Short(FakeChecker):
        def score(self, pairs):
            return [1.0]

    use(Short())
    with caplog.at_level(logging.DEBUG):
        result = check_answer("A [1]. B [1].", {1: "P1"})
    assert result.state == "failed" and result.claims == []
    assert "ValueError" in caplog.text


@pytest.mark.parametrize("claims", [
    [Claim(0, 0, 99, "Gas burns.", (1,))],                                        # ends past the answer
    [Claim(0, 5, 5, "Gas burns.", (1,))],                                         # empty span
    [Claim(0, -1, 9, "Gas burns.", (1,))],                                        # starts before it
    [Claim(0, 0, 9, "Gas burns.", (1,)), Claim(0, 0, 9, "Gas burns.", (1,))],     # the same k twice
], ids=["past-end", "empty", "negative", "duplicate-k"])
def test_a_claim_that_does_not_fit_the_answer_gives_failed_not_an_error(use, monkeypatch, caplog, claims):
    # Such a claim would make the database reject its row and roll back the whole turn. "failed" saves the answer.
    use(FakeChecker({("P1", "Gas burns."): 0.99}))
    monkeypatch.setattr(claim_check, "answer_claims", lambda answer: claims)
    with caplog.at_level(logging.WARNING):
        result = check_answer("Gas burns [1].", {1: "P1"})
    assert result.state == "failed" and result.claims == []
    assert "BadClaims" in caplog.text and "Gas burns" not in caplog.text   # a ValueError subclass: this answer only


def test_warm_up_never_raises(monkeypatch, caplog):
    def broken(name):
        raise RuntimeError("secret")

    monkeypatch.setattr(claim_check, "load_checker", broken)
    claim_check.warm_up()
    assert "RuntimeError" in caplog.text and "secret" not in caplog.text


@pytest.mark.skipif(not os.environ.get("RUN_MODEL_TESTS"), reason="downloads the real model")
def test_real_model_tells_support_from_no_support():
    result = check_answer("Paris is the capital of France [1]. The moon is made of cheese [1].",
                          {1: "Paris is the capital and largest city of France."})
    assert result.state == "checked"
    assert [c.supported for c in result.claims] == [True, False]


# --- A failing model is not retried on every answer (M2) ----------------------------------------------
# load_checker is lru_cached, but lru_cache does not remember exceptions: before this, a model that failed to
# load was loaded again by EVERY answer, inside the lock, so answers queued behind each other's slow failure.

class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(claim_check, "_now", c)
    return c


def test_after_a_model_failure_the_checker_pauses_instead_of_retrying(monkeypatch, clock, caplog):
    loads = []

    def broken(name):
        loads.append(name)
        raise OSError("no network")

    monkeypatch.setattr(claim_check, "load_checker", broken)
    with caplog.at_level(logging.DEBUG):
        assert check_answer("Gas burns [1].", {1: "P1"}).state == "failed"
        clock.now += claim_check.FAILURE_PAUSE_SECONDS - 1
        assert check_answer("Gas burns [1].", {1: "P1"}).state == "failed"
    assert len(loads) == 1                              # the second answer did not try again
    assert caplog.text.count("OSError") == 1            # one warning, not one per answer


def test_after_the_pause_it_tries_once_more_and_recovers(use, monkeypatch, clock):
    def broken(name):
        raise OSError("no network")

    monkeypatch.setattr(claim_check, "load_checker", broken)
    assert check_answer("Gas burns [1].", {1: "P1"}).state == "failed"

    clock.now += claim_check.FAILURE_PAUSE_SECONDS + 1
    use(FakeChecker({("P1", "Gas burns."): 0.9}))       # the model works again
    assert check_answer("Gas burns [1].", {1: "P1"}).state == "checked"
    assert check_answer("Gas burns [1].", {1: "P1"}).state == "checked"


def test_a_bad_claim_fails_only_that_answer(use, monkeypatch, clock):
    use(FakeChecker({("P1", "Gas burns."): 0.9}))
    bad = [Claim(k=0, start=5, end=99, text="Gas burns.", cites=(1,))]   # span past the end of the answer
    monkeypatch.setattr(claim_check, "answer_claims", lambda answer: bad)
    assert check_answer("Gas burns [1].", {1: "P1"}).state == "failed"

    monkeypatch.undo()                                  # the real claim split again
    use(FakeChecker({("P1", "Gas burns."): 0.9}))
    monkeypatch.setattr(claim_check, "_now", clock)
    assert check_answer("Gas burns [1].", {1: "P1"}).state == "checked"   # not paused


def test_a_failed_warm_up_also_pauses_the_checker(monkeypatch, clock):
    loads = []

    def broken(name):
        loads.append(name)
        raise OSError("no network")

    monkeypatch.setattr(claim_check, "load_checker", broken)
    claim_check.warm_up()
    assert check_answer("Gas burns [1].", {1: "P1"}).state == "failed"
    assert len(loads) == 1


def test_a_busy_checker_gives_not_checked_instead_of_waiting_forever(use, monkeypatch, caplog):
    use(FakeChecker({("P1", "Gas burns."): 0.9}))
    monkeypatch.setattr(claim_check, "LOCK_WAIT_SECONDS", 0.05)
    claim_check._lock.acquire()                         # e.g. the model is still loading in another thread
    try:
        with caplog.at_level(logging.DEBUG):
            result = check_answer("Gas burns [1].", {1: "P1"})
    finally:
        claim_check._lock.release()
    assert result.state == "failed"
    assert "busy" in caplog.text
    assert check_answer("Gas burns [1].", {1: "P1"}).state == "checked"   # being busy does not pause it


# --- Review fixes: the pause is re-checked after the lock, and only the model itself pauses the checker ------

class LockThatPausesWhileWaiting:
    """Stands in for _lock: while this answer waits, the thread holding the lock fails and pauses the checker."""

    def acquire(self, timeout=-1):
        claim_check._pause(OSError("the holder's load failed"))
        return True

    def release(self):
        pass


def test_an_answer_that_waited_for_the_lock_does_not_retry_a_checker_paused_meanwhile(monkeypatch, clock, caplog):
    loads = []
    monkeypatch.setattr(claim_check, "load_checker", lambda name: loads.append(name))
    monkeypatch.setattr(claim_check, "_lock", LockThatPausesWhileWaiting())
    with caplog.at_level(logging.DEBUG):
        assert check_answer("Gas burns [1].", {1: "P1"}).state == "failed"
    assert loads == []                                   # no second slow failing load
    assert caplog.text.count("claim checker failed") == 1   # only the holder's warning


@pytest.mark.parametrize("where", ["answer_claims", "previous_sentence"])
def test_an_error_from_one_answers_text_fails_only_that_answer(use, monkeypatch, clock, caplog, where):
    use(FakeChecker({("P1", "Gas burns."): 0.9}))

    def broken(*args):
        raise IndexError("odd markdown")

    monkeypatch.setattr(claim_check, where, broken)
    with caplog.at_level(logging.DEBUG):
        assert check_answer("Gas burns [1].", {1: "P1"}).state == "failed"
    assert "IndexError" in caplog.text and "claim checker failed" not in caplog.text

    monkeypatch.undo()                                   # the real code again: the next answer is checked
    use(FakeChecker({("P1", "Gas burns."): 0.9}))
    monkeypatch.setattr(claim_check, "_now", clock)
    assert check_answer("Gas burns [1].", {1: "P1"}).state == "checked"


@pytest.mark.parametrize("method", ["fits", "score"])
def test_an_error_inside_the_model_pauses_the_checker(use, clock, method):
    class Broken(FakeChecker):
        pass

    def boom(self, *args):
        raise RuntimeError("CUDA out of memory")

    setattr(Broken, method, boom)
    use(Broken())
    assert check_answer("Gas burns [1]. Oil burns [1][2].", {1: "P1", 2: "P2"}).state == "failed"
    use(FakeChecker({("P1", "Gas burns."): 0.9}))        # even a working model is not tried during the pause
    assert check_answer("Gas burns [1].", {1: "P1"}).state == "failed"
