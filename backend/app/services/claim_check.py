"""Check every cited sentence of an answer against the passages it cites, before the answer is saved.

Strict: a claim passes only with a score >= THRESHOLD; a claim that could not be scored is "not supported".
A checker failure never breaks an answer: check_answer() returns state "failed" instead of raising.
The rules are the ones the measurement scored (app/evals/checker_metrics.py): a claim passes if any one of its
cited passages, or all of them joined, scores >= THRESHOLD.
"""

import logging
import math
import threading
import time
from dataclasses import dataclass

from app.rag.check import CHECKERS, load_checker
from app.rag.claim_rules import JOIN, claim_passes, starts_with_pronoun
from app.rag.claims import answer_claims, previous_sentence

log = logging.getLogger(__name__)

# Decided by the owner from the measurement: docs/experiments/2026-11-28-claim-checker.md section 9.
CHECKER_NAME = "minicheck-roberta-large"
THRESHOLD = 0.610265
CONTEXT_MODE = "claim"   # "claim" | "previous+claim"
CHECKER_REVISION = CHECKERS[CHECKER_NAME].revision

# The model loads on its first use; two requests at once must not both start that load.
_lock = threading.Lock()

# A checker that fails (cannot load, out of GPU memory, ...) is paused for a while instead of being tried again by
# every answer: load_checker's lru_cache does not remember exceptions, so each answer would redo the slow failing
# load inside the lock, and answers would queue behind each other. While paused, answers are saved "not checked".
FAILURE_PAUSE_SECONDS = 60
# A normal check takes well under a second and a warm load a few seconds. Waiting longer means something is wrong
# (or a first-time download): save the answer "not checked" instead of making the student wait.
LOCK_WAIT_SECONDS = 15
_paused_until = 0.0
_now = time.monotonic          # a clock that never jumps back; tests replace it


class BadClaims(ValueError):
    """The checker's result does not fit this answer. Only this answer fails; the checker is not paused."""


class CheckerUnavailable(Exception):
    """The model itself failed (load, tokenizer, scoring). The ONLY error that pauses the checker: anything else
    comes from this one answer (its text, its claims) and must not stop checking for every other student."""


class _Guarded:
    """Wraps the checker so that every model call that fails raises CheckerUnavailable (the cause attached)."""

    def __init__(self, checker):
        self._checker = checker

    def fits(self, passage: str, claim: str) -> bool:
        try:
            return self._checker.fits(passage, claim)
        except Exception as exc:
            raise CheckerUnavailable() from exc

    def score(self, pairs: list[tuple[str, str]]) -> list[float]:
        try:
            raw = self._checker.score(pairs)
        except Exception as exc:
            raise CheckerUnavailable() from exc
        if len(raw) != len(pairs):
            raise CheckerUnavailable() from ValueError("checker returned a different number of scores than pairs")
        return raw


def _load() -> _Guarded:
    try:
        return _Guarded(load_checker(CHECKER_NAME))
    except Exception as exc:
        raise CheckerUnavailable() from exc


@dataclass(frozen=True)
class ClaimCheck:
    k: int
    start: int
    end: int
    text: str
    cites: tuple[int, ...]
    supported: bool
    scores: dict[int, float | None]   # per cited n; None = could not be scored
    joined: float | None              # score of the joined passages, if tried


@dataclass(frozen=True)
class AnswerCheck:
    state: str                        # "checked" | "failed"
    checker: str
    revision: str
    claims: list[ClaimCheck]


def _score_or_none(score: float) -> float | None:
    return None if math.isnan(score) else score    # NaN = could not be scored


def _round(score: float | None) -> float | None:
    return None if score is None else round(score, 6)


def _claim_input(checker, passage: str, claim: str, previous: str) -> str:
    """The text sent as the claim: previous sentence + claim for a pronoun claim in "previous+claim" mode, if that fits."""
    if CONTEXT_MODE == "previous+claim" and previous and starts_with_pronoun(claim):
        with_previous = previous + " " + claim
        if checker.fits(passage, with_previous):
            return with_previous
    return claim


def _check(answer: str, passages: dict[int, str]) -> list[ClaimCheck]:
    checker = _load()                     # every model call through it raises CheckerUnavailable on failure
    pairs: list[tuple[str, str]] = []
    plans = []   # per claim: (claim, {n: pair index}, joined pair index | None)
    for claim in answer_claims(answer):
        if not claim.text or not claim.cites:
            continue                      # a lone "[1]" states nothing; uncited sentences are not checked
        previous = previous_sentence(answer, claim.start)
        single: dict[int, int] = {}
        for n in claim.cites:
            if n in passages:
                single[n] = len(pairs)
                pairs.append((passages[n], _claim_input(checker, passages[n], claim.text, previous)))
        joined_at = None
        present = [passages[n] for n in claim.cites if n in passages]
        if len(present) > 1:
            joined = JOIN.join(present)
            text = _claim_input(checker, joined, claim.text, previous)
            if checker.fits(joined, text):
                joined_at = len(pairs)
                pairs.append((joined, text))
        plans.append((claim, single, joined_at))

    raw = checker.score(pairs) if pairs else []   # one batched call (its length is checked in _Guarded)
    # Rounded to 6 decimals FIRST, then compared: the measurement picked THRESHOLD on scores rounded this way, so the
    # stored score and `supported` always agree.
    scores = [_round(_score_or_none(s)) for s in raw]
    checks = []
    for claim, single, joined_at in plans:
        by_n = {n: (scores[single[n]] if n in single else None) for n in claim.cites}
        joined = scores[joined_at] if joined_at is not None else None
        supported = claim_passes(by_n.values(), joined, THRESHOLD)
        checks.append(ClaimCheck(claim.k, claim.start, claim.end, claim.text, claim.cites, supported, by_n, joined))
    _validate(checks, answer)
    return checks


def _validate(checks: list[ClaimCheck], answer: str) -> None:
    """Every claim must fit the saved answer and its table row. A bad one would make the database reject the
    INSERT and roll back the WHOLE turn (the user loses the answer). Raising here, inside check_answer's try,
    turns it into state "failed" instead: the answer is saved, unchecked. The DB constraints stay a backstop."""
    seen: set[int] = set()
    for c in checks:
        if not 0 <= c.start < c.end <= len(answer):
            raise BadClaims("claim span outside the answer")
        if c.k in seen or c.k < 0:
            raise BadClaims("claim numbers are not unique")
        if not c.cites:
            raise BadClaims("claim cites nothing")
        seen.add(c.k)


def check_answer(answer: str, passages: dict[int, str]) -> AnswerCheck:
    """passages: n -> stored excerpt text. Never raises: any failure gives state "failed" and no claims.

    Every log line names only the error type: an error message can hold passage or claim text."""
    if _paused():                              # the checker failed a moment ago: don't try again yet
        return _not_checked()
    if not _lock.acquire(timeout=LOCK_WAIT_SECONDS):
        log.warning("claim check skipped: the checker was busy for over %s s", LOCK_WAIT_SECONDS)
        return _not_checked()
    try:
        if _paused():                          # paused WHILE we waited (the holder's load failed): don't retry it
            return _not_checked()
        claims = _check(answer, passages)
    except CheckerUnavailable as exc:          # the model itself failed: pause it for every answer
        _pause(exc.__cause__ or exc)
        return _not_checked()
    except Exception as exc:                   # this answer only (its text, its claims): the model is fine
        log.warning("claim check failed for this answer: %s", type(exc).__name__)
        return _not_checked()
    finally:
        _lock.release()
    return AnswerCheck("checked", CHECKER_NAME, CHECKER_REVISION, claims)


def warm_up() -> None:
    """Load the model now, so the first answer does not wait for it. Never raises. Called at startup in a
    background thread (app/main.py), because it blocks while the model loads. A failure pauses the checker."""
    try:
        with _lock:
            load_checker(CHECKER_NAME).score([("warm up", "warm up")])
    except Exception as exc:
        _pause(exc)


def _paused() -> bool:
    return _now() < _paused_until


def _pause(exc: BaseException) -> None:
    global _paused_until
    _paused_until = _now() + FAILURE_PAUSE_SECONDS
    log.warning("claim checker failed (%s); answers are saved unchecked for %s s, then it tries again",
                type(exc).__name__, FAILURE_PAUSE_SECONDS)


def _not_checked() -> AnswerCheck:
    return AnswerCheck("failed", CHECKER_NAME, CHECKER_REVISION, [])
