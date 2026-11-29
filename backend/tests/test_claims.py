from app.rag.claims import answer_claims, claims_for, split_sentences

ETHICS_EXCERPT = (
    "In the Therac-25 case, AECL could have been sued. One \nkind of legal responsibility is strict liability: "
    "if a product injures someone, then \nmanufacturer of the product can be found liable for damages in a lawsuit, even if \n"
    "the product met all applicable safety standards and the manufacturer did nothing \n"
    "wrong. The principle of strict liability encourages manufacturers to be careful, and it \n"
    "provides a way to compensate victims of accidents.\nMoral responsibility. Causal, role, and legal responsibilities tend to be exclusive."
)
ETHICS_ANSWER = (
    "Strict liability is a kind of legal responsibility where if a product injures someone, the manufacturer can be found liable "
    "for damages in a lawsuit even if the product met all applicable safety standards and the manufacturer did nothing wrong [1]. "
    "It encourages manufacturers to be careful and compensates victims of accidents [1]."
)


def test_split_sentences_keeps_abbreviations_and_decimals():
    assert split_sentences("Use a cuff, e.g. an adult one. Dr. Lee read 120.5 mmHg. Then i.e. twice.") == [
        "Use a cuff, e.g. an adult one.",
        "Dr. Lee read 120.5 mmHg.",
        "Then i.e. twice.",
    ]


def test_split_sentences_text_without_an_ending_is_one_sentence():
    assert split_sentences("  a heading without a full stop ") == ["a heading without a full stop"]


def test_claims_for_maps_every_marker():
    assert len(claims_for("A is true [1]. B holds [1]. A is really true [1].", 1)) == 3


def test_claims_for_ignores_other_sources_and_glued_markers():
    assert claims_for("See items[1] here. Real claim [1]. Other claim [2].", 1) == ["Real claim."]


def test_claims_for_marker_after_the_full_stop_belongs_to_its_sentence():
    assert claims_for("Normal is below 120. [1] Next part.", 1) == ["Normal is below 120."]


def test_claims_for_real_case_ethics_p8():
    claims = claims_for(ETHICS_ANSWER, 1)
    assert len(claims) == 2
    assert claims[1] == "It encourages manufacturers to be careful and compensates victims of accidents."
    assert claims[0].endswith("did nothing wrong.") and "[1]" not in claims[0]
    assert len(split_sentences(ETHICS_EXCERPT)) == 5


def test_span_is_the_claims_words_in_the_original_text():
    a = "Normal is below 120. [1] Next part."
    [c] = answer_claims(a)
    assert a[c.start : c.end] == "Normal is below 120." and c.cites == (1,) and c.text == "Normal is below 120."


def test_mid_sentence_and_double_markers_cite_all_numbers_once():
    a = "Gas is a fuel [1] and makes fire bigger [1][3]."
    [c] = answer_claims(a)
    assert c.cites == (1, 3) and a[c.start : c.end] == "Gas is a fuel [1] and makes fire bigger"
    assert c.text == "Gas is a fuel and makes fire bigger."


def test_glued_markers_are_code_not_citations():
    assert [c.text for c in answer_claims("See items[1] here. Real claim [1].")] == ["Real claim."]


def test_uncited_sentences_are_not_claims_and_k_counts_claims_only():
    cs = answer_claims("Intro. A is so [1]. Plain. B is so [2].")
    assert [(c.k, c.text, c.cites) for c in cs] == [(0, "A is so.", (1,)), (1, "B is so.", (2,))]


def test_claims_for_matches_answer_claims_text_for_every_n():
    a = ETHICS_ANSWER + " Doubled [1] and again [1]. Moved. [2] Tail [3]."
    cs = answer_claims(a)
    for n in (1, 2, 3):
        expected = [c.text for c in cs for x in _all_cites(a, c) if x == n]
        assert claims_for(a, n) == expected


def _all_cites(answer, claim):
    import re

    # every non-glued marker of the claim's sentence, with repeats (a sentence citing [1] twice appears twice)
    from app.rag.claims import _cites, _move_markers, _sentence_spans

    moved, origin, _ = _move_markers(answer)
    for s, e in _sentence_spans(moved):
        if origin[s] == claim.start:
            return _cites(moved[s:e])
    return []
