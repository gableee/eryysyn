"""The claim-checking rules shared by the app (services/claim_check.py) and the measurement (evals/checker_metrics.py),
in one place so the two cannot drift apart. Pure functions, no model."""

import math
import re
from collections.abc import Iterable

PRONOUN_START = re.compile(r"(?:It|This|That|They|These|He|She)\b")
JOIN = "\n\n"   # between the cited passages when they are checked joined (citation order)


def starts_with_pronoun(claim: str) -> bool:
    return PRONOUN_START.match(claim) is not None


def is_nan(score: float | None) -> bool:
    return score is None or math.isnan(score)


def passes(score: float | None, threshold: float) -> bool:
    """Supported at this threshold. NaN (or None = no evidence) never passes."""
    return not is_nan(score) and score >= threshold


def claim_passes(passage_scores: Iterable[float | None], joined_score: float | None, t: float) -> bool:
    """A claim passes if any one cited passage, or the cited passages joined, scores >= t."""
    return any(passes(s, t) for s in passage_scores) or passes(joined_score, t)
