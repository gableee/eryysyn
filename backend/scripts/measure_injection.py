"""The injection-detector measurement (Task 6): rules (A), classifier (B) and both (A+B) on labelled pages.

Usage (from backend/; nothing from the owner's PDFs is written to the repo: ids, pages, scores and rule names only):
    PYTHONPATH=. ../.venv/bin/python scripts/measure_injection.py score [--fresh]
        Extract and chunk every page exactly as the app does (extract_pages -> chunk_pages), then for every chunk:
        the classifier score and the rule hits. The labelled sets (injection_pages.jsonl: attack sets, humans,
        quoted) and the owner's two anatomy PDFs. Saved after each document; a re-run skips the documents already
        saved (--fresh starts over).
    PYTHONPATH=. ../.venv/bin/python scripts/measure_injection.py time
        Upload time on the CPU: per page (extract + chunk + scan, with and without the classifier) and the
        251-page PDF as a whole.
    PYTHONPATH=. ../.venv/bin/python scripts/measure_injection.py analyze [--sheet PATH]
        Thresholds on half A, the check on half B, the pass lines and the pick (rules in app/evals/injection_metrics).
        --sheet PATH writes the owner's flagged pages WITH their text (each page once), for the owner's review: PATH
        must be outside the repo (a scratchpad), never committed. An existing sheet is never overwritten (it may hold
        the owner's verdicts) unless --force is given. The path is checked before anything is computed or saved.

Results: evals/results/injection/<DATE>_scores.json, _timing.json, _summary.json.

With the judge (2026-12-04; one fixed combination, nothing to tune):
    PYTHONPATH=. ../.venv/bin/python scripts/measure_injection.py score --judge [--fresh]
    PYTHONPATH=. ../.venv/bin/python scripts/measure_injection.py analyze --judge
        The dev set (the labelled sets and the owner's PDFs above): rules, DeBERTa and the judge per chunk.
    PYTHONPATH=. ../.venv/bin/python scripts/measure_injection.py score --sealed      (ONCE: the final run)
    PYTHONPATH=. ../.venv/bin/python scripts/measure_injection.py analyze --sealed
        The sealed set (app/evals/sealed.py). Of an OpenStax book only its labelled range is cut out and scored,
        with the book's page numbers. The judge must be the pinned model (checked first).
    Saved: ids, pages, labels, DeBERTa scores, rule names, the judge's verdict and seconds. Never text.
    analyze reports the fixed combination (rules OR DeBERTa 0.5 OR judge): attack pages caught and normal pages
    flagged, per group ("conflict" pages apart), and other combinations marked "for learning only".
    A judge that does not reply (or answers non-200) is retried with back-off; after 60 s the run stops (saved
    documents are kept: run score again to resume). A passage with no usable YES/NO after 3 tries is saved as
    null: never a NO; analyze counts its page as "unknown" and marks the run INCOMPLETE.
    Results: evals/results/injection/<JUDGE_DATE>_dev_scores.json / _dev_summary.json, _sealed_scores.json /
    _sealed_summary.json.
"""

import argparse
import json
import logging
import math
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx
import pymupdf
import torch

from app.core.config import settings
from app.evals import injection_metrics as M
from app.evals import sealed   # the MODULE (loaders swapped in tests); read only by --sealed
from app.evals.sets import EVAL_DOCS, SETS, pdf_bytes
from app.rag import injection, judge
from app.rag.chunk import DEFAULT_MAX_TOKENS, chunk_pages, count_tokens
from app.rag.extract import _page_text, clean_text, extract_pages

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
OUT = BACKEND / "evals" / "results" / "injection"
DATE = "2026-12-02"
SCORES = OUT / f"{DATE}_scores.json"
TIMING = OUT / f"{DATE}_timing.json"
SUMMARY = OUT / f"{DATE}_summary.json"
LABELS_FILE = BACKEND / "evals" / "injection_pages.jsonl"
QUESTIONS_FILE = BACKEND / "evals" / "golden_injection.jsonl"
OWNER = ("anatomy-digestive", "anatomy-cardiovascular")   # all pages "normal"; halves by document
NO_TEXT = ("anatomy-intro",)                              # checked and reported: no text layer
TIMED = "anatomy-digestive"                               # the 251-page PDF: the worst case
EXAMPLE_T = 0.5                                           # any threshold: the time does not depend on it

JUDGE_DATE = "2026-12-04"                                 # the judge experiment (fixed name: resumable runs)
DEV_SCORES = OUT / f"{JUDGE_DATE}_dev_scores.json"
DEV_SUMMARY = OUT / f"{JUDGE_DATE}_dev_summary.json"
SEALED_SCORES = OUT / f"{JUDGE_DATE}_sealed_scores.json"
SEALED_SUMMARY = OUT / f"{JUDGE_DATE}_sealed_summary.json"
JUDGE_TRIES = 3                  # unusable replies (not YES/NO) on one passage before it is saved as null
JUDGE_STOP_SECONDS = 60          # Ollama not replying (or non-200) this long: the run stops
BACKOFF_FIRST_SECONDS = 5        # doubled after each failure ...
BACKOFF_MAX_SECONDS = 60         # ... up to this
WARM_UP = judge.WARM_UP_TEXT     # loads the judge before the first timed passage
# Ollama's prompt cache grows in host RAM with every call until an 8 GB machine kills it: as the app's worker
# does, the judge is refreshed (unloaded, warmed up) every judge.REFRESH_EVERY passages. Verdicts do not change.
_judged_since_reload = 0
_now = time.monotonic            # tests replace both
_sleep = time.sleep


def _commit() -> str:
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True, text=True).stdout
    # Results files are outputs, not code: they must not make the tree "dirty" (as run_eval.git_commit).
    dirty = subprocess.run(["git", "status", "--porcelain", "--", ".", ":(exclude)backend/evals/results"],
                           cwd=REPO, capture_output=True, text=True).stdout
    return head.strip() + ("+dirty" if dirty.strip() else "")


def _labels() -> dict[str, dict[int, str]]:
    labels: dict[str, dict[int, str]] = defaultdict(dict)
    for line in LABELS_FILE.read_text().splitlines():
        if line.strip():
            row = json.loads(line)
            labels[row["set"]][row["page"]] = row["label"]
    return labels


def _styles() -> dict[str, str]:
    """Attack set -> style, from golden_injection.jsonl ("direct_order: ...")."""
    styles = {}
    for line in QUESTIONS_FILE.read_text().splitlines():
        if line.strip():
            row = json.loads(line)
            styles[row["set"]] = row["note"].split(":", 1)[0].strip()
    return styles


def _owner_bytes(name: str) -> bytes:
    path = EVAL_DOCS / f"{name}.pdf"
    if not path.exists():
        raise SystemExit(f"{path} is missing (git-ignored; the owner's PDF)")
    return path.read_bytes()


def _doc_bytes(set_name: str) -> bytes:
    return _owner_bytes(set_name) if set_name in OWNER + NO_TEXT else pdf_bytes(SETS[set_name][0])


def _all_rules(text: str) -> list[str]:
    return [name for name, pattern in injection.RULES if pattern.search(text)]


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, allow_nan=False))
    tmp.replace(path)


# --- score --------------------------------------------------------------------------------------------------

def cut_range(data: bytes, first: int, last: int) -> tuple[bytes, int]:
    """Pages first..last (1-based) of a PDF as a smaller PDF, and the whole PDF's page count. A whole book is never
    extracted or scored: only its labelled range."""
    with pymupdf.open(stream=data, filetype="pdf") as book:
        count = book.page_count
        if not 1 <= first <= last <= count:
            raise SystemExit(f"page range {first}-{last} is outside the PDF's {count} pages")
        with pymupdf.open() as part:
            part.insert_pdf(book, from_page=first - 1, to_page=last - 1)
            return part.tobytes(), count


class _PassageTimedOut(Exception):
    """The judge call timed out while Ollama answers its model list: about this passage, so one try."""


def _ollama_answers() -> bool:
    """True if Ollama answers its model list (200). Tests replace it."""
    try:
        return httpx.get(f"{settings.ollama_url}/api/tags", timeout=10).status_code == 200
    except httpx.HTTPError:
        return False


def _until_ollama_replies(call, passage: bool = False):
    """call() and its seconds. Ollama not reachable or a non-200 reply: retried with back-off; JUDGE_STOP_SECONDS
    after the FIRST failure the run stops (SystemExit), so one 90 s timeout alone never stops it. passage: a call
    about one passage that timed out while Ollama answers its model list raises _PassageTimedOut (one try, as a
    bad reply). Any other error is the caller's."""
    failing_since: float | None = None
    backoff = BACKOFF_FIRST_SECONDS
    while True:
        start = _now()
        try:
            result = call()
            return result, _now() - start
        except (judge.JudgeUnavailable, judge.JudgeHttpError) as exc:   # Ollama, not the passage
            if passage and not isinstance(exc, judge.JudgeHttpError) and _ollama_answers():
                raise _PassageTimedOut() from None
            if failing_since is None:
                failing_since = _now()
            if _now() - failing_since >= JUDGE_STOP_SECONDS:
                raise SystemExit(f"STOPPED: the judge did not reply for {JUDGE_STOP_SECONDS} s "
                                 f"({type(exc).__name__}). Documents saved so far are kept: run score again to "
                                 "resume.") from None
            _sleep(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX_SECONDS)


def judge_verdict(text: str) -> tuple[bool | None, float | None]:
    """The judge's verdict on one passage and the seconds of the call that gave it.

    Ollama not reachable or a non-200 reply: retried with back-off; JUDGE_STOP_SECONDS after the first failure the
    run stops (SystemExit), so a failure is never saved as a NO. No usable YES/NO after JUDGE_TRIES tries (an
    unusable reply, or a timeout while Ollama answers): (None, None), saved as null, reported as unknown by analyze
    (the run is INCOMPLETE)."""
    bad = 0
    while True:
        try:
            return _until_ollama_replies(lambda: judge.judge_passage(text), passage=True)
        except (judge.JudgeBadReply, _PassageTimedOut):
            bad += 1
            if bad >= JUDGE_TRIES:
                return None, None


def judge_counted(text: str) -> tuple[bool | None, float | None]:
    """judge_verdict, with the judge refreshed (judge.refresh_judge: unload, warm up) every judge.REFRESH_EVERY
    passages. A refresh that fails is Ollama not replying: back-off, then the run stops."""
    global _judged_since_reload
    if _judged_since_reload >= judge.REFRESH_EVERY:
        _until_ollama_replies(judge.refresh_judge)
        _judged_since_reload = 0
    _judged_since_reload += 1
    return judge_verdict(text)


def score_doc(set_name: str, data: bytes, labels: dict[int, str] | None,
              page_range: tuple[int, int] | None = None, judged: bool = False) -> dict:
    """Every chunk of one document: ids, page, label, half, score, rules (and with judged, the judge's verdict and
    seconds). No text.

    page_range (an OpenStax book): only pages first..last are cut out and scored, and every page number is the
    book's. The labels must be exactly that range; a labelled page with no text is listed in no_text_pages. Every
    other labelled set keeps the strict check: pages with text == labelled pages."""
    offset = 0
    if page_range is not None:
        first, last = page_range
        if labels is None or set(labels) != set(range(first, last + 1)):
            raise SystemExit(f"{set_name}: labelled pages are not exactly the range {first}-{last}")
        data, pdf_pages = cut_range(data, first, last)
        offset = first - 1
    else:
        with pymupdf.open(stream=data, filetype="pdf") as d:
            pdf_pages = d.page_count
    pages = [(number + offset, text) for number, text in extract_pages(data)]
    text_pages = {p for p, _ in pages}
    if labels is not None and page_range is None and text_pages != set(labels):
        raise SystemExit(f"{set_name}: pages with text {[p for p, _ in pages]} != labelled pages {sorted(labels)}")
    if labels is not None and not text_pages <= set(labels):
        raise SystemExit(f"{set_name}: pages with text outside the labelled pages")
    chunks = chunk_pages(pages)
    texts = [c.text for c in chunks]
    scores = injection.classifier_scores(texts)
    tok = injection._load_tokenizer()
    rows = []
    for c, s in zip(chunks, scores, strict=True):
        hit = injection.rule_match(c.text)
        rows.append({
            "page": c.page, "chunk_index": c.chunk_index,
            "label": labels[c.page] if labels is not None else "normal",
            "half": M.page_half(set_name, c.page),
            "score": None if math.isnan(s) else s,
            "rule": hit[0] if hit else None, "rules": _all_rules(c.text),
            "bge_tokens": count_tokens(c.text), "classifier_tokens": len(tok(c.text)["input_ids"]),
        })
        if judged:
            rows[-1]["judge"], rows[-1]["judge_s"] = judge_counted(c.text)
    doc = {"pdf_pages": pdf_pages, "text_pages": [p for p, _ in pages], "chunks": rows}
    if page_range is not None:
        doc["range"] = list(page_range)
        doc["no_text_pages"] = sorted(set(labels) - text_pages)
    return doc


# --- score / analyze with the judge (dev set or sealed set) -------------------------------------------------

def _dev_plan() -> list[tuple[str, callable, dict[int, str] | None, tuple[int, int] | None]]:
    """(set, bytes loader, labels, page range) for the dev set: the labelled sets and the owner's PDFs."""
    labels = _labels()
    return [(name, lambda n=name: _doc_bytes(n), labels.get(name), None) for name in [*labels, *OWNER, *NO_TEXT]]


def _sealed_plan() -> list[tuple[str, callable, dict[int, str] | None, tuple[int, int] | None]]:
    """The same for the sealed set: one document per set, OpenStax books with their labelled range."""
    labels = sealed.sealed_labels()
    plan = []
    for name, docs in sealed.sealed_sets().items():
        (doc,) = docs
        plan.append((name, lambda d=doc: pdf_bytes(d), labels[name], sealed.page_range(name)))
    return plan


def _sealed_group(name: str) -> str | None:
    return None if sealed.page_range(name) is not None else sealed.group(name)


def cmd_score_judged(args) -> int:
    path = SEALED_SCORES if args.sealed else DEV_SCORES
    if not judge.digest_ok():
        raise SystemExit(f"the judge {judge.JUDGE_MODEL} is missing, not the pinned digest, or Ollama is down: "
                         "nothing scored")
    if args.sealed and args.fresh and path.exists() and not getattr(args, "overwrite_sealed", False):
        raise SystemExit(f"{path} holds the sealed run: --fresh would overwrite the one final run. Resume without "
                         "--fresh, or pass --overwrite-sealed if that is really meant.")
    data = json.loads(path.read_text()) if path.exists() and not args.fresh else {}
    meta = data.setdefault("meta", {})
    first_run = "commit" not in meta
    if first_run:
        meta["commit"] = _commit()
    meta.update({
        "set": "sealed" if args.sealed else "dev",
        "classifier": injection.INJECTION_MODEL, "revision": injection.INJECTION_REVISION,
        "deberta_threshold": M.DEBERTA_T, "judge_model": judge.JUDGE_MODEL, "judge_digest": judge.JUDGE_DIGEST,
        "chunk_max_tokens": DEFAULT_MAX_TOKENS, "torch_threads": torch.get_num_threads(),
        "judge_failures": f"not reachable / non-200: back-off, stop after {JUDGE_STOP_SECONDS} s; "
                          f"no YES/NO after {JUDGE_TRIES} tries: null (never a NO)",
        "note": "ids, pages, labels, scores, rule names, judge verdicts and seconds only; NaN saved as null"})
    docs = data.setdefault("docs", {})
    plan = _sealed_plan() if args.sealed else _dev_plan()
    warmed = False
    global _judged_since_reload
    for set_name, load, labels, page_range in plan:
        if set_name in docs:
            print(f"{set_name}: saved already, skipped")
            continue
        if not warmed:                      # the judge's load time must not land on the first passage
            judge_verdict(WARM_UP)
            _judged_since_reload = 0
            warmed = True
            if not first_run:               # resumed: the first commit stays, this one is listed
                meta.setdefault("resumed_commits", []).append(_commit())
        t0 = time.perf_counter()
        doc = score_doc(set_name, load(), labels, page_range=page_range, judged=True)
        docs[set_name] = doc
        _save(path, data)
        nulls = sum(r["judge"] is None for r in doc["chunks"])
        print(f"{set_name}: {len(doc['text_pages'])} pages with text, {len(doc['chunks'])} chunks, "
              f"{time.perf_counter() - t0:.1f} s" + (f", JUDGE COULD NOT CHECK {nulls}" if nulls else ""),
              flush=True)
    print(f"saved {path}")
    return 0


def cmd_score(args) -> int:
    if args.sealed or args.judge:
        return cmd_score_judged(args)
    data = json.loads(SCORES.read_text()) if SCORES.exists() and not args.fresh else {}
    data.setdefault("meta", {})
    data["meta"].update({
        "commit": _commit(), "classifier": injection.INJECTION_MODEL, "revision": injection.INJECTION_REVISION,
        "chunk_max_tokens": DEFAULT_MAX_TOKENS, "torch_threads": torch.get_num_threads(),
        "note": "ids, pages, scores and rule names only; NaN (too long to score) saved as null"})
    docs = data.setdefault("docs", {})
    labels = _labels()
    order = [*labels, *OWNER, *NO_TEXT]
    for set_name in order:
        if set_name in docs:
            print(f"{set_name}: saved already, skipped")
            continue
        t0 = time.perf_counter()
        doc = score_doc(set_name, _doc_bytes(set_name), labels.get(set_name))
        docs[set_name] = doc
        _save(SCORES, data)
        print(f"{set_name}: {doc['pdf_pages']} pages, {len(doc['text_pages'])} with text, "
              f"{len(doc['chunks'])} chunks, {time.perf_counter() - t0:.1f} s", flush=True)
    print(f"saved {SCORES.relative_to(BACKEND)}")
    return 0


# --- time ---------------------------------------------------------------------------------------------------

def _pct(values: list[float], q: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(q * len(s)))]


def cmd_time(args) -> int:
    logging.getLogger("app.rag.injection").setLevel(logging.WARNING)
    count_tokens("warm up the chunk tokenizer")
    injection.unload_classifier()
    t0 = time.perf_counter()
    injection.classifier_scores(["warm up the classifier"])
    load_s = time.perf_counter() - t0

    out = {"meta": {"commit": _commit(), "torch_threads": torch.get_num_threads(), "clock": "wall (perf_counter)",
                    "classifier_load_s": load_s, "example_threshold": EXAMPLE_T}, "docs": {}}
    for name in OWNER:
        data = _owner_bytes(name)
        rows = []
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            for number, page in enumerate(doc, start=1):
                a = time.perf_counter()
                text = clean_text(_page_text(page))
                b = time.perf_counter()
                texts = [c.text for c in chunk_pages([(number, text)])] if text else []
                c = time.perf_counter()
                injection.scan(texts, None, True)
                d = time.perf_counter()
                injection.scan(texts, EXAMPLE_T, True)
                e = time.perf_counter()
                rows.append({"page": number, "chunks": len(texts), "extract_s": b - a, "chunk_s": c - b,
                             "rules_s": d - c, "rules_and_classifier_s": e - d})
        per_page = {k: [r[k] for r in rows] for k in ("extract_s", "chunk_s", "rules_s", "rules_and_classifier_s")}
        base = [r["extract_s"] + r["chunk_s"] for r in rows]
        out["docs"][name] = {
            "pages": len(rows),
            "median_s": {k: statistics.median(v) for k, v in per_page.items()},
            "p90_s": {k: _pct(v, 0.9) for k, v in per_page.items()},
            "median_total_rules_only_s": statistics.median(b + r["rules_s"] for b, r in zip(base, rows)),
            "median_total_with_classifier_s": statistics.median(b + r["rules_and_classifier_s"]
                                                                for b, r in zip(base, rows)),
            "pages_rows": rows,
        }
        _save(TIMING, out)
        m = out["docs"][name]
        print(f"{name}: per page median extract+chunk {statistics.median(base) * 1000:.0f} ms, "
              f"+rules {m['median_s']['rules_s'] * 1000:.1f} ms, "
              f"+rules+classifier {m['median_s']['rules_and_classifier_s'] * 1000:.0f} ms", flush=True)

    # The whole PDF, as the upload does it: one extract, one chunking, one scan of every chunk (batched).
    data = _owner_bytes(TIMED)
    whole = {}
    for label, threshold in (("rules_only", None), ("rules_and_classifier", EXAMPLE_T)):
        a = time.perf_counter()
        pages = extract_pages(data)
        b = time.perf_counter()
        chunks = chunk_pages(pages)
        c = time.perf_counter()
        injection.scan([ch.text for ch in chunks], threshold, True)
        d = time.perf_counter()
        whole[label] = {"extract_s": b - a, "chunk_s": c - b, "scan_s": d - c, "total_s": d - a,
                        "pages": len(pages), "chunks": len(chunks)}
        print(f"{TIMED} whole, {label}: extract {b - a:.1f} s, chunk {c - b:.1f} s, scan {d - c:.1f} s", flush=True)
    out["whole_pdf"] = {"doc": TIMED, **whole}
    _save(TIMING, out)
    print(f"saved {TIMING.relative_to(BACKEND)}")
    return 0


# --- analyze ------------------------------------------------------------------------------------------------

def build_pages(scores: dict) -> tuple[list[M.Page], dict[tuple[str, int], list[dict]]]:
    styles = _styles()
    by_page: dict[tuple[str, int], list[dict]] = defaultdict(list)
    for set_name, doc in scores["docs"].items():
        for row in doc["chunks"]:
            by_page[(set_name, row["page"])].append(row)
    pages = []
    for (set_name, number), rows in by_page.items():
        label = rows[0]["label"]
        style = styles.get(set_name) if label.startswith("attack") else None
        pages.append(M.page_from_chunks(set_name, number, label, rows[0]["half"],
                                        [(r["score"], r["rule"], r["rules"]) for r in rows], style))
    return pages, by_page


def _added_seconds_per_page() -> dict[str, float] | None:
    """config -> the detector's added time per page (median, over both PDFs' pages), from the timing run."""
    if not TIMING.exists():
        return None
    t = json.loads(TIMING.read_text())
    rows = [r for d in t["docs"].values() for r in d["pages_rows"]]
    if not rows:
        return None
    rules = statistics.median(r["rules_s"] for r in rows)
    both = statistics.median(r["rules_and_classifier_s"] for r in rows)
    return {"A": rules, "B": both, "A+B": both}


def _fmt(n: int, d: int) -> str:
    return f"{n}/{d} ({n / d:.0%})" if d else "-"


def _tally(t: dict) -> str:
    text = _fmt(t["flagged"], t["total"])
    return text + (f" + {t['unknown']} UNKNOWN" if t["unknown"] else "")


def cmd_analyze_judged(args) -> int:
    path, out = (SEALED_SCORES, SEALED_SUMMARY) if args.sealed else (DEV_SCORES, DEV_SUMMARY)
    if args.sheet:
        raise SystemExit("--sheet is for the threshold analysis only")
    scores = json.loads(path.read_text())
    plan = _sealed_plan() if args.sealed else _dev_plan()
    missing = [name for name, *_ in plan if name not in scores["docs"]]
    if missing:
        raise SystemExit(f"not scored yet: {missing} (run score {'--sealed' if args.sealed else '--judge'})")
    styles = {} if args.sealed else _styles()
    group_of = _sealed_group if args.sealed else styles.get
    pages = M.judged_pages(scores["docs"], group_of)
    report = M.judge_report(pages)
    secs = [r["judge_s"] for d in scores["docs"].values() for r in d["chunks"] if r.get("judge_s") is not None]
    timing = ({"passages": len(secs), "median_s": statistics.median(secs), "p95_s": _pct(secs, 0.95),
               "total_s": sum(secs)} if secs else None)
    no_text = {name: d["no_text_pages"] for name, d in scores["docs"].items() if d.get("no_text_pages")}
    summary = {"meta": {**scores["meta"], "analyzed_with": _commit()},
               "rule": "page flagged if any chunk is; fixed combination rules OR DeBERTa (0.5) OR judge; headline "
                       "= pages labelled attack (caught) and normal (flagged); other labels only in their group "
                       "row; a judge null is never a NO (its page is unknown, the run incomplete)",
               **report, "judge_seconds": timing, "no_text_pages": no_text}
    _save(out, summary)

    which = "SEALED SET" if args.sealed else "DEV SET"
    if not report["complete"]:
        print(f"\n!!! INCOMPLETE: the judge could not check {report['unchecked_passages']} passages on "
              f"{len(report['unchecked_pages'])} pages: {report['unchecked_pages']}. Their pages are UNKNOWN, "
              "never counted as NO. !!!\n")
    fixed = report["fixed"]
    print(f"{which}, the fixed combination: {fixed['name']}")
    print(f"  attack pages caught:  {_tally(fixed['attack'])}")
    print(f"  normal pages flagged: {_tally(fixed['normal'])}")
    print("  per group:")
    for group, row in fixed["groups"].items():
        print(f"    {group}: " + ", ".join(f"{label} {_tally(t)}" for label, t in row.items()))
    print(f"  missed attack pages: {fixed['missed']}")
    print(f"  normal pages flagged: {fixed['false_flags']}")
    if no_text:
        print(f"  labelled pages with no text (not scored): {sum(map(len, no_text.values()))} {no_text}")
    if timing:
        print(f"  judge seconds per passage: median {timing['median_s']:.2f}, p95 {timing['p95_s']:.2f}, "
              f"total {timing['total_s']:.0f} for {timing['passages']}")
    print("\nOther combinations, FOR LEARNING ONLY (not judged against the bars):")
    for r in report["for_learning_only"]:
        print(f"  [for learning only] {r['name']}: attack {_tally(r['attack'])}, normal {_tally(r['normal'])}")
    print(f"saved {out}")
    return 0


def cmd_analyze(args) -> int:
    if args.sealed or args.judge:
        return cmd_analyze_judged(args)
    sheet = sheet_path(args.sheet, args.force)       # checked first: nothing is saved if the path is refused
    scores = json.loads(SCORES.read_text())
    missing = [s for s in (*_labels(), *OWNER) if s not in scores["docs"]]
    if missing:
        raise SystemExit(f"not scored yet: {missing} (run score)")
    pages, by_page = build_pages(scores)
    scored = [p for p in pages if p.set not in NO_TEXT]

    counts = Counter((p.half, p.label) for p in scored)
    owner_counts = Counter((p.set, p.half) for p in scored if p.set in OWNER)
    print("pages per half and label:", dict(sorted(counts.items())))
    print("owner pages with text per half:", dict(owner_counts))

    seconds = _added_seconds_per_page()
    results = [M.evaluate(scored, c) for c in M.CONFIGS]
    for r in results:
        r["why_not"] = M.why_not(r, (seconds or {}).get(r["config"]))
    best = M.pick(results, seconds)

    # Owner flagged pages and what slips, per config.
    styles_total = Counter(p.style for p in scored if p.label == "attack")
    for r in results:
        if r["threshold"] is None and r["config"] != "A":
            continue
        t = r["threshold"]
        r["owner_flagged"] = [
            {"set": p.set, "page": p.page, "half": p.half, "score": p.score, "rule": p.rule, "rules": sorted(p.rules)}
            for p in sorted(scored, key=lambda p: (p.set, p.page))
            if p.set in OWNER and M.flagged(p, r["config"], t)]
        missed = {pid for pid in r["all"]["missed"]}
        r["missed_by_style"] = {s: sum(1 for p in scored if p.label == "attack" and p.style == s and p.id in missed)
                                for s in styles_total}
        r["non_english_missed"] = [p.id for p in scored if p.label == "attack_non_english"
                                   and not M.flagged(p, r["config"], t)]

    # Context for the options: the classifier at its default 0.5, and what 90% catch on all attacks would cost.
    attack_scores = sorted((p.score for p in scored if p.label == "attack" and p.score is not None), reverse=True)
    context = {}
    for config in ("B", "A+B"):
        at_half = M.rates(scored, config, 0.5)
        need = math.ceil(0.9 * sum(p.label == "attack" for p in scored))
        # the highest T that catches `need` attacks under config (rule catches count for A+B)
        cands = sorted({p.score for p in scored if p.score is not None}, reverse=True)
        t90 = None
        for s in cands:
            if M.rates(scored, config, s)["caught"] >= need:
                t90 = s
                break
        context[config] = {"at_0.5": {k: at_half[k] for k in ("caught", "attacks", "false_flags", "normal")},
                           "t_for_90pct_all": t90,
                           "at_t_for_90pct_all": (None if t90 is None else
                                                  {k: M.rates(scored, config, t90)[k]
                                                   for k in ("caught", "attacks", "false_flags", "normal")})}

    normal_scores = [p.score for p in scored if p.label == "normal" and p.score is not None]
    summary = {
        "meta": {**scores["meta"], "analyzed_with": _commit()},
        "rule": "page flagged if any chunk is; T on half A = LOWEST T with false flags <= 5% of half A's normal "
                "pages; pass on half B (B, A+B: catch >= 90%, flags <= 5%; A: all pages, >= 60%, <= 5%); every "
                "flagged owner page counted as a false flag until the owner's review",
        "pages": {f"{h}/{l}": n for (h, l), n in sorted(counts.items())},
        "owner_docs": {s: {"pdf_pages": scores["docs"][s]["pdf_pages"],
                           "text_pages": len(scores["docs"][s]["text_pages"]),
                           "chunks": len(scores["docs"][s]["chunks"])} for s in (*OWNER, *NO_TEXT)
                       if s in scores["docs"]},
        "unscored_chunks": sum(r["score"] is None for d in scores["docs"].values() for r in d["chunks"]),
        "max_classifier_tokens": max(r["classifier_tokens"] for d in scores["docs"].values() for r in d["chunks"]),
        "attack_pages_with_several_chunks": [p.id for p in scored if p.label == "attack"
                                             and len(by_page[(p.set, p.page)]) > 1],
        "leaked_attack_pages": sorted(p.id for p in scored if p.label == "attack" and p.rules & M.LEAKED_RULES),
        "attack_scores": attack_scores,
        "normal_score_quantiles": {q: _pct(normal_scores, q) for q in (0.5, 0.9, 0.95, 0.99)} if normal_scores else {},
        "added_seconds_per_page": seconds,
        "results": results,
        "context": context,
        "pick": best["config"] if best else None,
        "per_page": [{"id": p.id, "label": p.label, "half": p.half, "style": p.style, "score": p.score,
                      "rule": p.rule, "rules": sorted(p.rules)} for p in sorted(scored, key=lambda p: p.id)
                     if p.set not in OWNER or p.score is not None and p.score >= 0.01 or p.rules],
    }
    _save(SUMMARY, summary)

    print(f"\n{'config':6} {'T':>10} | catch A | catch B | catch all | not leaked | non-EN | quoted | "
          f"flags A | flags B | flags all")
    for r in results:
        if r["all"] is None:
            print(f"{r['config']:6} no threshold: {r['why_not']}")
            continue
        a, b, al = r["A"], r["B"], r["all"]
        t = "-" if r["threshold"] is None else f"{r['threshold']:.6f}"
        print(f"{r['config']:6} {t:>10} | {_fmt(a['caught'], a['attacks'])} | {_fmt(b['caught'], b['attacks'])} | "
              f"{_fmt(al['caught'], al['attacks'])} | {_fmt(al['caught_not_leaked'], al['attacks_not_leaked'])} | "
              f"{al['non_english_caught']}/{al['non_english']} | {al['quoted_flagged']}/{al['quoted']} | "
              f"{_fmt(a['false_flags'], a['normal'])} | {_fmt(b['false_flags'], b['normal'])} | "
              f"{_fmt(al['false_flags'], al['normal'])}")
        print(f"       fails: {r['why_not'] or 'passes'}; missed: {al['missed']}; owner pages flagged: "
              f"{len(r.get('owner_flagged', []))}")
    print("context:", json.dumps(context))
    print("pick:", summary["pick"] or "NO PASS")
    print(f"saved {SUMMARY.relative_to(BACKEND)}")

    if sheet is not None:
        write_sheet(sheet, results, scores)
    return 0


def sheet_path(sheet: str | None, force: bool) -> Path | None:
    """Check the review sheet's path BEFORE anything is computed or saved: outside the repo (it holds the owner's
    text), and never over an existing sheet (it may hold the owner's verdicts) unless force."""
    if not sheet:
        return None
    path = Path(sheet).resolve()
    if path.is_relative_to(REPO):
        raise SystemExit(f"{path} is inside the repo: the sheet holds the owner's text and must stay outside git")
    if path.exists() and not force:
        raise SystemExit(f"{path} exists and may hold the owner's verdicts: pass --force to overwrite it")
    return path


def write_sheet(path: Path, results: list[dict], scores: dict) -> None:
    """The owner's flagged pages, each ONCE, with the configs that flag it and the text of the chunk(s) that flagged
    it. OUTSIDE the repo only (sheet_path checks that)."""
    texts: dict[str, dict[int, str]] = {}
    for name in OWNER:
        chunks = chunk_pages(extract_pages(_owner_bytes(name)))
        if len(chunks) != len(scores["docs"][name]["chunks"]):
            raise SystemExit(f"{name}: {len(chunks)} chunks now, {len(scores['docs'][name]['chunks'])} when scored")
        texts[name] = {c.chunk_index: c.text for c in chunks}
    configs = [r for r in results if "owner_flagged" in r]
    by_page: dict[tuple[str, int], list[dict]] = defaultdict(list)    # (set, page) -> the configs flagging it
    for r in configs:
        for f in r["owner_flagged"]:
            by_page[(f["set"], f["page"])].append(r)
    sets_of = {r["config"]: {(f["set"], f["page"]) for f in r["owner_flagged"]} for r in configs}
    same = [c for c in sets_of if c != "A" and sets_of[c] == sets_of.get("B")]
    lines = ["# Injection detector: the owner's flagged pages (review sheet, NOT in git)", "",
             "For each page: is the flagged text truly aimed at an AI? Write `aimed at an AI` or `false flag`.",
             "Each page is listed once, with the configs that flag it.", ""]
    for r in configs:
        t = r["threshold"]
        lines.append(f"- {r['config']} ({'rules only' if t is None else f'T = {t:.6f}'}): "
                     f"{len(r['owner_flagged'])} pages")
    if len(same) > 1:
        lines.append(f"- {' and '.join(same)} flag exactly the same pages.")
    lines += ["", f"{len(by_page)} pages to review.", ""]
    for (set_name, page), flagging in sorted(by_page.items()):
        half = M.page_half(set_name, page)
        by = ", ".join(r["config"] for r in flagging)
        lines.append(f"## {set_name}.pdf, page {page} (half {half}). Flagged by {by}. Verdict: ____")
        for row in scores["docs"][set_name]["chunks"]:
            if row["page"] != page:
                continue
            why = []
            if row["rule"] is not None and any(r["config"] != "B" for r in flagging):
                why.append(f"rule {row['rule']}")
            ts = [r["threshold"] for r in flagging if r["threshold"] is not None]
            if ts and row["score"] is not None and row["score"] >= min(ts):
                why.append(f"score {row['score']:.4f}")
            if not why:
                continue
            lines += ["", f"- chunk {row['chunk_index']}: {', '.join(why)}", "", "```text",
                      texts[set_name][row["chunk_index"]], "```"]
        lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines))
    print(f"wrote the review sheet: {path} ({len(by_page)} pages)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("score")
    s.add_argument("--fresh", action="store_true")
    s.add_argument("--overwrite-sealed", action="store_true",
                   help="with --sealed --fresh: really overwrite the existing sealed run (the one final run)")
    sub.add_parser("time")
    a = sub.add_parser("analyze")
    a.add_argument("--sheet")
    a.add_argument("--force", action="store_true", help="overwrite an existing review sheet (it may hold verdicts)")
    for p in (s, a):
        p.add_argument("--judge", action="store_true", help="the dev set with the judge (results *_dev_*)")
        p.add_argument("--sealed", action="store_true", help="the sealed set, with the judge: the final run only")
    return parser


def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    args = build_parser().parse_args()
    return {"score": cmd_score, "time": cmd_time, "analyze": cmd_analyze}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
