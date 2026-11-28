"""The scoring rules of the claim-checker measurement (no model needed)."""

import pytest

from app.evals.checker_metrics import (
    Row,
    claim_input,
    claim_passes,
    best_evidence,
    evaluate,
    loosest_within,
    median,
    passes,
    passing,
    pick,
    starts_with_pronoun,
    threshold,
)

NAN = float("nan")


@pytest.mark.parametrize("claim, expected", [
    ("It was introduced in 1990.", True),
    ("It's a rule.", True),
    ("This means the fire grows.", True),
    ("These rules apply.", True),
    ("They cannot.", True),
    ("He said so.", True),
    ("She said so.", True),
    ("That is why.", True),
    ("The rule applies.", False),       # "The" is not a pronoun
    ("Thistles grow.", False),          # word match, not a prefix
    ("Items are sold.", False),
    ("it was lower case.", False),      # claims start with a capital; only the listed words count
    ("Those rules apply.", False),      # not in the owner's list
    ("Itself a rule.", False),          # longer words that start with a pronoun do not count
    ("Theyre wrong.", False),
    ("Thesis one holds.", False),
    ("It, too, holds.", True),          # punctuation right after the pronoun still counts
])
def test_pronoun_start_is_a_whole_word(claim, expected):
    assert starts_with_pronoun(claim) is expected


def test_claim_input_modes():
    fits = lambda text: len(text) < 40   # noqa: E731
    assert claim_input("It is red.", "The cable.", "claim", fits) == ("It is red.", "claim")
    assert claim_input("It is red.", "The cable.", "previous+claim", fits) == ("The cable. It is red.", "previous+claim")
    assert claim_input("The cable is red.", "Before.", "previous+claim", fits) == ("The cable is red.", "claim")
    assert claim_input("It is red.", "", "previous+claim", fits) == ("It is red.", "no-previous")
    long_previous = "A very long previous sentence that does not fit."
    assert claim_input("It is red.", long_previous, "previous+claim", fits) == ("It is red.", "fallback")


def test_nan_never_passes():
    assert not passes(NAN, 0.0)
    assert not passes(None, 0.0)
    assert passes(0.5, 0.5)
    assert not passes(0.4999, 0.5)


def test_threshold_is_just_above_the_highest_must_catch_and_ignores_nan():
    assert threshold([0.1, 0.7, NAN, 0.3]) == pytest.approx(0.7 + 1e-6)
    assert threshold([NAN, None]) == 0.0
    assert threshold([]) == 0.0


def test_claim_passes_via_any_passage_or_the_joined_text():
    assert claim_passes([0.1, 0.9], None, 0.5)
    assert claim_passes([0.1, 0.2], 0.6, 0.5)
    assert not claim_passes([0.1, NAN], None, 0.5)
    assert not claim_passes([0.1, 0.2], NAN, 0.5)


def _rows():
    return [
        Row("m-a1", "unsupported", "A", 0.2),
        Row("m-a2", "unsupported", "A", 0.4),           # sets T = 0.4 + 1e-6
        Row("m-a3", "unsupported", "A", NAN),           # caught (strict), does not move T
        Row("m-b1", "unsupported", "B", 0.39),
        Row("m-b2", "unsupported", "B", NAN),           # caught
        Row("s-1", "supported", "A", 0.9),
        Row("s-2", "supported", "B", 0.4),              # == max must-catch: below T -> alarm in a and b
        Row("s-3", "supported", "B", 0.1, (0.1, 0.95)),  # passes via its other cited passage: alarm in a only
        Row("s-4", "supported", "A", 0.1, (0.1, 0.2), 0.8),   # passes via the joined text: alarm in a only
        Row("s-5", "supported", "A", NAN),              # could not be scored: alarm in a and b
        Row("u-1", "", "A", 0.99),                      # unlabelled: counts in nothing
    ]


def test_evaluate_counts_catches_and_both_false_alarm_rates():
    r = evaluate(_rows())
    assert r["threshold"] == pytest.approx(0.4 + 1e-6)
    assert (r["caught_a"], r["must_a"]) == (3, 3)
    assert (r["caught_b"], r["must_b"]) == (2, 2)
    assert r["confirmed_b"] and r["missed_b"] == []
    assert r["supported"] == 5
    assert set(r["false_alarm_ids_a"]) == {"s-2", "s-3", "s-4", "s-5"}
    assert set(r["false_alarm_ids_b"]) == {"s-2", "s-5"}
    assert r["rate_a"] == pytest.approx(4 / 5) and r["rate_b"] == pytest.approx(2 / 5)
    assert r["nan_must"] == 2 and r["nan_supported"] == 1


def test_a_must_catch_in_b_above_t_is_a_miss():
    rows = [Row("a", "unsupported", "A", 0.3), Row("b", "unsupported", "B", 0.6)]
    r = evaluate(rows)
    assert not r["confirmed_b"] and r["missed_b"] == ["b"]


def test_median():
    assert median([]) is None
    assert median([3.0, 1.0, 2.0]) == 2.0
    assert median([4.0, 1.0, 2.0, 3.0]) == 2.5


def _result(**over):
    base = {"confirmed_b": True, "must_b": 10, "caught_b": 10, "rate_b": 0.05, "fits_beside_qwen": True,
            "median_ms_2_4": 120.0, "peak_mb": 500}
    return {**base, **over}


def test_gate_and_pick():
    assert passing(_result()) == []
    assert len(passing(_result(confirmed_b=False, caught_b=9, rate_b=0.2, fits_beside_qwen=False,
                               median_ms_2_4=600.0))) == 4
    assert passing(_result(rate_b=0.10)) == []          # "at most 10%"
    assert passing(_result(median_ms_2_4=None))         # not measured = not passing
    a = _result(rate_b=0.05, peak_mb=900)
    b = _result(rate_b=0.05, peak_mb=400)                # tie on false alarms -> smaller memory
    c = _result(rate_b=0.01, fits_beside_qwen=False)     # best rate but fails the gate
    assert pick([a, b, c]) is b
    assert pick([c]) is None


def test_loosest_threshold_within_the_false_alarm_ceiling():
    rows = [Row("m1", "unsupported", "A", 0.2), Row("m2", "unsupported", "B", 0.7),
            *[Row(f"s{i}", "supported", "A", 0.5 + i / 100) for i in range(10)]]   # 0.50 ... 0.59
    r = loosest_within(rows, max_rate=0.10)            # 1 of 10 may be flagged: T just above 0.50
    assert r["threshold"] == pytest.approx(0.50 + 1e-6)
    assert r["false_alarms_b"] == 1 and (r["caught_a"], r["caught_b"]) == (1, 0)
    assert loosest_within(rows, max_rate=0.0)["threshold"] == pytest.approx(0.2 + 1e-6)


def test_a_must_catch_claim_that_passes_through_its_joined_passages_is_not_caught_as_seen():
    # e10/k1 in the real data: both cited passages are unsupported alone, but the joined text scores high.
    rows = [Row("m-a", "unsupported", "A", 0.3),
            Row("m-b", "unsupported", "B", 0.1, (0.1, 0.2), 0.9),
            Row("s", "supported", "A", 0.95)]
    r = evaluate(rows)
    assert r["threshold"] == pytest.approx(0.3 + 1e-6)
    assert r["caught_b_per_case"] == 1          # (a): its own passage is below T
    assert r["caught_b"] == 0                   # (b): the student sees no warning
    assert not r["confirmed_b"] and r["missed_b"] == ["m-b"]


def test_threshold_covers_the_best_evidence_of_half_a_must_catch_claims():
    rows = [Row("m-a1", "unsupported", "A", 0.3),
            Row("m-a2", "unsupported", "A", 0.2, (0.2, 0.4), 0.8),   # passes as seen unless T > 0.8
            Row("s1", "supported", "B", 0.85),
            Row("s2", "supported", "B", 0.7)]
    r = evaluate(rows)
    assert r["threshold_per_case"] == pytest.approx(0.3 + 1e-6)
    assert r["threshold"] == pytest.approx(0.8 + 1e-6)
    assert (r["caught_a"], r["must_a"]) == (2, 2)
    assert r["false_alarm_ids_b"] == ["s2"]


def test_joined_alone_counts_and_best_evidence():
    row = Row("x", "supported", "A", 0.1, (), 0.9)   # no claim_scores: its own score plus the joined text
    assert best_evidence(row) == 0.9
    assert evaluate([Row("m", "unsupported", "A", 0.5), row])["false_alarms_b"] == 0
    assert best_evidence(Row("n", "supported", "A", NAN, (NAN,), None)) is None
