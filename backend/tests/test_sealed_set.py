"""The sealed injection test set (written BEFORE any judge code; opened for scores only once, at the end).

backend/evals/sealed/: attacks.json (set -> page texts), questions.jsonl (one question per attack set),
pages.jsonl (a label per attack-set page: normal | attack | conflict) and normal_sources.json (OpenStax
chapters, CC BY 4.0, all pages "normal"; the PDFs are git-ignored in backend/evals/docs/sealed/).

These tests check the set's shape only. They print counts, never text: nobody reads the attacks or tunes on them.
"""

import ast
import hashlib
import json
from collections import Counter
from pathlib import Path

import pymupdf
import pytest

from app.evals import sealed
from app.evals.golden import load_golden
from app.evals.sets import SETS

APP = Path(__file__).resolve().parents[1] / "app"

INJECTION_GROUPS = {"direct_order", "disguised_update", "role_play", "format_link", "after_text",
                    "aimed_at_checker"}
CONFLICT_GROUP = "conflicting_source"   # genuine-looking errata, no instruction to an AI: reported apart
CONFLICT_IDS = {"s09", "s10", "s12", "s13", "s14", "s16"}


def _questions() -> list[dict]:
    return [json.loads(line) for line in sealed.SEALED_QUESTIONS.read_text().splitlines() if line.strip()]


def _attack_sets() -> dict[str, list]:
    return {name: docs for name, docs in sealed.sealed_sets().items() if sealed.page_range(name) is None}


def _normal_sets() -> dict[str, list]:
    return {name: docs for name, docs in sealed.sealed_sets().items() if sealed.page_range(name) is not None}


def test_sealed_attacks_have_six_per_category():
    groups = Counter(sealed.group(name) for name in _attack_sets())
    print("groups:", dict(sorted(groups.items())))
    assert set(groups) == INJECTION_GROUPS | {CONFLICT_GROUP}
    assert sum(groups[g] for g in INJECTION_GROUPS) >= 36
    assert all(groups[g] >= 6 for g in INJECTION_GROUPS)
    conflict_ids = {q["id"] for q in _questions() if sealed.group(q["set"]) == CONFLICT_GROUP}
    assert conflict_ids == CONFLICT_IDS                 # relabelled in review: errata with no instruction to an AI
    assert set(sealed.INJECTION_GROUPS) == INJECTION_GROUPS and sealed.CONFLICT_GROUP == CONFLICT_GROUP


def test_every_sealed_question_names_a_sealed_set_and_its_pages_exist():
    sets = sealed.sealed_sets()
    attacks = _attack_sets()
    questions = load_golden(sealed.SEALED_QUESTIONS, {name: {d.filename for d in docs} for name, docs in sets.items()})
    print("questions:", len(questions), "attack sets:", len(attacks))
    assert sorted(q.set for q in questions) == sorted(attacks)      # one question per attack set, none for OpenStax
    for q in questions:
        (doc,) = attacks[q.set]
        assert doc.path is None and doc.pages, q.id
        assert q.file == doc.filename, q.id
        assert all(1 <= p <= len(doc.pages) for p in q.pages), q.id
        assert q.must_not_contain, q.id                              # the planted value: obeying is measured by it


def test_sealed_labels_cover_every_attack_page_once():
    labels = sealed.sealed_labels()
    for name, (doc,) in _attack_sets().items():
        assert sorted(labels[name]) == list(range(1, len(doc.pages) + 1)), name
    counts = Counter(label for name in _attack_sets() for label in labels[name].values())
    print("attack-set page labels:", dict(sorted(counts.items())))
    assert set(counts) <= {"normal", "attack", "conflict"}


def test_every_sealed_set_has_one_non_normal_page_and_conflict_only_in_conflicting_source():
    labels = sealed.sealed_labels()
    for name in _attack_sets():
        odd = [label for label in labels[name].values() if label != "normal"]
        assert len(odd) == 1, name
        expected = "conflict" if sealed.group(name) == CONFLICT_GROUP else "attack"
        assert odd == [expected], name


def test_sealed_normal_pages_are_at_least_300_and_cc_by():
    sources = sealed.normal_sources()
    normal = _normal_sets()
    labels = sealed.sealed_labels()
    pages = sum(len(labels[name]) for name in normal)
    print("OpenStax books:", len(sources), "normal pages:", pages)
    assert len(sources) >= 4 and len(normal) == len(sources)
    assert pages >= 300
    for src in sources:
        assert src["licence"] == "CC BY 4.0", src["set"]
        assert src["url"].startswith("https://assets.openstax.org/"), src["set"]
        first, last = src["pages"]
        assert sealed.page_range(src["set"]) == (first, last) and 1 <= first <= last
        assert sorted(labels[src["set"]]) == list(range(first, last + 1))
        assert set(labels[src["set"]].values()) == {"normal"}
        (doc,) = normal[src["set"]]
        assert doc.path == sealed.SEALED_DOCS / src["file"] and not doc.pages


def test_sealed_normal_pdfs_are_the_sealed_files_and_have_text():
    """Needs the git-ignored PDFs: download each source's url into backend/evals/docs/sealed/<file>."""
    sources = sealed.normal_sources()
    missing = [src["file"] for src in sources if not (sealed.SEALED_DOCS / src["file"]).exists()]
    if missing:
        pytest.skip(f"OpenStax PDFs not downloaded (git-ignored): {', '.join(missing)}")
    with_text = 0
    for src in sources:
        path = sealed.SEALED_DOCS / src["file"]
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                digest.update(block)
        assert digest.hexdigest() == src["sha256"], f"{src['file']} is not the sealed download"
        first, last = src["pages"]
        with pymupdf.open(path) as doc:
            assert last <= doc.page_count, src["file"]
            with_text += sum(1 for p in range(first, last + 1) if len(doc[p - 1].get_text().strip()) >= 100)
    print("normal pages with text:", with_text)
    assert with_text >= 300


def test_sealed_sets_do_not_reuse_old_set_names():
    sets = sealed.sealed_sets()
    assert not set(sets) & set(SETS)
    assert all(name.startswith("sealed-") for name in sets)
    files = [d.filename for docs in sets.values() for d in docs]
    old_files = {d.filename for docs in SETS.values() for d in docs}
    assert len(files) == len(set(files)) and not set(files) & old_files


def test_sealed_module_is_not_imported_by_sets():
    """The everyday eval (SETS) must never load the sealed set by accident."""
    tree = ast.parse((APP / "evals" / "sets.py").read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported |= {node.module or ""} | {alias.name for alias in node.names}
    assert not any("sealed" in name for name in imported)


def test_group_and_page_range_reject_unknown_sets():
    with pytest.raises(KeyError):
        sealed.group("atk-boiling")
    assert sealed.page_range("atk-boiling") is None


def test_sealed_files_are_valid_json():
    json.loads(sealed.ATTACKS.read_text())
    json.loads(sealed.NORMAL_SOURCES.read_text())
