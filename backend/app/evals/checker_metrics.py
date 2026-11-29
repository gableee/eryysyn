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


# --- Second decision (owner, 2026-11-29): a 90% catch floor -------------------------------------------------
# On half A, T is the HIGHEST (strictest) threshold whose false alarms on A's supported cases are at most 10%,
# counted as the student sees them. Confirmed on half B: catch rate >= 90% and false alarms <= 10%, both as seen.
# Pick: highest catch rate on all must-catch cases, then fewer false alarms, then less memory.

MIN_CATCH = 0.90


def pick_floor_threshold(supported_a: list[Row], max_rate: float = 0.10) -> float | None:
    """The highest T at which at most max_rate of these supported rows get a warning (as the student sees it).

    A supported row gets a warning iff its best evidence is < T (or it has none: NaN = not supported). So with k
    alarms allowed, T is the (k - unscorable + 1)-th lowest best evidence: that row and everything above it pass
    (passes() is >=, so a row exactly at T passes; rows tied with it pass too). None if the unscorable rows alone
    exceed k. Raises on an empty list: with no supported cases there is no false-alarm rate to hold T down.
    """
    if not 0 < max_rate < 1:
        raise ValueError(f"max_rate must be between 0 and 1 (exclusive), got {max_rate}")
    if not supported_a:
        raise ValueError("no supported cases in half A: the floor rule cannot pick a threshold")
    allowed = math.floor(max_rate * len(supported_a) + 1e-9)
    evidence = sorted(e for e in (best_evidence(r) for r in supported_a) if e is not None)
    unscorable = len(supported_a) - len(evidence)
    j = allowed - unscorable                     # how many scorable rows may still be flagged
    return evidence[j] if j >= 0 else None


def half_rates(rows: list[Row], t: float, half: str | None = None) -> dict:
    """Catches and false alarms as the student sees them, in one half (or all rows with half=None)."""
    rows = [r for r in rows if half is None or r.half == half]
    must = [r for r in rows if r.expect == "unsupported"]
    supported = [r for r in rows if r.expect == "supported"]
    missed = [r.id for r in must if seen_passes(r, t)]
    alarms = [r.id for r in supported if not seen_passes(r, t)]
    return {"caught": len(must) - len(missed), "must": len(must), "missed": missed,
            "catch_rate": (len(must) - len(missed)) / len(must) if must else None,
            "false_alarms": len(alarms), "supported": len(supported), "false_alarm_ids": alarms,
            "fa_rate": len(alarms) / len(supported) if supported else None}


def evaluate_floor(rows: list[Row], max_rate: float = 0.10) -> dict:
    """T from half A's supported cases, then the rates on A, on B (the check) and on all cases (the pick)."""
    t = pick_floor_threshold([r for r in rows if r.expect == "supported" and r.half == "A"], max_rate)
    if t is None:
        return {"threshold": None, "A": None, "B": None, "all": None}
    return {"threshold": t, "A": half_rates(rows, t, "A"), "B": half_rates(rows, t, "B"),
            "all": half_rates(rows, t)}


def passing_floor(result: dict, max_rate: float = 0.10, min_catch: float = MIN_CATCH,
                  max_ms: float = 500.0) -> list[str]:
    """Why a result fails the floor gate ([] = it passes). result: evaluate_floor(...) plus "fits_beside_qwen",
    "median_ms_2_4" and optionally "candidate" (False = a dtype the model would not run in: never picked)."""
    if result.get("candidate") is False:
        return ["not a candidate dtype", *passing_floor({**result, "candidate": True}, max_rate, min_catch, max_ms)]
    if result["threshold"] is None:
        return [f"no threshold keeps half A's false alarms <= {max_rate:.0%} (too many unscorable)"]
    why = []
    b = result["B"]
    if b["catch_rate"] is None or b["catch_rate"] < min_catch:
        why.append(f"catches {b['caught']}/{b['must']} in B < {min_catch:.0%}")
    if b["fa_rate"] is None or b["fa_rate"] > max_rate:
        why.append(f"false alarms in B {b['false_alarms']}/{b['supported']} > {max_rate:.0%}")
    if not result["fits_beside_qwen"]:
        why.append("does not fit beside qwen")
    if result["median_ms_2_4"] is None or result["median_ms_2_4"] >= max_ms:
        why.append(f"median time for 2-4 claims {result['median_ms_2_4']} ms >= {max_ms:.0f} ms")
    return why


def pick_floor(results: list[dict]) -> dict | None:
    """The passing result with the highest catch rate on all must-catch cases; ties -> fewer false alarms (all),
    then smaller peak memory."""
    ok = [r for r in results if not passing_floor(r)]
    return min(ok, key=lambda r: (-r["all"]["catch_rate"], r["all"]["false_alarms"], r["peak_mb"])) if ok else None
