"""Fact-check model adapters: pinned, no remote code, same scores as the authors publish."""

import ast
import math
import os
import re
from pathlib import Path

import pytest

from app.rag import check
from app.rag.check import CHECKERS, load_checker

CHECK_PY = Path(check.__file__)


def test_every_checker_is_pinned_to_a_full_commit():
    assert set(CHECKERS) == {
        "hhem-2.1-open",
        "minicheck-roberta-large",
        "minicheck-deberta-v3-large",
        "minicheck-flan-t5-large",
    }
    for name, spec in CHECKERS.items():
        assert spec.name == name
        assert re.fullmatch(r"[0-9a-f]{40}", spec.revision), name
    assert re.fullmatch(r"[0-9a-f]{40}", check.HHEM_BASE.revision)


def _calls(tree: ast.AST) -> list[ast.Call]:
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)]


def _func_name(call: ast.Call) -> str:
    f = call.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def test_no_code_path_trusts_remote_code():
    tree = ast.parse(CHECK_PY.read_text())
    calls = _calls(tree)
    # nobody turns on remote code, in any call
    for call in calls:
        for kw in call.keywords:
            if kw.arg == "trust_remote_code":
                assert isinstance(kw.value, ast.Constant) and kw.value.value is False
    # no direct download: every one goes through load_pinned (40-hex commit, local cache first)
    direct = [c for c in calls if _func_name(c) in {"from_pretrained", "hf_hub_download"}]
    assert not direct, [ast.unparse(c) for c in direct]
    downloads = [c for c in calls if _func_name(c) == "load_pinned"]
    assert downloads, "expected some load_pinned calls"
    for call in downloads:
        assert "revision" in {kw.arg for kw in call.keywords}, ast.unparse(call)
    # model weights come only as safetensors, never pickles
    for call in downloads:
        target = ast.unparse(call.args[0])            # the loader handed to load_pinned
        if target.startswith("AutoModel"):
            kws = {kw.arg: kw.value for kw in call.keywords}
            assert isinstance(kws.get("use_safetensors"), ast.Constant), target
            assert kws["use_safetensors"].value is True, target
    assert not [c for c in calls if ast.unparse(c.func) in {"torch.load", "load"}]


def test_empty_pairs_returns_empty_without_loading(monkeypatch):
    def boom(name):
        raise AssertionError(f"loaded {name}")

    monkeypatch.setattr(check, "_load_model", boom)
    monkeypatch.setattr(check, "_load_tokenizer", boom)
    for name in CHECKERS:
        assert load_checker(name).score([]) == []


def test_load_checker_rejects_an_unknown_name():
    with pytest.raises(KeyError):
        load_checker("nope")


def test_load_checker_gives_the_same_object_each_time():
    assert load_checker("hhem-2.1-open") is load_checker("hhem-2.1-open")


class FakeTokenizer:
    """One token per space-separated word, plus one special token at the end."""

    eos_token = "</s>"

    def __init__(self):
        self.calls = []

    def encode(self, text, add_special_tokens=True):
        self.calls.append(add_special_tokens)
        return text.split() + (["</s>"] if add_special_tokens else [])

    def __call__(self, text):
        return {"input_ids": text.split() + ["</s>"]}


def test_count_tokens_uses_that_checkers_tokenizer_without_special_tokens(monkeypatch):
    fakes = {}

    def fake_tokenizer(name):
        return fakes.setdefault(name, FakeTokenizer())

    monkeypatch.setattr(check, "_load_tokenizer", fake_tokenizer)
    for name in CHECKERS:
        checker = load_checker(name)
        assert checker.max_tokens == 512
        assert checker.count_tokens("three small words") == 3
        assert fakes[name].calls == [False]


@pytest.fixture
def fake_models(monkeypatch):
    """Fake tokenizer, no model download; records every text that reaches the model."""
    tokenizer = FakeTokenizer()
    sent = []

    def fake_run(self, tok, model, texts):
        sent.extend(texts)
        return [0.9] * len(texts)

    monkeypatch.setattr(check, "_load_tokenizer", lambda name: tokenizer)
    monkeypatch.setattr(check, "_load_model", lambda name: object())
    monkeypatch.setattr(check._Adapter, "_run", fake_run)
    return tokenizer, sent


def _longest_passage_that_fits(checker, claim):
    words = 1
    while checker.fits("w " * (words + 1), claim):
        words += 1
    return "w " * words


@pytest.mark.parametrize("name", sorted(CHECKERS))
def test_a_pair_longer_than_max_tokens_is_nan_and_never_reaches_the_model(name, fake_models):
    tokenizer, sent = fake_models
    checker = load_checker(name)
    claim = "The drug did not reduce deaths."
    at_limit = _longest_passage_that_fits(checker, claim)
    too_long = at_limit + "w "  # one more word (keep the space: the fake splits on spaces)

    # The boundary is measured on the real model input: prompt, separators and
    # special tokens included, not just the passage and the claim.
    assert checker.fits(at_limit, claim)
    assert not checker.fits(too_long, claim)
    assert checker.count_tokens(at_limit) + checker.count_tokens(claim) < checker.max_tokens

    scores = checker.score([(at_limit, claim), (too_long, claim), ("short", claim)])
    assert scores[0] == 0.9 and scores[2] == 0.9
    assert math.isnan(scores[1])
    assert len(sent) == 2 and all(claim in text for text in sent)
    assert len(tokenizer(sent[0])["input_ids"]) == checker.max_tokens  # exactly at the limit: scored


def test_only_too_long_pairs_do_not_load_the_model(monkeypatch):
    monkeypatch.setattr(check, "_load_tokenizer", lambda name: FakeTokenizer())
    monkeypatch.setattr(check, "_load_model", lambda name: pytest.fail("model loaded"))
    scores = load_checker("minicheck-roberta-large").score([("w " * 600, "claim")])
    assert len(scores) == 1 and math.isnan(scores[0])


# ---- real models (slow, downloads ~7 GB once into the Hugging Face cache) ----

RUN = os.environ.get("RUN_MODEL_TESTS") == "1"


@pytest.fixture
def one_model_at_a_time():
    """The GPU is shared with the chat model: free each checker after its test."""
    torch = pytest.importorskip("torch")
    check.unload_checkers()
    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats()
    yield
    if torch.cuda.is_available():
        peak = torch.cuda.max_memory_allocated() / 2**20
        print(f"\npeak GPU memory: {peak:.0f} MiB")
    check.unload_checkers()


# The 7 pairs and scores from the HHEM README at the pinned commit (premise, hypothesis).
HHEM_README_PAIRS = [
    ("The capital of France is Berlin.", "The capital of France is Paris."),
    ("I am in California", "I am in United States."),
    ("I am in United States", "I am in California."),
    ("A person on a horse jumps over a broken down airplane.", "A person is outdoors, on a horse."),
    ("A boy is jumping on skateboard in the middle of a red bridge.", "The boy skates down the sidewalk on a red bridge"),
    ("A man with blond-hair, and a brown shirt drinking out of a public water fountain.", "A blond man wearing a brown shirt is reading a book."),
    ("Mark Wahlberg was a fan of Manny.", "Manny was a fan of Mark Wahlberg."),
]
# Far over 512 tokens for every checker: must come back NaN, never a cut-down score.
LONG_PAIR = ("The library is quiet. " * 150, "The drug did not reduce deaths.")
HHEM_README_SCORES = [0.0111, 0.6474, 0.1290, 0.8969, 0.1846, 0.0050, 0.0543]


@pytest.mark.skipif(not RUN, reason="downloads models; RUN_MODEL_TESTS=1")
def test_hhem_matches_its_published_scores(one_model_at_a_time):
    checker = load_checker("hhem-2.1-open")
    scores = checker.score(HHEM_README_PAIRS + [LONG_PAIR])
    print("\nhhem scores:", [round(s, 4) for s in scores])
    assert scores[:-1] == pytest.approx(HHEM_README_SCORES, abs=0.02)
    assert not checker.fits(*LONG_PAIR) and math.isnan(scores[-1])


MINICHECK_DOC = "A group of students gather in the school library to study for their upcoming final exams."


@pytest.mark.skipif(not RUN, reason="downloads models; RUN_MODEL_TESTS=1")
@pytest.mark.parametrize("name", ["minicheck-roberta-large", "minicheck-deberta-v3-large", "minicheck-flan-t5-large"])
def test_minicheck_tells_the_readme_claims_apart(name, one_model_at_a_time):
    checker = load_checker(name)
    supported, unsupported, too_long = checker.score([
        (MINICHECK_DOC, "The students are preparing for an examination."),
        (MINICHECK_DOC, "The students are on vacation."),
        LONG_PAIR,
    ])
    assert not checker.fits(*LONG_PAIR) and math.isnan(too_long)
    print(f"\n{name}: supported {supported:.4f}, unsupported {unsupported:.4f}")
    assert supported > 0.5
    assert unsupported < 0.5
