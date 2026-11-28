"""The rules Task 5 scores the claim checker by (pure functions, no model; scripts/measure_checker.py uses them).

- A score is P(the passage supports the claim). NaN = "could not be scored" (too long for the model) and counts as
  NOT supported (strict): a catch for a must-catch case, a false alarm for a supported one.
- Threshold: the strictest cut-off that still catches every must-catch case of half A, max(score) + 1e-6.
  A claim with score < T is flagged.
- Pronoun mode ("previous+claim"): a claim starting with It/This/That/They/These/He/She is checked as
  previous sentence + " " + claim, if that still fits the model; otherwise as the claim alone.
- Multi-citation: a claim citing [1][3] passes if passage 1, passage 3, OR both joined ("\\n\\n", citation order)
  score >= T. Everything is counted two ways: (a) per case, on its own passage only; (b) as the student sees it, by
  that claim-level rule. The gate decides on (b): a must-catch case is caught only if its claim gets a warning (no
  cited passage and no joined text >= T); a supported case is a false alarm only if its claim gets one.
- So under (b) the threshold must sit above every half-A must-catch CLAIM's best evidence (the highest of its own,
  its other cited passages and the joined text): T = max over those + 1e-6. With T only above the cases' own scores
  (the per-case T, kept for reference) a must-catch claim in A could still pass through its joined passages, and then
  "catches every must-catch case of half A" would not be true for what the student sees.
"""

import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

PRONOUN_START = re.compile(r"(?:It|This|That|They|These|He|She)\b")
EPSILON = 1e-6
JOIN = "\n\n"


def starts_with_pronoun(claim: str) -> bool:
    return PRONOUN_START.match(claim) is not None


def claim_input(claim: str, previous: str, mode: str, fits: Callable[[str], bool]) -> tuple[str, str]:
    """(the text sent as the claim, how it was chosen).

    how: "claim" (claim mode, or not a pronoun claim), "previous+claim", "fallback" (pronoun claim whose
    previous + claim does not fit, so the claim alone), "no-previous" (pronoun claim, first sentence).
    fits(text) says whether (passage, text) fits the model.
    """
    if mode == "claim" or not starts_with_pronoun(claim):
        return claim, "claim"
    if not previous:
        return claim, "no-previous"
    joined = previous + " " + claim
    return (joined, "previous+claim") if fits(joined) else (claim, "fallback")


def is_nan(score: float | None) -> bool:
    return score is None or math.isnan(score)


def passes(score: float | None, threshold: float) -> bool:
    """Supported at this threshold. NaN (or None) never passes."""
    return not is_nan(score) and score >= threshold


def threshold(must_catch_scores: Iterable[float | None]) -> float:
    """max(finite must-catch scores) + 1e-6: every must-catch case scores below it. NaNs are caught anyway, so they
    do not count; with no finite score at all, 0.0 (only NaNs would be flagged)."""
    finite = [s for s in must_catch_scores if not is_nan(s)]
    return max(finite) + EPSILON if finite else 0.0


def claim_passes(passage_scores: Iterable[float | None], joined_score: float | None, t: float) -> bool:
    """A claim passes if any one cited passage, or the cited passages joined, scores >= t."""
    return any(passes(s, t) for s in passage_scores) or passes(joined_score, t)


@dataclass(frozen=True)
class Row:
    """One labelled case, scored in one mode."""
    id: str
    expect: str                     # "unsupported" (must catch) | "supported"
    half: str                       # "A" | "B"
    score: float | None             # on its own passage
    claim_scores: tuple[float | None, ...] = ()   # every cited passage of its claim (real multi-cite), incl. its own
    joined: float | None = None     # the cited passages joined, if it fits; None otherwise


def seen_passes(row: Row, t: float) -> bool:
    """What the student sees: the row's claim passes (no warning) at t, by the multi-citation rule."""
    return claim_passes(row.claim_scores or (row.score,), row.joined, t)


def best_evidence(row: Row) -> float | None:
    """The highest finite score the claim-level rule looks at (None if none): the claim passes iff this >= T."""
    finite = [s for s in (*(row.claim_scores or (row.score,)), row.joined) if not is_nan(s)]
    return max(finite) if finite else None


def evaluate(rows: list[Row]) -> dict:
    """Threshold on half A's must-catch claims (as seen, see the module doc), then every rate the record needs."""
    must_a = [r for r in rows if r.expect == "unsupported" and r.half == "A"]
    result = rates_at(rows, threshold(best_evidence(r) for r in must_a))
    result["threshold_per_case"] = threshold(r.score for r in must_a)
    return result


def rates_at(rows: list[Row], t: float) -> dict:
    """Every rate at threshold t. caught_* and missed_b are as the student sees them (b, the decision);
    caught_*_per_case count each case on its own passage (a)."""
    must = [r for r in rows if r.expect == "unsupported"]
    supported = [r for r in rows if r.expect == "supported"]

    def caught(half: str, flagged) -> tuple[int, int]:
        cases = [r for r in must if r.half == half]
        return sum(flagged(r) for r in cases), len(cases)

    def per_case(r: Row) -> bool:
        return not passes(r.score, t)

    def seen(r: Row) -> bool:
        return not seen_passes(r, t)

    alarm_a = [r.id for r in supported if per_case(r)]
    alarm_b = [r.id for r in supported if seen(r)]
    (ca, na), (cb, nb) = caught("A", seen), caught("B", seen)
    return {
        "threshold": t,
        "caught_a": ca, "must_a": na,
        "caught_b": cb, "must_b": nb,
        "caught_a_per_case": caught("A", per_case)[0], "caught_b_per_case": caught("B", per_case)[0],
        "confirmed_b": cb == nb,
        "missed_b": [r.id for r in must if r.half == "B" and not seen(r)],
        "missed": [r.id for r in must if not seen(r)],
        "false_alarms_a": len(alarm_a), "false_alarms_b": len(alarm_b), "supported": len(supported),
        "false_alarm_ids_a": alarm_a, "false_alarm_ids_b": alarm_b,
        "rate_a": len(alarm_a) / len(supported) if supported else 0.0,
        "rate_b": len(alarm_b) / len(supported) if supported else 0.0,
        "nan_must": sum(is_nan(r.score) for r in must),
        "nan_supported": sum(is_nan(r.score) for r in supported),
    }


def loosest_within(rows: list[Row], max_rate: float = 0.10) -> dict:
    """The other way round (for the options when nothing passes): the highest threshold whose false-alarm rate (b)
    is still <= max_rate, and what it catches (as seen, b). Only the scores themselves can change the counts, so they are the
    candidates (t = score + 1e-6 flags that score and everything below)."""
    scores = sorted({r.score for r in rows if not is_nan(r.score)}
                    | {s for r in rows for s in (*r.claim_scores, r.joined) if not is_nan(s)})
    best = rates_at(rows, 0.0)
    for s in scores:
        r = rates_at(rows, s + EPSILON)
        if r["rate_b"] > max_rate:
            break
        best = r
    return best


def median(values: list[float]) -> float | None:
    if not values:
        return None
    s = sorted(values)
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2


def passing(result: dict, max_rate: float = 0.10, max_ms: float = 500.0) -> list[str]:
    """Why a checker x mode x dtype result fails the gate ([] = it passes).

    result: evaluate(...) plus "fits_beside_qwen" (bool) and "median_ms_2_4" (float | None)."""
    why = []
    if not result["confirmed_b"]:
        why.append(f"misses {result['must_b'] - result['caught_b']} of {result['must_b']} must-catch cases in B")
    if result["rate_b"] > max_rate:
        why.append(f"false alarms {result['rate_b']:.0%} > {max_rate:.0%}")
    if not result["fits_beside_qwen"]:
        why.append("does not fit beside qwen")
    if result["median_ms_2_4"] is None or result["median_ms_2_4"] >= max_ms:
        why.append(f"median time for 2-4 claims {result['median_ms_2_4']} ms >= {max_ms:.0f} ms")
    return why


def pick(results: list[dict]) -> dict | None:
    """The passing result with the lowest false-alarm rate (b); ties -> smaller peak memory."""
    ok = [r for r in results if not passing(r)]
    return min(ok, key=lambda r: (r["rate_b"], r["peak_mb"])) if ok else None
