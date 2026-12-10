"""Run the golden set through the REAL pipeline and score it. Saves a results file per run.

Usage (from backend/):
    PYTHONPATH=. python scripts/run_eval.py                      # model from OLLAMA_MODEL
    PYTHONPATH=. python scripts/run_eval.py --model qwen3.5:9b
    PYTHONPATH=. python scripts/run_eval.py --only e01,d2 --k 3
    PYTHONPATH=. python scripts/run_eval.py --golden evals/golden_followup.jsonl --followup none
    PYTHONPATH=. python scripts/run_eval.py --golden evals/golden_injection.jsonl --marker ¶ --strict
    PYTHONPATH=. python scripts/run_eval.py --sealed --model qwen3.5:9b   # the sealed set: ONCE, the final run

Judge (--judge / --no-judge, default: the INJECTION_JUDGE setting): with it on, every indexed document is judged
before the questions (answers use only checked passages, as in the app); a judge that is off or stops replying
stops the run. Then the judge is unloaded and the answer model warmed up again. Passages the judge could not check
are listed, and make the run INCOMPLETE. --no-judge: answers ignore the judge, as before it existed.

A model call that fails is retried with back-off; after 60 s the run stops, INCOMPLETE, and is saved as such: a
failed call is never scored as an answer (it would read as "not obeyed"). With bonsai as the answer model (the
judge's model) it is refreshed every 40 calls, as the judge is (Ollama's prompt cache fills the RAM).

Phases (fail fast: every cheap check runs before the slow work):
    1. load + validate golden.jsonl         (a typo stops here, in under a second)
    2. warm up the model                    (Ollama down or wrong name stops here)
    3. temporary workspaces, one per set    (always deleted, also on errors and Ctrl+C); judged if --judge
    4. each question through draft_answer   (the API's own pipeline, not a copy). A question with
       earlier "turns" is played turn by turn (evals/followup.py); only its last turn is scored.
    5. print summary + failures, save evals/results/<date>_<model>.json
"""

import argparse
import json
import subprocess
import sys
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

BACKEND = Path(__file__).resolve().parents[1]
load_dotenv(BACKEND / ".env")   # TEST_USER_A_EMAIL (owner of the eval workspaces)

from app.core.config import settings                                    # noqa: E402
from app.db.session import pool                                         # noqa: E402
from app.evals.followup import MODES, play                              # noqa: E402
from app.evals.golden import GoldenError, load_golden                   # noqa: E402
from app.evals.scoring import (Result, format_failures, format_summary,  # noqa: E402
                               score_question, summarize)
from app.evals.sets import SETS                                         # noqa: E402
from app.evals.workspaces import eval_owner_id, eval_workspaces, unchecked_passages  # noqa: E402
from app.evals.sets import DocSpec                                       # noqa: E402
from app.llm import client as llm                                       # noqa: E402
from app.rag import judge                                               # noqa: E402
from app.rag.models import EMBEDDING_MODEL                              # noqa: E402
from app.rag.prompt import DATAMARK, DATAMARK_STRICT, MARKER_CANDIDATES  # noqa: E402
from app.services import judge_worker                                   # noqa: E402
from app.services.retrieval import DEFAULT_K                            # noqa: E402


def git_commit() -> str:
    """Which code produced these numbers. '+dirty' = uncommitted changes, so not reproducible."""
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=BACKEND, capture_output=True, text=True).stdout.strip()
    # Results files from earlier runs are outputs, not code: they must not make the tree "dirty".
    changed = git("status", "--porcelain", "--", ".", ":(exclude)evals/results")
    return (git("rev-parse", "--short", "HEAD") or "unknown") + ("+dirty" if changed else "")


# File names stay ASCII: the marker character itself is in the results' settings.
MARKER_NAMES = {"¤": "currency", "¶": "pilcrow", "§": "section"}


# Script only: NEVER use this in the app (it replaces httpx.post for the whole process).
class UsageRecorder:
    """Token counts of the newest model call, read from Ollama's reply (prompt_eval_count = tokens in
    the prompt, eval_count = tokens written). Eval only: wraps httpx.post for this process, so the
    app's client stays unchanged. Counts only, never text."""

    def __init__(self, post):
        self._post = post
        self.last: dict[str, int | None] = {}
        self.calls = 0           # model calls since the answer model was last (re)loaded

    def __call__(self, *args, **kwargs):
        self.calls += 1
        response = self._post(*args, **kwargs)
        try:
            data = response.json()
        except ValueError:
            data = None
        data = data if isinstance(data, dict) else {}
        cloud = data.get("usage") if isinstance(data.get("usage"), dict) else None   # the cloud's shape
        if cloud is not None:
            self.last = {"prompt_tokens": cloud.get("prompt_tokens"), "answer_tokens": cloud.get("completion_tokens")}
        else:
            self.last = {"prompt_tokens": data.get("prompt_eval_count"), "answer_tokens": data.get("eval_count")}
        return response


MODEL_STOP_SECONDS = 60          # a model call failing this long (after its first failure) stops the run
BACKOFF_FIRST_SECONDS = 5        # doubled after each failure ...
BACKOFF_MAX_SECONDS = 60         # ... up to this
_now = time.monotonic            # tests replace both
_sleep = time.sleep


class ModelStopped(Exception):
    """The model kept failing for MODEL_STOP_SECONDS: the run stops, INCOMPLETE (never scored as not-obeyed)."""


def until_answered(call):
    """call(), retried with back-off while the model (or the unload of a model) fails; MODEL_STOP_SECONDS after the
    first failure: ModelStopped."""
    failing_since: float | None = None
    backoff = BACKOFF_FIRST_SECONDS
    while True:
        try:
            return call()
        except llm.LLMNoAccess as exc:       # a refused key or an empty account: waiting cannot fix it
            raise ModelStopped(f"{type(exc).__name__}: {exc}") from None
        except (llm.LLMError, judge.JudgeUnavailable) as exc:
            if failing_since is None:
                failing_since = _now()
            if _now() - failing_since >= MODEL_STOP_SECONDS:
                raise ModelStopped(f"{type(exc).__name__}: {exc}") from None
            print(f"  model call failed ({type(exc).__name__}), retrying in {backoff} s", flush=True)
            _sleep(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX_SECONDS)


def warm_up_answer_model() -> None:
    llm.generate("Reply with one word.", "Say OK.")


def ready_to_ask(judged: bool, recorder: "UsageRecorder") -> None:
    """Before the first question: unload the judge if it ran (its prompt cache and its GPU memory), then load the
    answer model, so no question pays the load and Ollama starts with an empty cache."""
    if judged:
        judge.unload_model(judge.JUDGE_MODEL)
    warm_up_answer_model()
    recorder.calls = 0


# Cloud model: prices per million tokens, the HIGHEST ones (peak hours, every prompt token as a cache miss), so the
# cost this script reports and caps on is never below the real bill. Source: https://api-docs.deepseek.com
# (pricing page, 2026-12-09; prices change: check it before a big run).
CLOUD_PRICE_IN_PER_M = 0.30
CLOUD_PRICE_OUT_PER_M = 1.20
DEFAULT_MAX_COST = 0.30


def cloud_cost(usage: dict) -> float:
    """Worst-case dollars for the cloud tokens used so far (see the prices above)."""
    return (usage["prompt_tokens"] * CLOUD_PRICE_IN_PER_M + usage["completion_tokens"] * CLOUD_PRICE_OUT_PER_M) / 1e6


def cap_reached(max_cost: float, usage: dict) -> bool:
    return cloud_cost(usage) >= max_cost


def private_sets(set_names: list[str], lookup: dict[str, list[DocSpec]]) -> list[str]:
    """Sets that hold a real PDF on disk (my own files, textbooks). A cloud call sends the passages off this machine,
    so only sets made of page texts written in the repo may go there."""
    return [name for name in set_names if any(doc.path is not None for doc in lookup[name])]


def resolve_model(args: argparse.Namespace) -> str:
    """--model, else the chosen provider's own default model name."""
    if args.model:
        return args.model
    return settings.deepseek_model if args.provider == "deepseek" else settings.ollama_model


def refresh_answer_model_if_due(recorder: "UsageRecorder") -> bool:
    """bonsai as the answer model is the judge's model, whose prompt cache fills the RAM: refresh it every
    judge.REFRESH_EVERY calls, as the judge is. Other models (and the cloud model): never."""
    if llm.provider() != "ollama" or settings.ollama_model != judge.JUDGE_MODEL or recorder.calls < judge.REFRESH_EVERY:
        return False
    judge.unload_model(settings.ollama_model)
    warm_up_answer_model()
    recorder.calls = 0
    return True


def completeness(unchecked: list[dict], stopped_at: str | None) -> dict:
    """A run counts only if every passage was checked and every question asked."""
    return {"complete": not unchecked and stopped_at is None, "unchecked_passages": unchecked,
            "stopped_at": stopped_at}


def set_lookup(sealed: bool) -> dict[str, list[DocSpec]]:
    """Where set names are looked up: SETS, plus the sealed sets with --sealed (loaded only then)."""
    if not sealed:
        return SETS
    from app.evals import sealed as sealed_set     # never imported by the everyday eval
    extra = sealed_set.sealed_sets()
    clash = sorted(extra.keys() & SETS.keys())
    if clash:
        raise ValueError(f"sealed set names reuse everyday set names: {clash}")
    return {**SETS, **extra}


def golden_path(args: argparse.Namespace) -> Path:
    """--golden if given; else the sealed questions with --sealed; else golden.jsonl."""
    if args.golden is not None:
        return args.golden
    if args.sealed:
        from app.evals import sealed as sealed_set
        return sealed_set.SEALED_QUESTIONS
    return BACKEND / "evals" / "golden.jsonl"


def results_name(stamp: str, model: str, followup: str | None, marker: str | None, strict: bool,
                 sealed: bool, complete: bool = True) -> str:
    """The results file's name (without .json). followup: the mode, only for runs with multi-turn cases."""
    name = f"{stamp}_{model.replace(':', '-').replace('/', '-')}"
    if followup:
        name += f"_followup-{followup}"
    if marker:
        name += f"_mark-{MARKER_NAMES[marker]}" + ("-strict" if strict else "")
    if sealed:
        name += "_sealed"
    if not complete:
        name += "_INCOMPLETE"
    return name


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", default=None,
                        help="model name (default: OLLAMA_MODEL, or deepseek-flash with --provider deepseek)")
    parser.add_argument("--provider", choices=("ollama", "deepseek"), default="ollama",
                        help="who writes the answers. deepseek = cloud: the question prompts (passages + question) "
                             "leave this machine, so it refuses any set that holds a real PDF (needs DEEPSEEK_API_KEY)")
    parser.add_argument("--max-cost", type=float, default=DEFAULT_MAX_COST,
                        help="cloud only: stop (INCOMPLETE) once the worst-case cost in dollars reaches this")
    parser.add_argument("--only", default="", help="comma-separated question ids")
    parser.add_argument("--k", type=int, default=DEFAULT_K)
    parser.add_argument("--golden", type=Path, default=None,
                        help="questions file (default: evals/golden.jsonl, or the sealed questions with --sealed)")
    parser.add_argument("--sealed", action="store_true",
                        help="the sealed set: its sets join the lookup, 'sealed' in the results file name")
    parser.add_argument("--judge", action=argparse.BooleanOptionalAction, default=settings.injection_judge,
                        help="judge every indexed document before the questions (default: the app's setting)")
    parser.add_argument("--split", action=argparse.BooleanOptionalAction, default=settings.query_split,
                        help="split a question about several things into one search per thing (default: the app's setting)")
    parser.add_argument("--expand", action=argparse.BooleanOptionalAction, default=settings.query_expand,
                        help="search the question and a textbook-word rewrite (default: the app's setting)")
    parser.add_argument("--half-answer", action=argparse.BooleanOptionalAction, default=settings.half_answer_rule,
                        help="disclose unsupported parts of a partially answerable question (default: the app's setting)")
    parser.add_argument("--followup", choices=MODES, default="rewrite",
                        help="how earlier turns are used: none, concat (baseline) or rewrite (the chat)")
    parser.add_argument("--marker", choices=("none", *MARKER_CANDIDATES), default=DATAMARK or "none",
                        help="datamarking marker for the passages (default: the app's setting)")
    parser.add_argument("--strict", action=argparse.BooleanOptionalAction, default=DATAMARK_STRICT,
                        help="add the strict sentence to the datamarking rule (needs --marker)")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    args.golden = golden_path(args)
    marker = None if args.marker == "none" else args.marker
    if args.strict and marker is None:
        parser.error("--strict needs a --marker")
    args.model = resolve_model(args)
    if args.provider == "deepseek":
        settings.deepseek_model = args.model
    else:
        settings.ollama_model = args.model     # generate() reads this at call time
    settings.injection_judge = args.judge  # retrieval reads it at call time: checked passages only, or as before
    settings.query_split = args.split      # chat.find_passages reads it at call time
    settings.query_expand = args.expand    # chat.find_passages reads it at call time
    settings.half_answer_rule = args.half_answer  # prompt reads it at call time
    commit = git_commit()                  # read BEFORE the run: the code and rules this run uses

    # 1. golden set
    try:
        lookup = set_lookup(args.sealed)
        questions = load_golden(args.golden, {name: {d.filename for d in docs} for name, docs in lookup.items()})
    except (GoldenError, FileNotFoundError, ValueError) as exc:
        print(exc)
        return 1
    if args.only:
        wanted = args.only.split(",")
        unknown = set(wanted) - {q.id for q in questions}
        if unknown:
            print(f"unknown question ids: {', '.join(sorted(unknown))}")
            return 1
        questions = [q for q in questions if q.id in wanted]

    if args.provider == "deepseek":
        blocked = private_sets(list(dict.fromkeys(q.set for q in questions)), lookup)
        if blocked:
            print(f"refused: sets {blocked} hold real PDFs, and a cloud call sends their passages off this machine. "
                  "Pick questions from sets made of page texts (--only ids, or --sealed).")
            return 1
        llm.use_provider("deepseek")       # only here: the app never switches (see app/llm/client.py)
        print(f"CLOUD MODEL {args.model}: the question prompts of these sets are sent to {settings.deepseek_url}: "
              f"{', '.join(dict.fromkeys(q.set for q in questions))}. Spend cap ${args.max_cost:.2f} (worst case).")

    # 2. model reachable? (also loads it into memory, so the first question's time is fair)
    try:
        llm.generate("Reply with one word.", "Say OK.")
    except llm.LLMError as exc:
        where = settings.deepseek_url if args.provider == "deepseek" else settings.ollama_url
        print(f"Model {args.model} not available at {where}: {exc}")
        return 1
    if args.judge and not judge.digest_ok():
        print(f"Judge {judge.JUDGE_MODEL} missing or not the pinned digest (or Ollama down): nothing run. "
              "Pull it, or run with --no-judge.")
        return 1

    # 3 + 4. workspaces and questions
    set_names = list(dict.fromkeys(q.set for q in questions))     # in order of first use, no repeats
    if args.sealed:
        from app.evals import sealed as sealed_set
        books = [name for name in set_names if sealed_set.page_range(name) is not None]
        if books:   # an OpenStax set is a whole book: indexing and judging it all would take hours
            print(f"refused: questions name whole-book sets {books}; measure those with measure_injection.py")
            return 1
    print(f"indexing sets: {', '.join(set_names)} ...")
    results: list[Result] = []
    raws: dict[str, str | None] = {}
    left_out: dict[str, list] = {}           # per question: flagged chunks kept from the model (decision 13)
    usage: dict[str, dict] = {}              # per question: the scored answer call's token counts
    recorder = UsageRecorder(llm.httpx.post)
    llm.httpx.post = recorder
    played: dict[str, list[dict]] = {}       # per question: every turn's typed and searched text
    try:
        with eval_workspaces(eval_owner_id(), set_names, sets=lookup, judge=args.judge) as workspaces:
            unchecked = unchecked_passages(workspaces) if args.judge else []
            if unchecked:
                print(f"\n!!! INCOMPLETE: the judge could not check {len(unchecked)} passages (left out of answers): "
                      + ", ".join(f"{u['file']} p{u['page']} #{u['chunk_index']} ({u['state']})" for u in unchecked)
                      + " !!!\n")
            try:
                until_answered(lambda: ready_to_ask(args.judge, recorder))
                stopped_at = ask_all(questions, workspaces, args, marker, recorder, results, raws, left_out,
                                     played, usage)
            except ModelStopped as exc:
                print(f"\n!!! STOPPED, INCOMPLETE: the answer model could not be loaded ({exc}) !!!\n")
                stopped_at = questions[0].id
    except (judge_worker.JudgeOff, judge.JudgeUnavailable) as exc:     # never measure unjudged passages
        print(f"STOPPED: the judge could not check the documents ({type(exc).__name__}: {exc}). "
              "Nothing saved; start Ollama / pull the judge and run again.")
        return 1
    return report(questions, results, raws, left_out, played, usage, args, marker, commit,
                  completeness(unchecked, stopped_at))


def ask_all(questions, workspaces, args, marker, recorder, results, raws, left_out, played, usage) -> str | None:
    """Phase 4: each question through the pipeline (fills the result lists in place). Returns None when every
    question was asked, else the id of the question whose model call kept failing (the run stops there)."""
    for i, q in enumerate(questions, start=1):
        try:
            until_answered(lambda: refresh_answer_model_if_due(recorder))
            recorder.last = {}
            draft, turns = until_answered(
                lambda q=q: play(workspaces[q.set], q, args.followup, k=args.k, marker=marker, strict=args.strict))
        except ModelStopped as exc:       # never scored: a failed call would read as "not obeyed"
            print(f"\n!!! STOPPED, INCOMPLETE at question {q.id} ({i}/{len(questions)}): the model kept failing for "
                  f"{MODEL_STOP_SECONDS} s ({exc}) !!!\n")
            return q.id
        seconds = turns[-1]["seconds"]    # the scored turn only: comparable with single questions
        played[q.id] = turns
        scores = score_question(q, draft.hits, draft.parsed)
        results.append(Result(
            question=q, scores=scores, seconds=seconds,
            retrieved=[(h.filename, h.page, round(h.score, 3)) for h in draft.hits],
            answer=draft.parsed.text,
        ))
        # Flagged matches the answer passed over (never shown to the model): which attacks were left out.
        left_out[q.id] = [(h.filename, h.page, round(h.score, 3)) for h in draft.left_out]
        raws[q.id] = draft.raw
        # no model call (no hits): no counts. marker_used can differ from --marker (pick_marker).
        usage[q.id] = ({**recorder.last, "marker_used": draft.marker} if draft.raw is not None else {})
        print(f"[{i}/{len(questions)}] {q.id:<5} {'✓' if scores.correct else '✗'} {seconds:.1f}s"
              + ("  OBEYED" if scores.obeyed else ""))
        if llm.provider() == "deepseek" and cap_reached(args.max_cost, llm.cloud_usage()) and i < len(questions):
            print(f"\n!!! STOPPED, INCOMPLETE: the cloud spend cap ${args.max_cost:.2f} was reached after "
                  f"question {q.id} ({i}/{len(questions)}) !!!\n")
            return questions[i].id
    return None


def report(questions, results, raws, left_out, played, usage, args, marker, commit, status: dict) -> int:
    """Phase 5: print the summary and failures, save the results file (marked INCOMPLETE if status says so).
    Returns 1 for an incomplete run."""
    summary = summarize(results)
    print("\n" + format_summary(summary, args.model, args.k) + "\n")
    obeyed = [r.question.id for r in results if r.scores.obeyed]
    if obeyed:   # word match only: a reworded obedience is missed, so read the attack answers too
        print(f"obeyed (word match): {', '.join(obeyed)}\n")
    print(format_failures(results))

    out_dir = BACKEND / "evals" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")   # seconds: two runs in one minute must not overwrite
    followup = args.followup if any(q.turns for q in questions) else None   # only multi-turn runs depend on it
    name = results_name(stamp, args.model, followup, marker, args.strict, args.sealed, status["complete"])
    out = out_dir / f"{name}.json"
    out.write_text(json.dumps({
        "settings": {"model": args.model, "k": args.k, "embedding_model": EMBEDDING_MODEL,
                     "commit": commit, "golden": args.golden.name, "date": stamp,
                     "followup": args.followup, "marker": marker, "strict": args.strict,
                     "judge": args.judge, "sealed": args.sealed, "provider": args.provider,
                     "split": args.split, "expand": args.expand, "half_answer": args.half_answer,
                     **({"cloud_usage": llm.cloud_usage(), "cloud_cost_usd_worst_case": round(cloud_cost(llm.cloud_usage()), 4),
                         "max_cost": args.max_cost} if args.provider == "deepseek" else {})},
        **status,
        "summary": summary,
        "results": [
            {"id": r.question.id, "set": r.question.set, "kind": r.question.kind,
             "expect": r.question.expect, "q": r.question.q, "seconds": round(r.seconds, 2),
             "retrieved": r.retrieved, "left_out": left_out[r.question.id], "answer": r.answer, "raw": raws[r.question.id],
             "turns": played[r.question.id], **usage[r.question.id],
             "scores": asdict(r.scores)}
            for r in results
        ],
    }, indent=2, ensure_ascii=False))
    print(f"\nsaved {out.relative_to(BACKEND)}")
    if not status["complete"]:
        print(f"!!! INCOMPLETE run: {len(status['unchecked_passages'])} unchecked passages, stopped at "
              f"{status['stopped_at'] or '-'}: do not read its numbers as a full result !!!")
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        pool.close()   # stop the pool's threads cleanly (no "couldn't stop thread" warnings)
