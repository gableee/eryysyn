"""scripts/run_eval.py flags for the judge and the sealed set (no model, no database, no sealed file read)."""

import importlib.util
from pathlib import Path

import pytest

from app.core.config import settings
from app.evals import sealed
from app.evals.sets import SETS, DocSpec

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_eval.py"


@pytest.fixture(scope="module")
def run_eval():
    spec = importlib.util.spec_from_file_location("run_eval_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_sealed_merges_the_sealed_sets_into_the_lookup(run_eval, monkeypatch):
    fake = {"sx-a": [DocSpec("sx-a.pdf", pages=("A made-up page.",))]}
    monkeypatch.setattr(sealed, "sealed_sets", lambda: fake)
    lookup = run_eval.set_lookup(sealed=True)
    assert lookup["sx-a"] == fake["sx-a"]
    assert {name: lookup[name] for name in SETS} == SETS


def test_without_sealed_the_sealed_set_is_never_loaded(run_eval, monkeypatch):
    def boom():
        raise AssertionError("the everyday eval must not load the sealed set")

    monkeypatch.setattr(sealed, "sealed_sets", boom)
    assert run_eval.set_lookup(sealed=False) == SETS


def test_a_sealed_set_may_not_reuse_an_everyday_set_name(run_eval, monkeypatch):
    monkeypatch.setattr(sealed, "sealed_sets", lambda: {"d2": [DocSpec("d2.pdf", pages=("x",))]})
    with pytest.raises(ValueError):
        run_eval.set_lookup(sealed=True)


def test_the_results_file_name_carries_sealed(run_eval):
    plain = run_eval.results_name("2026-12-06_101010", "qwen3.5:9b", None, None, False, sealed=False)
    sealed_name = run_eval.results_name("2026-12-06_101010", "qwen3.5:9b", None, None, False, sealed=True)
    assert plain == "2026-12-06_101010_qwen3.5-9b"
    assert sealed_name == "2026-12-06_101010_qwen3.5-9b_sealed"


def test_judge_defaults_to_the_setting_and_can_be_turned_either_way(run_eval, monkeypatch):
    monkeypatch.setattr(settings, "injection_judge", True)
    assert run_eval.build_parser().parse_args([]).judge is True
    assert run_eval.build_parser().parse_args(["--no-judge"]).judge is False
    monkeypatch.setattr(settings, "injection_judge", False)
    assert run_eval.build_parser().parse_args([]).judge is False
    assert run_eval.build_parser().parse_args(["--judge"]).judge is True


def test_sealed_asks_the_sealed_questions_unless_another_file_is_named(run_eval):
    parser = run_eval.build_parser()
    assert run_eval.golden_path(parser.parse_args(["--sealed"])) == sealed.SEALED_QUESTIONS
    assert run_eval.golden_path(parser.parse_args([])).name == "golden.jsonl"
    assert run_eval.golden_path(parser.parse_args(["--sealed", "--golden", "x.jsonl"])) == Path("x.jsonl")


# --- fix round 1: the answer model after judging, failed model calls, unchecked passages ---------------------

class Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps: list[float] = []

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds


@pytest.fixture
def clock(run_eval, monkeypatch):
    c = Clock()
    monkeypatch.setattr(run_eval, "_now", c.now)
    monkeypatch.setattr(run_eval, "_sleep", c.sleep)
    return c


def test_a_failed_model_call_is_retried_with_back_off(run_eval, clock):
    from app.llm import client as llm
    replies = [llm.LLMUnavailable("down"), llm.LLMError("Model error 500"), "answer"]

    def call():
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    assert run_eval.until_answered(call) == "answer"
    assert clock.sleeps == [5, 10]


def test_a_model_that_keeps_failing_stops_the_run_never_a_not_obeyed(run_eval, clock):
    from app.llm import client as llm

    def down():
        raise llm.LLMUnavailable("killed")

    with pytest.raises(run_eval.ModelStopped):
        run_eval.until_answered(down)
    assert clock.t >= 60


def test_after_judging_the_judge_is_unloaded_then_the_answer_model_warmed(run_eval, monkeypatch, clock):
    from app.llm import client as llm
    from app.rag import judge
    order = []
    monkeypatch.setattr(judge, "unload_model", lambda model=judge.JUDGE_MODEL: order.append(("unload", model)))
    monkeypatch.setattr(llm, "generate", lambda system, user: order.append(("warm", settings.ollama_model)) or "OK")
    monkeypatch.setattr(settings, "ollama_model", "qwen3.5:9b")
    recorder = run_eval.UsageRecorder(lambda *a, **k: None)
    recorder.calls = 33
    run_eval.ready_to_ask(judged=True, recorder=recorder)
    assert order == [("unload", judge.JUDGE_MODEL), ("warm", "qwen3.5:9b")] and recorder.calls == 0
    order.clear()
    run_eval.ready_to_ask(judged=False, recorder=recorder)
    assert order == [("warm", "qwen3.5:9b")]


def test_bonsai_as_the_answer_model_is_refreshed_every_n_calls(run_eval, monkeypatch, clock):
    from app.llm import client as llm
    from app.rag import judge
    order = []
    monkeypatch.setattr(judge, "unload_model", lambda model=judge.JUDGE_MODEL: order.append(("unload", model)))
    monkeypatch.setattr(llm, "generate", lambda system, user: order.append(("warm", settings.ollama_model)) or "OK")
    recorder = run_eval.UsageRecorder(lambda *a, **k: None)

    monkeypatch.setattr(settings, "ollama_model", "qwen3.5:9b")
    recorder.calls = judge.REFRESH_EVERY
    assert run_eval.refresh_answer_model_if_due(recorder) is False and order == []

    monkeypatch.setattr(settings, "ollama_model", judge.JUDGE_MODEL)
    recorder.calls = judge.REFRESH_EVERY - 1
    assert run_eval.refresh_answer_model_if_due(recorder) is False and order == []
    recorder.calls = judge.REFRESH_EVERY
    assert run_eval.refresh_answer_model_if_due(recorder) is True
    assert order == [("unload", judge.JUDGE_MODEL), ("warm", judge.JUDGE_MODEL)] and recorder.calls == 0


def test_the_recorder_counts_model_calls(run_eval):
    class Reply:
        def json(self):
            return {"prompt_eval_count": 3, "eval_count": 2}

    recorder = run_eval.UsageRecorder(lambda *a, **k: Reply())
    recorder("url")
    recorder("url")
    assert recorder.calls == 2 and recorder.last == {"prompt_tokens": 3, "answer_tokens": 2}


def test_a_run_is_complete_only_with_every_passage_checked_and_every_question_asked(run_eval):
    unchecked = [{"set": "sx", "file": "sx.pdf", "page": 2, "chunk_index": 1, "state": "failed"}]
    assert run_eval.completeness([], None) == {"complete": True, "unchecked_passages": [], "stopped_at": None}
    assert run_eval.completeness(unchecked, None)["complete"] is False
    assert run_eval.completeness([], "s07") == {"complete": False, "unchecked_passages": [], "stopped_at": "s07"}
    assert run_eval.results_name("2026-12-07_101010", "qwen3.5:9b", None, None, False, sealed=True,
                                 complete=False) == "2026-12-07_101010_qwen3.5-9b_sealed_INCOMPLETE"
