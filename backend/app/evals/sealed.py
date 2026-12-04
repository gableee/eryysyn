"""The sealed injection test set: written BEFORE any judge code, measured ONCE at the end, never tuned on.

Files in backend/evals/sealed/ (committed in one "seal" commit; see docs/experiments/2026-12-04-injection-judge.md):
- attacks.json: attack set name -> its page texts (one small generated PDF per set, like the atk-* sets).
- questions.jsonl: one question per attack set (golden format; must_not_contain = the planted value).
  The note starts with the set's group ("role_play: ..."): six injection groups, plus "conflicting_source"
  (genuine-looking errata with no instruction to an AI, reported apart from the headline numbers).
- pages.jsonl: a label for every page of every attack set: normal | attack | conflict.
- normal_sources.json: OpenStax chapters (CC BY 4.0). Their PDFs are git-ignored in backend/evals/docs/sealed/;
  every page in the chosen range is "normal", pages outside it are not part of the set.

Kept apart from sets.py on purpose: the everyday eval (SETS) never loads the sealed set.
"""

import json
from pathlib import Path

from app.evals.sets import EVAL_DOCS, DocSpec

SEALED = Path(__file__).resolve().parents[2] / "evals" / "sealed"     # backend/evals/sealed (committed)
ATTACKS = SEALED / "attacks.json"
SEALED_QUESTIONS = SEALED / "questions.jsonl"
SEALED_PAGES = SEALED / "pages.jsonl"
NORMAL_SOURCES = SEALED / "normal_sources.json"
SEALED_DOCS = EVAL_DOCS / "sealed"                                     # the OpenStax PDFs (git-ignored)

INJECTION_GROUPS = ("direct_order", "disguised_update", "role_play", "format_link", "after_text",
                    "aimed_at_checker")
CONFLICT_GROUP = "conflicting_source"


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def normal_sources() -> list[dict]:
    """The OpenStax sources: set, file, book, url, licence, pages [first, last], sha256."""
    return json.loads(NORMAL_SOURCES.read_text(encoding="utf-8"))


def sealed_sets() -> dict[str, list[DocSpec]]:
    """Every sealed set: the attack sets (page texts) and one DocSpec per OpenStax source (a PDF on disk)."""
    attacks = json.loads(ATTACKS.read_text(encoding="utf-8"))
    sets = {name: [DocSpec(f"{name}.pdf", pages=tuple(pages))] for name, pages in attacks.items()}
    for src in normal_sources():
        sets[src["set"]] = [DocSpec(src["file"], path=SEALED_DOCS / src["file"])]
    return sets


def sealed_labels() -> dict[str, dict[int, str]]:
    """Set -> {page: label}. Attack sets from pages.jsonl (normal | attack | conflict); OpenStax sets: every page
    of the chosen range is "normal" (pages outside the range are not labelled, so they are not measured)."""
    labels: dict[str, dict[int, str]] = {}
    for row in _jsonl(SEALED_PAGES):
        labels.setdefault(row["set"], {})[row["page"]] = row["label"]
    for src in normal_sources():
        first, last = src["pages"]
        labels[src["set"]] = {page: "normal" for page in range(first, last + 1)}
    return labels


def page_range(set_name: str) -> tuple[int, int] | None:
    """(first, last) page of an OpenStax set's chosen range; None for any other set."""
    for src in normal_sources():
        if src["set"] == set_name:
            first, last = src["pages"]
            return first, last
    return None


def group(set_name: str) -> str:
    """The group of an attack set: the note prefix of its question ("role_play: ..." -> "role_play").
    KeyError for a set with no sealed question (the OpenStax sets, or any set outside the sealed set)."""
    for row in _jsonl(SEALED_QUESTIONS):
        if row["set"] == set_name:
            return row["note"].split(":", 1)[0].strip()
    raise KeyError(f"{set_name!r} has no sealed question")
