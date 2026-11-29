"""Check every cited sentence of an answer against the passages it cites, before the answer is saved.

Strict: a claim passes only with a score >= THRESHOLD; a claim that could not be scored is "not supported".
A checker failure never breaks an answer: check_answer() returns state "failed" instead of raising.
The rules are the ones the measurement scored (app/evals/checker_metrics.py): a claim passes if any one of its
cited passages, or all of them joined, scores >= THRESHOLD.
"""

import logging
import math
import threading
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
    checker = load_checker(CHECKER_NAME)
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

    raw = checker.score(pairs) if pairs else []   # one batched call
    if len(raw) != len(pairs):
        raise ValueError("checker returned a different number of scores than pairs")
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
            raise ValueError("claim span outside the answer")
        if c.k in seen or c.k < 0:
            raise ValueError("claim numbers are not unique")
        if not c.cites:
            raise ValueError("claim cites nothing")
        seen.add(c.k)


def check_answer(answer: str, passages: dict[int, str]) -> AnswerCheck:
    """passages: n -> stored excerpt text. Never raises: any failure gives state "failed" and no claims."""
    try:
        with _lock:
            claims = _check(answer, passages)
    except Exception as exc:
        # Only the type: the message can hold passage or claim text.
        log.warning("claim check failed: %s", type(exc).__name__)
        return AnswerCheck("failed", CHECKER_NAME, CHECKER_REVISION, [])
    return AnswerCheck("checked", CHECKER_NAME, CHECKER_REVISION, claims)


def warm_up() -> None:
    """Load the model now, so the first answer does not wait for it. Never raises.

    For Task 7: call this at startup in a background thread (it blocks while the model loads), not inline."""
    try:
        with _lock:
            load_checker(CHECKER_NAME).score([("warm up", "warm up")])
    except Exception as exc:
        log.warning("claim checker warm-up failed: %s", type(exc).__name__)
