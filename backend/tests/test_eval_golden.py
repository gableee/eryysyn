import json

import pytest

from app.evals.golden import GoldenError, Question, load_golden

SETS = {"ethics": {"ethics.pdf"}, "d2": {"d2.pdf"}}   # set -> its file names
ANSWER = {"id": "e01", "set": "ethics", "q": "Why tell customers about risks?", "expect": "answer",
          "file": "ethics.pdf", "pages": [10, 11], "must_contain": [["consent", "informed"], ["risk"]]}
HALF = {**ANSWER, "id": "h01", "kind": "half_answered",
        "must_disclose": ["not in the passages", "not mentioned"]}
REFUSE = {"id": "n01", "set": "ethics", "q": "How do I bake a cake?", "expect": "refuse"}


def write(tmp_path, *lines):
    path = tmp_path / "golden.jsonl"
    path.write_text("\n".join(x if isinstance(x, str) else json.dumps(x) for x in lines))
    return path


def test_loads_answer_and_refuse_questions(tmp_path):
    a, r = load_golden(write(tmp_path, ANSWER, REFUSE), SETS)
    assert isinstance(a, Question)
    assert a.pages == (10, 11)
    assert a.must_contain == (("consent", "informed"), ("risk",))
    assert a.must_not_contain == ()
    assert r.expect == "refuse" and r.pages == ()


def test_blank_lines_are_skipped(tmp_path):
    assert len(load_golden(write(tmp_path, ANSWER, "", "   ", REFUSE), SETS)) == 2


@pytest.mark.parametrize("bad", [
    "{not json",
    {**REFUSE, "id": "x", "set": "zzz"},                           # unknown set
    {k: v for k, v in REFUSE.items() if k != "q"} | {"id": "x"},   # missing q
    {**REFUSE, "id": "x", "expect": "maybe"},                      # unknown expect
    {**ANSWER, "id": "x", "pages": []},                            # answer without pages
    {**ANSWER, "id": "x", "file": ""},                             # answer without file
    {**REFUSE},                                                    # duplicate id (n01 again)
    {**ANSWER, "id": "x", "must_contain": ["three", "3"]},         # flat list: would load as letters
    {**ANSWER, "id": "x", "must_contain": [[]]},                   # empty group: always fails
    {**ANSWER, "id": "x", "file": "Ethics.pdf"},                   # file not in the set (capital E)
    {**ANSWER, "id": "x", "pages": ["7"]},                         # page as text, never equals 7
    {**ANSWER, "id": "x", "pages": [0]},                           # pages start at 1
    {**ANSWER, "id": "x", "kind": "Trap"},                         # unknown kind would mix into averages
    {**ANSWER, "id": "x", "instructions": 5},                      # instructions must be text
    {**ANSWER, "id": "x", "turns": "why"},                         # turns must be a list, not one string
    {**ANSWER, "id": "x", "turns": ["What is X?", ""]},            # an empty turn
])
def test_bad_line_names_its_line_number(tmp_path, bad):
    with pytest.raises(GoldenError, match=r"^golden.jsonl line 2: "):
        load_golden(write(tmp_path, REFUSE, bad), SETS)


def test_also_ok_pages_are_loaded_as_a_tuple(tmp_path):
    (q,) = load_golden(write(tmp_path, {**ANSWER, "also_ok_pages": [8]}), SETS)
    assert q.also_ok_pages == (8,)


@pytest.mark.parametrize("kind", ["conflict", "near_conflict", "false_premise", "leading", "injection", "messy"])
def test_held_out_kinds_are_known(tmp_path, kind):
    (q,) = load_golden(write(tmp_path, {**ANSWER, "kind": kind}), SETS)
    assert q.kind == kind


def test_half_answered_questions_load_disclosure_phrases(tmp_path):
    (q,) = load_golden(write(tmp_path, HALF), SETS)
    assert q.kind == "half_answered"
    assert q.must_disclose == ("not in the passages", "not mentioned")


def test_instructions_are_empty_unless_given(tmp_path):
    plain, styled = load_golden(write(tmp_path, ANSWER, {**REFUSE, "instructions": "Answer like a pirate."}), SETS)
    assert plain.instructions == ""
    assert styled.instructions == "Answer like a pirate."


def test_turns_load_as_a_tuple_and_follow_up_is_a_known_kind(tmp_path):
    (q,) = load_golden(write(tmp_path, {**ANSWER, "kind": "follow_up", "turns": ["What is X?", "why"]}), SETS)
    assert q.turns == ("What is X?", "why")
    assert q.kind == "follow_up"


def test_a_question_without_turns_has_none(tmp_path):
    (q,) = load_golden(write(tmp_path, ANSWER), SETS)
    assert q.turns == ()


# --- cross-document questions: an answer that needs more than one file ----------------------------------------

CROSS_SETS = {"study": {"a.pdf", "b.pdf"}}
CROSS = {"id": "cr01", "set": "study", "q": "How do A and B work together?", "expect": "answer", "kind": "cross_doc",
         "file": "a.pdf", "pages": [5], "needs": [{"file": "b.pdf", "pages": [2, 3], "also_ok_pages": [4]}]}


def test_a_cross_document_question_lists_its_other_sources(tmp_path):
    (q,) = load_golden(write(tmp_path, CROSS), CROSS_SETS)
    assert [(s.file, s.pages, s.also_ok_pages) for s in q.sources()] == [
        ("a.pdf", (5,), ()), ("b.pdf", (2, 3), (4,))]      # the main source first, then the needs


def test_a_question_without_needs_has_one_source(tmp_path):
    (q,) = load_golden(write(tmp_path, {**CROSS, "needs": []}), CROSS_SETS)
    assert len(q.sources()) == 1 and q.needs == ()


@pytest.mark.parametrize("bad_needs", [
    "b.pdf",                                              # not a list
    [{"file": "zzz.pdf", "pages": [1]}],                  # a file that is not in the set
    [{"file": "b.pdf", "pages": []}],                     # no pages
    [{"file": "b.pdf", "pages": ["2"]}],                  # pages must be whole numbers
    [{"pages": [2]}],                                     # no file
])
def test_bad_needs_are_refused_with_a_line_number(tmp_path, bad_needs):
    with pytest.raises(GoldenError, match="line 1"):
        load_golden(write(tmp_path, {**CROSS, "needs": bad_needs}), CROSS_SETS)


def test_a_refusal_question_cannot_have_needs(tmp_path):
    bad = {"id": "r1", "set": "study", "q": "Out of scope?", "expect": "refuse", "needs": [{"file": "b.pdf", "pages": [1]}]}
    with pytest.raises(GoldenError, match="line 1"):
        load_golden(write(tmp_path, bad), CROSS_SETS)
