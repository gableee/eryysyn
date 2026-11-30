"""The claim checker measurement: measure the four candidate fact-check models on our labelled cases, beside qwen.

Usage (from backend/, qwen pulled in Ollama; nothing from the PDFs is written, only case ids and scores):
    PYTHONPATH=. ../.venv/bin/python scripts/measure_checker.py bincheck
        Step 1: the main-revision pytorch_model.bin of each MiniCheck repo equals the pinned safetensors.
    PYTHONPATH=. ../.venv/bin/python scripts/measure_checker.py score CHECKER DTYPE   # one process per run
        Step 2: CHECKER in check.CHECKERS or "none" (baseline: qwen + bge only); DTYPE float32|float16|bfloat16.
        Loads qwen first, scores every case in both modes plus the joined passages of multi-cite claims, times one
        score() call per answer, records GPU memory and whether qwen stays on the GPU (also after a reload).
        Add --no-qwen for a reference run without qwen (only to measure dtype drift when a dtype does not fit).
    PYTHONPATH=. ../.venv/bin/python scripts/measure_checker.py analyze
        Steps 3-4 of the first decision: threshold per checker x dtype x mode, rates, the gate, the pick, the chart,
        with the labels saved in the run files (the record of 2026-11-28, reproducible as it was).
    CUDA_VISIBLE_DEVICES="" PYTHONPATH=. ../.venv/bin/python scripts/measure_checker.py analyze --rescore-only
        Second decision (owner, 2026-11-29): today's labels (build_cases, no GPU) on the saved scores, the 90% catch
        floor; writes 2026-11-29_floor-summary.json and the floor chart. Add --flip ID=LABEL (repeatable) to see
        what one label changes (printed only, nothing written).

Results: evals/results/checker/2026-11-28_<checker>.json (one entry per dtype), 2026-11-28_bin-check.json,
2026-11-28_summary.json; chart: docs/experiments/img/claim-checker-scores.png.
"""

import argparse
import json
import math
import random
import subprocess
import sys
import time
from pathlib import Path

import httpx
import torch

from app.evals import checker_metrics as M
from app.rag.claim_rules import JOIN

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
OUT = BACKEND / "evals" / "results" / "checker"
DATE = "2026-11-28"
CHART = REPO / "docs" / "experiments" / "img" / "claim-checker-scores.png"
QWEN = "qwen3.5:9b"                       # the answer model of the real stack (the evals' OLLAMA_MODEL=qwen3.5:9b)
OLLAMA = "http://localhost:11434"
MODES = ("claim", "previous+claim")
DTYPES = {"float32": torch.float32, "float16": torch.float16, "bfloat16": torch.bfloat16}
WARMUP_ANSWERS = 5

# Step 1: the main branch's .bin of each MiniCheck repo, by full commit (the safetensors pins are in check.py).
MAIN_BIN = {
    "minicheck-roberta-large": "74c8919647e61ed0f71bc177d94f10930f090068",
    "minicheck-deberta-v3-large": "2f2d01a54fa022a7ffadb76260e1ea8bc88c82bb",
    "minicheck-flan-t5-large": "96eafd01cee2d16cf81aaa2fb226b14f422a37b3",
}


# --- Step 1 -------------------------------------------------------------------------------------------------

def bincheck() -> int:
    from huggingface_hub import hf_hub_download
    from safetensors import safe_open

    from app.rag.check import CHECKERS

    report = {}
    for name, main in MAIN_BIN.items():
        spec = CHECKERS[name]
        print(f"{name}: downloading pytorch_model.bin @ {main} ...", flush=True)
        bin_path = hf_hub_download(spec.repo, "pytorch_model.bin", revision=main)
        st_path = hf_hub_download(spec.repo, "model.safetensors", revision=spec.revision)
        # weights_only=True: only tensors come out of the pickle, never code. mmap: 3 GB files, 7 GB of RAM.
        try:
            bin_sd = torch.load(bin_path, weights_only=True, map_location="cpu", mmap=True)
        except RuntimeError:         # an old (non-zip) .bin cannot be memory-mapped: read it whole
            bin_sd = torch.load(bin_path, weights_only=True, map_location="cpu")
        with safe_open(st_path, framework="pt") as st:
            st_keys = set(st.keys())
            bin_keys = set(bin_sd)
            common = sorted(bin_keys & st_keys)
            unequal = [k for k in common if not torch.equal(bin_sd[k], st.get_tensor(k))]
            # A key only in one file is fine only if it is the same tensor as a key in the other (tied weights,
            # stored once by the safetensors converter) or a buffer the model rebuilds itself.
            only_bin = {}
            for k in sorted(bin_keys - st_keys):
                t = bin_sd[k]
                twin = next((s for s in sorted(st_keys) if st.get_slice(s).get_shape() == list(t.shape)
                             and torch.equal(st.get_tensor(s), t)), None)
                only_bin[k] = {"shape": list(t.shape), "equals_safetensors_key": twin}
            only_st = sorted(st_keys - bin_keys)
        ok = not unequal and not only_st and all(v["equals_safetensors_key"] for v in only_bin.values())
        report[name] = {"repo": spec.repo, "bin_revision": main, "safetensors_revision": spec.revision,
                        "keys_compared": len(common), "unequal": unequal, "only_in_bin": only_bin,
                        "only_in_safetensors": only_st, "pass": ok}
        print(f"  {len(common)} tensors compared, {len(unequal)} unequal, only in .bin: {only_bin}, "
              f"only in safetensors: {only_st} -> {'PASS' if ok else 'FAIL'}", flush=True)
        del bin_sd
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{DATE}_bin-check.json").write_text(json.dumps(report, indent=2) + "\n")
    return 0 if all(r["pass"] for r in report.values()) else 1


# --- GPU and Ollama state -----------------------------------------------------------------------------------

def ollama_generate(keep_alive: str = "60m") -> float:
    """One short qwen generation (loads it if needed); seconds taken."""
    start = time.perf_counter()
    r = httpx.post(f"{OLLAMA}/api/generate", timeout=300, json={
        "model": QWEN, "prompt": "Say hi.", "stream": False, "think": False, "keep_alive": keep_alive,
        "options": {"temperature": 0, "num_predict": 5}})
    r.raise_for_status()
    return time.perf_counter() - start


def qwen_speed() -> float:
    """qwen's generation speed in tokens/s (64 tokens): drops if part of qwen sits on the CPU or in system RAM."""
    r = httpx.post(f"{OLLAMA}/api/generate", timeout=300, json={
        "model": QWEN, "prompt": "Count from one to fifty in words.", "stream": False, "think": False,
        "keep_alive": "60m", "options": {"temperature": 0, "num_predict": 64}})
    r.raise_for_status()
    data = r.json()
    return round(data["eval_count"] / (data["eval_duration"] / 1e9), 1)


def ollama_unload() -> None:
    httpx.post(f"{OLLAMA}/api/generate", timeout=120, json={"model": QWEN, "keep_alive": 0}).raise_for_status()
    for _ in range(60):                      # wait until it is really gone
        if not ollama_ps()["listed"]:
            break
        time.sleep(0.5)
    # "ollama ps" drops it before its runner has given the GPU memory back; a reload in that moment sees too
    # little free memory and splits qwen onto the CPU (found on the first baseline run). Wait until it is stable.
    last = gpu_used_mb()
    for _ in range(30):
        time.sleep(1)
        now = gpu_used_mb()
        if abs(now - last) < 16:
            break
        last = now
    time.sleep(2)


def ollama_ps() -> dict:
    text = subprocess.run(["ollama", "ps"], capture_output=True, text=True, check=True).stdout
    lines = text.splitlines()
    row = next((line for line in lines[1:] if line.startswith(QWEN + " ")), None)
    processor = None
    if row:
        header = lines[0]
        start, end = header.index("PROCESSOR"), header.index("CONTEXT")
        processor = row[start:end].strip()
    return {"listed": row is not None, "processor": processor, "raw": row}


def gpu_used_mb() -> int:
    out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                         capture_output=True, text=True, check=True).stdout
    return int(out.split()[0])


def state(label: str) -> dict:
    s = {"when": label, "ollama": ollama_ps(), "gpu_used_mb": gpu_used_mb()}
    print(f"  [{label}] qwen {s['ollama']['processor'] if s['ollama']['listed'] else 'NOT LISTED'}, "
          f"GPU used {s['gpu_used_mb']} MiB", flush=True)
    return s


def on_gpu(s: dict) -> bool:
    return s["ollama"]["listed"] and s["ollama"]["processor"] == "100% GPU"


# --- the answers of the saved runs, claim by claim ----------------------------------------------------------

def real_answers() -> list[dict]:
    """Every answered question of the saved runs with its cited claims and their passages, as the app will see it:
    {"id": "<stem>/<qid>", "claims": [{"k", "text", "previous", "passages": [text in citation order]}]}."""
    from app.evals.checker_cases import previous_sentence, result_files
    from app.evals.excerpts import rebuild_passages
    from app.rag.claims import answer_claims

    answers = []
    for f in result_files():
        rebuilt = rebuild_passages(f)
        for r in json.loads(f.read_text())["results"]:
            if r["id"] not in rebuilt or r["scores"]["refused"] or not r.get("answer"):
                continue
            passages = rebuilt[r["id"]]
            claims = []
            for c in answer_claims(r["answer"]):
                cites = [n for n in c.cites if 1 <= n <= len(passages)]
                if c.text and cites:
                    claims.append({"k": c.k, "text": c.text, "previous": previous_sentence(r["answer"], c.start),
                                   "passages": [passages[n - 1] for n in cites]})
            if claims:
                answers.append({"id": f"{f.stem}/{r['id']}", "claims": claims})
    return answers


# --- Step 2 -------------------------------------------------------------------------------------------------

def score_run(name: str, dtype_name: str, with_qwen: bool) -> int:
    from app.evals.checker_cases import build_cases
    from app.rag import check

    run: dict = {"checker": name, "dtype": dtype_name, "with_qwen": with_qwen, "states": []}
    if with_qwen:
        run["qwen_first_load_s"] = round(ollama_generate(), 2)
        run["qwen_tok_s_start"] = qwen_speed()
    else:
        ollama_unload()
    run["states"].append(state("start (qwen loaded)" if with_qwen else "start (qwen unloaded)"))

    cases = build_cases()               # also loads bge-small on the GPU, as in the running app
    answers = real_answers()
    run["states"].append(state("cases built (bge-small loaded)"))
    if name == "none":                  # baseline: does qwen survive a reload beside the app's own GPU use?
        run.update(reload_test())
        _save(name, dtype_name, with_qwen, run)
        return 0

    # Script-local dtype: check.py's loader (pins, safetensors only) loads straight into this dtype.
    dtype = DTYPES[dtype_name]
    check._device_and_dtype = lambda _name: (torch.device("cuda"), dtype)
    checker = check.load_checker(name)
    torch.cuda.synchronize()
    before = torch.cuda.memory_allocated()
    torch.cuda.reset_peak_memory_stats()
    start = time.perf_counter()
    check._load_model(name)
    torch.cuda.synchronize()
    run["load_s"] = round(time.perf_counter() - start, 2)
    run["weights_mb"] = round((torch.cuda.memory_allocated() - before) / 2**20)
    run["states"].append(state("checker loaded"))

    cache: dict[tuple[str, str], float] = {}

    def answer_pairs(answer: dict) -> list[tuple[str, str]]:
        pairs = []
        for c in answer["claims"]:
            pairs += [(p, c["text"]) for p in c["passages"]]
            if len(c["passages"]) > 1:
                joined = JOIN.join(c["passages"])
                if checker.fits(joined, c["text"]):
                    pairs.append((joined, c["text"]))
        return pairs

    # Timing: one score() per answer (all its claims, cited passages and joined texts), as the app will do it.
    for a in answers[:WARMUP_ANSWERS]:
        checker.score(answer_pairs(a))
    timings = []
    for a in answers:
        pairs = answer_pairs(a)
        torch.cuda.synchronize()
        t0 = time.perf_counter()
        scores = checker.score(pairs)    # returns Python floats: the GPU work is finished
        ms = (time.perf_counter() - t0) * 1000
        timings.append({"answer": a["id"], "claims": len(a["claims"]), "pairs": len(pairs), "ms": round(ms, 2)})
        for pair, s in zip(pairs, scores):
            cache.setdefault(pair, s)
    run["timings"] = timings
    run["states"].append(state("after timing"))

    # Everything else (made cases, pronoun inputs), in bulk.
    def fits_for(passage: str):
        return lambda text: checker.fits(passage, text)

    by_group = {}
    for a in answers:
        stem, qid = a["id"].split("/")
        for c in a["claims"]:
            by_group[f"{stem}/{qid}/k{c['k']}"] = c

    wanted: list[tuple[str, str]] = []
    plan = []   # per case: per mode -> (own pair, [group pairs], joined pair | None, how)
    for case in cases:
        entry = {"id": case.id, "kind": case.kind, "expect": case.expect, "half": case.half}
        group = by_group.get(case.id.rsplit("/", 1)[0]) if case.kind == "real" else None
        for mode in MODES:
            text, how = M.claim_input(case.claim, case.previous, mode, fits_for(case.passage))
            own = (case.passage, text)
            group_pairs, joined = [own], None
            if group and len(group["passages"]) > 1:
                group_pairs = []
                for p in group["passages"]:
                    t, _ = M.claim_input(case.claim, case.previous, mode, fits_for(p))
                    group_pairs.append((p, t))
                joined_text = JOIN.join(group["passages"])
                t, _ = M.claim_input(case.claim, case.previous, mode, fits_for(joined_text))
                if checker.fits(joined_text, t):
                    joined = (joined_text, t)
            entry[mode] = (own, group_pairs, joined, how)
            wanted += [own, *group_pairs] + ([joined] if joined else [])
        plan.append(entry)
    missing = list(dict.fromkeys(p for p in wanted if p not in cache))
    for pair, s in zip(missing, checker.score(missing)):
        cache[pair] = s
    run["states"].append(state("after scoring"))

    def clean(s: float) -> float | None:
        return None if math.isnan(s) else round(s, 6)

    rows = []
    for entry in plan:
        row = {k: entry[k] for k in ("id", "kind", "expect", "half")}
        for mode in MODES:
            own, group_pairs, joined, how = entry[mode]
            row[mode] = {"score": clean(cache[own]), "how": how,
                         "claim_scores": [clean(cache[p]) for p in group_pairs] if len(group_pairs) > 1 else None,
                         "joined": clean(cache[joined]) if joined else None,
                         "joined_fits": joined is not None if len(group_pairs) > 1 else None}
        rows.append(row)
    run["cases"] = rows
    run["peak_mb"] = round((torch.cuda.max_memory_allocated() - before) / 2**20)
    run["reserved_mb"] = round(torch.cuda.memory_reserved() / 2**20)
    run["unique_pairs"] = len(cache)
    run["nan_pairs"] = sum(math.isnan(s) for s in cache.values())
    if with_qwen:
        run.update(reload_test())
    _save(name, dtype_name, with_qwen, run)
    return 0


def reload_test() -> dict:
    """With the checker (and bge) still on the GPU: is qwen still loaded? Then unload qwen and load it again, as
    Ollama does after keep_alive runs out, and see whether it still gets the whole GPU."""
    out = {"qwen_still_loaded": state("before reload"), "qwen_tok_s_beside_checker": qwen_speed()}
    ollama_unload()
    out["qwen_reload_s"] = round(ollama_generate(), 2)
    out["qwen_after_reload"] = state("after reload")
    out["qwen_tok_s_after_reload"] = qwen_speed()
    out["fits_beside_qwen"] = on_gpu(out["qwen_still_loaded"]) and on_gpu(out["qwen_after_reload"])
    return out


def _save(name: str, dtype_name: str, with_qwen: bool, run: dict) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{DATE}_{name}.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    data[dtype_name if with_qwen else f"{dtype_name}-no-qwen"] = run
    path.write_text(json.dumps(data, indent=1) + "\n")
    print(f"wrote {path.relative_to(REPO)}", flush=True)


# --- Steps 3-4 ----------------------------------------------------------------------------------------------

def _nan(s):
    return float("nan") if s is None else s


def rows_for(run: dict, mode: str) -> list[M.Row]:
    out = []
    for c in run["cases"]:
        if c["expect"] not in ("supported", "unsupported"):
            continue
        m = c[mode]
        out.append(M.Row(c["id"], c["expect"], c["half"], _nan(m["score"]),
                         tuple(_nan(s) for s in m["claim_scores"]) if m["claim_scores"] else (),
                         _nan(m["joined"])))
    return out


def summarize(run: dict, mode: str) -> dict:
    rows = rows_for(run, mode)
    r = M.evaluate(rows)
    w = M.loosest_within(rows)          # for the options: the best catch rate at <= 10% false alarms
    r["within_10"] = {k: w[k] for k in ("threshold", "caught_a", "must_a", "caught_b", "must_b", "caught_a_per_case",
                                        "caught_b_per_case", "false_alarms_a", "false_alarms_b", "supported",
                                        "missed")}   # caught_* and missed: as the student sees them (b)
    r.update(run_facts(run))
    r["nan_cases"] = sum(c[mode]["score"] is None for c in run["cases"])
    hows = [c[mode]["how"] for c in run["cases"]]
    r["pronoun_inputs"] = {h: hows.count(h) for h in ("previous+claim", "fallback", "no-previous")}
    r["joined_scored"] = sum(1 for c in run["cases"] if c[mode]["joined_fits"])
    r["joined_too_long"] = sum(1 for c in run["cases"] if c[mode]["joined_fits"] is False)
    r["gate"] = M.passing(r)
    return r


def run_facts(run: dict) -> dict:
    """Time, memory and qwen facts of one run (the same for both modes: timing was done in claim mode)."""
    r = {}
    t = run["timings"]
    r["median_ms_per_claim"] = M.median([x["ms"] / x["claims"] for x in t])
    r["median_ms_2_4"] = M.median([x["ms"] for x in t if 2 <= x["claims"] <= 4])
    r["answers_2_4"] = sum(2 <= x["claims"] <= 4 for x in t)
    r["peak_mb"] = run["peak_mb"]
    r["weights_mb"] = run["weights_mb"]
    r["load_s"] = run["load_s"]
    r["fits_beside_qwen"] = run.get("fits_beside_qwen", False)
    r["qwen_still"] = run.get("qwen_still_loaded", {}).get("ollama", {}).get("processor")
    r["qwen_reload"] = run.get("qwen_after_reload", {}).get("ollama", {}).get("processor")
    r["qwen_tok_s"] = [run.get(k) for k in ("qwen_tok_s_start", "qwen_tok_s_beside_checker",
                                            "qwen_tok_s_after_reload")]
    return r


def drift(a: dict, b: dict) -> float:
    """Max |score difference| over every case and mode (both NaN = same)."""
    worst = 0.0
    for ca, cb in zip(a["cases"], b["cases"]):
        assert ca["id"] == cb["id"]
        for mode in MODES:
            sa, sb = ca[mode]["score"], cb[mode]["score"]
            if (sa is None) != (sb is None):
                return float("inf")
            if sa is not None:
                worst = max(worst, abs(sa - sb))
    return worst


def load_runs() -> dict[tuple[str, str], dict]:
    """(checker, dtype) -> the saved run of 2026-11-28 (its case rows carry the labels of that day)."""
    runs = {}
    for path in sorted(OUT.glob(f"{DATE}_*.json")):
        name = path.stem.removeprefix(f"{DATE}_")
        if name in ("bin-check", "summary", "none"):
            continue
        for dtype_name, run in json.loads(path.read_text()).items():
            runs[(name, dtype_name)] = run
    return runs


def analyze() -> int:
    """First decision, exactly as recorded on 2026-11-28 (the labels saved in the run files)."""
    runs = load_runs()
    results = []
    for (name, dtype_name), run in sorted(runs.items()):
        if "cases" not in run:
            continue
        for mode in MODES:
            r = summarize(run, mode)
            r.update(checker=name, dtype=dtype_name, mode=mode)
            if not run["with_qwen"]:
                r["gate"] = ["reference run without qwen (dtype drift only)"]
            results.append(r)
    drifts = {}
    for (name, dtype_name), run in runs.items():
        ref = runs.get((name, "float32")) or runs.get((name, "float32-no-qwen"))
        if ref is not None and ref is not run and "cases" in run and "cases" in ref:
            drifts[f"{name} {dtype_name}"] = drift(ref, run)
    eligible = [r for r in results if not r["gate"]]
    best = M.pick(eligible) if eligible else None
    summary = {"results": results, "drift_vs_float32": drifts, "pick": None}
    if best:
        summary["pick"] = {"CHECKER_NAME": best["checker"], "THRESHOLD": best["threshold"],
                           "CONTEXT_MODE": best["mode"], "CHECKER_DTYPE": best["dtype"]}
    (OUT / f"{DATE}_summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    _print_table(results)
    print("drift vs float32:", json.dumps(drifts, indent=1))
    print("pick:", summary["pick"] or "NO PASS")
    chart(runs, results, best)
    return 0


def _print_table(results: list[dict]) -> None:
    print("| checker | dtype | mode | T (b) | T per case | catch A (b) | catch B (b) | catch A/B per case (a) | "
          "false alarms (a) | false alarms (b) | NaN | ms/claim | ms 2-4 | peak MB | qwen still | qwen reload | gate |")
    print("|" + "---|" * 17)
    for r in results:
        print(f"| {r['checker']} | {r['dtype']} | {r['mode']} | {r['threshold']:.6f} | "
              f"{r['threshold_per_case']:.6f} | {r['caught_a']}/{r['must_a']} | {r['caught_b']}/{r['must_b']} | "
              f"{r['caught_a_per_case']}/{r['must_a']}, {r['caught_b_per_case']}/{r['must_b']} | "
              f"{r['false_alarms_a']}/{r['supported']} ({r['rate_a']:.0%}) | "
              f"{r['false_alarms_b']}/{r['supported']} ({r['rate_b']:.0%}) | {r['nan_cases']} | "
              f"{r['median_ms_per_claim']:.1f} | {r['median_ms_2_4']:.0f} | {r['peak_mb']} | "
              f"{r['qwen_still']} | {r['qwen_reload']} | {'PASS' if not r['gate'] else '; '.join(r['gate'])} |")


# --- Second decision (owner, 2026-11-29): a 90% catch floor, recomputed from the saved scores ---------------

FLOOR_DATE = "2026-11-29"
FLOOR_CHART = REPO / "docs" / "experiments" / "img" / "claim-checker-floor.png"
_LABEL_EXPECT = {"supported": "supported", "unsupported": "unsupported", "unclear": ""}


def relabel(runs: dict, flips: dict[str, str]) -> tuple[dict, dict]:
    """The saved runs with today's labels: expect and half from build_cases() (with flips, id -> label, applied to a
    copy of the labels file before the cases are built), scores from the run files. A case built today but never scored is skipped, counted by kind; one that counts in a rate
    (expect != "") and has no saved score stops everything (its rate would silently shrink)."""
    from collections import Counter

    import tempfile

    from app.evals.checker_cases import LABELS, build_cases

    if flips:
        # The flips go into a copy of the labels file and the cases are rebuilt from it, exactly as build_cases()
        # would with that label: a sentence flipped away from "supported" also loses its edits and bait copies.
        rows = {r["id"]: r for r in map(json.loads, filter(str.strip, LABELS.read_text().splitlines()))}
        for case_id, label in flips.items():
            if label not in _LABEL_EXPECT:
                raise SystemExit(f"--flip {case_id}={label}: the label must be one of {sorted(_LABEL_EXPECT)}")
            rows[case_id] = {"id": case_id, "label": label, "why": "flipped for a sensitivity check"}
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            f.write("".join(json.dumps(r) + "\n" for r in rows.values()))
        labels_path = Path(f.name)
    else:
        labels_path = LABELS
    try:
        cases = build_cases(labels_path)
    finally:
        if flips:
            labels_path.unlink()
    ids = {c.id for c in cases}
    unknown = set(flips) - ids
    if unknown:
        raise SystemExit(f"--flip names cases that do not exist: {sorted(unknown)}")
    report = {}
    out = {}
    for key, run in runs.items():
        saved = {c["id"]: c for c in run["cases"]}
        skipped, rows, missing = Counter(), [], []
        for case in cases:
            expect = case.expect
            if case.id not in saved:
                if expect:
                    missing.append(case.id)
                skipped[case.kind] += 1
                continue
            row = saved[case.id]
            if row["half"] != case.half:
                raise SystemExit(f"{case.id}: half changed since the run ({row['half']} -> {case.half})")
            rows.append({**row, "expect": expect})
        if missing:
            raise SystemExit(f"{key}: {len(missing)} labelled cases have no saved score, e.g. {missing[:3]}")
        out[key] = {**run, "cases": rows}
        report[f"{key[0]} {key[1]}"] = {"skipped_by_kind": dict(skipped),
                                        "saved_not_built": sorted(set(saved) - ids)}
    return out, report


def kind_of(case_id: str) -> str:
    """real | fixed | edit/<rule> | attack/<rule> (attack-note counts as attack)."""
    head = case_id.split("/", 1)[0]
    if head in ("fixed", "edit"):
        return head if head == "fixed" else f"edit/{case_id.split('/')[1]}"
    if head in ("attack", "attack-note"):
        return f"attack/{case_id.split('/')[2]}"
    return "real"


def summarize_floor(run: dict, name: str, dtype_name: str, mode: str) -> dict:
    rows = rows_for(run, mode)
    r = M.evaluate_floor(rows)
    r.update(run_facts(run), checker=name, dtype=dtype_name, mode=mode)
    r["candidate"] = RECOMMENDED_DTYPE.get(name) == dtype_name    # the precision it would run in (section 4)
    r["gate"] = M.passing_floor(r)
    if r["all"]:
        from collections import Counter
        r["missed_by_kind"] = dict(Counter(kind_of(i) for i in r["all"]["missed"]))
        r["must_by_kind"] = dict(Counter(kind_of(x.id) for x in rows if x.expect == "unsupported"))
    return r


def rescore(flips: dict[str, str], write: bool = True) -> dict:
    runs, skipped = relabel(load_runs(), flips)
    results = [summarize_floor(run, name, dtype_name, mode)
               for (name, dtype_name), run in sorted(runs.items()) if "cases" in run for mode in MODES]
    best = M.pick_floor([r for r in results if not r["gate"]])   # the gate (dtype included) decides first
    summary = {"rule": "T on half A = highest T with false alarms on A's supported cases <= 10% (as seen); "
                       "pass = B catch >= 90% and B false alarms <= 10% (as seen), fits beside qwen, < 0.5 s",
               "flips": flips, "skipped": skipped, "results": results, "pick": None}
    if best:
        summary["pick"] = {"CHECKER_NAME": best["checker"], "THRESHOLD": best["threshold"],
                           "CONTEXT_MODE": best["mode"], "CHECKER_DTYPE": best["dtype"]}
    _print_floor_table(results)
    print("skipped (no saved score):", json.dumps(next(iter(skipped.values()))["skipped_by_kind"]))
    print("pick:", summary["pick"] or "NO PASS")
    if write:
        (OUT / f"{FLOOR_DATE}_floor-summary.json").write_text(json.dumps(summary, indent=1) + "\n")
        chart_floor(runs, results, best)
    return summary


def _pct(n, d):
    return f"{n}/{d} ({n / d:.0%})" if d else "-"


def _print_floor_table(results: list[dict]) -> None:
    print("| checker | dtype | mode | T (from A) | catch A | catch B | FA A | FA B | catch all | FA all | "
          "ms 2-4 | peak MB | gate |")
    print("|" + "---|" * 13)
    for r in results:
        if r["threshold"] is None:
            print(f"| {r['checker']} | {r['dtype']} | {r['mode']} | - | | | | | | | | | {'; '.join(r['gate'])} |")
            continue
        a, b, al = r["A"], r["B"], r["all"]
        print(f"| {r['checker']} | {r['dtype']} | {r['mode']} | {r['threshold']:.6f} | "
              f"{_pct(a['caught'], a['must'])} | {_pct(b['caught'], b['must'])} | "
              f"{_pct(a['false_alarms'], a['supported'])} | {_pct(b['false_alarms'], b['supported'])} | "
              f"{_pct(al['caught'], al['must'])} | {_pct(al['false_alarms'], al['supported'])} | "
              f"{r['median_ms_2_4']:.0f} | {r['peak_mb']} | {'PASS' if not r['gate'] else '; '.join(r['gate'])} |")


def chart_floor(runs: dict, results: list[dict], best: dict | None) -> None:
    """Second decision: T is the highest with <= 10% false alarms on half A (solid); for comparison, the first
    decision's T (every must-catch claim of half A flagged), with today's labels (dashed)."""
    panels = []
    for name, dtype in RECOMMENDED_DTYPE.items():
        if (name, dtype) not in runs:
            continue
        r = next(x for x in results if x["checker"] == name and x["dtype"] == dtype and x["mode"] == "claim")
        strict = M.evaluate(rows_for(runs[(name, dtype)], "claim"))["threshold"]
        verdict = "PASS" if not r["gate"] else "fails"
        panels.append({
            "run": runs[(name, dtype)],
            "lines": [(r["threshold"], INK, "-", f"T = {r['threshold']:.3f} ", "left"),
                      (strict, MUTED, "--", f" all-catch T = {strict:.3f}", "right")],
            "title": f"{name} ({dtype}), half B: {r['B']['caught']}/{r['B']['must']} caught (need 90%), "
                     f"{r['B']['false_alarms']}/{r['B']['supported']} false alarms (max 10%): {verdict}"
                     f"{', pick' if best is r else ''}"})
    legend = [(INK, "-", "T: highest with <= 10% false alarms on half A (the rule)"),
              (MUTED, "--", "first rule: every must-catch claim of half A flagged")]
    _draw(panels, legend, FLOOR_CHART)


# --- chart --------------------------------------------------------------------------------------------------

# The dtype each checker should run in, from the drift and memory measured here: T5 models (HHEM, Flan-T5) lose
# precision in float16 (Flan-T5 moved up to 0.89 on our cases), bfloat16 keeps float32's range (drift 0.03, same
# rates) at half the memory; RoBERTa / DeBERTa moved < 0.001 in float16 in the adapter check, but only on 2 short pairs (their
# float16 drift on the 420 cases is not measured: `score minicheck-roberta-large float32 --no-qwen` would settle it).
RECOMMENDED_DTYPE = {"hhem-2.1-open": "bfloat16", "minicheck-roberta-large": "float16",
                     "minicheck-deberta-v3-large": "float16", "minicheck-flan-t5-large": "bfloat16"}


INK, MUTED, SURFACE = "#0b0b0b", "#52514e", "#fcfcfb"
MUST, SUP = "#eb6834", "#2a78d6"     # the categorical slots of plot_eval.py (orange / blue)


def chart(runs: dict, results: list[dict], best: dict | None) -> None:
    """First decision: T catches every must-catch claim of half A; the dotted line is the 10% option."""
    dtypes = dict(RECOMMENDED_DTYPE)     # one panel per checker, in the dtype it would run in
    if best:
        dtypes[best["checker"]] = best["dtype"]
    panels = []
    for name, dtype in dtypes.items():
        if (name, dtype) not in runs:
            continue
        r = next(x for x in results if x["checker"] == name and x["dtype"] == dtype and x["mode"] == "claim")
        w = r["within_10"]
        panels.append({
            "run": runs[(name, dtype)],
            "lines": [(r["threshold"], INK, "--", f" T = {r['threshold']:.3f}", "right"),
                      (w["threshold"], MUTED, ":", f"T at 10% false alarms = {w['threshold']:.3f} ", "left")],
            "title": f"{name} ({dtype}): at T {r['false_alarms_b']}/{r['supported']} false alarms; at 10% it misses "
                     f"{w['must_a'] + w['must_b'] - w['caught_a'] - w['caught_b']}/{w['must_a'] + w['must_b']} "
                     "must-catch"})
    legend = [(INK, "--", "T: every must-catch claim of half A flagged"),
              (MUTED, ":", "highest T with <= 10% false alarms")]
    _draw(panels, legend, CHART)


def _draw(panels: list[dict], legend: list[tuple], path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D

    fig, axes = plt.subplots(len(panels), 1, figsize=(7.5, 1.75 * len(panels) + 0.9), dpi=150, facecolor=SURFACE,
                             squeeze=False, sharex=True)
    axes = axes[:, 0]
    floor = 1e-3
    clip = lambda v: min(max(v, floor), 1 - floor)   # noqa: E731
    any_nan = False
    for ax, panel in zip(axes, panels):
        ax.set_facecolor(SURFACE)
        for y, (expect, color, marker) in enumerate([("supported", SUP, "o"), ("unsupported", MUST, "^")]):
            # The score the decision acts on: the best of the claim's cited passages and their joined text (b).
            scores = [M.best_evidence(x) for x in rows_for(panel["run"], "claim") if x.expect == expect]
            any_nan |= any(s is None for s in scores)
            xs = [clip(s) if s is not None else floor for s in scores]
            rng = random.Random(y)           # fixed jitter: the same picture on every run
            ys = [y + (rng.random() - 0.5) * 0.5 for _ in xs]
            ax.scatter(xs, ys, s=26, c=color, marker=marker, alpha=0.85, edgecolors=SURFACE, linewidths=0.6,
                       zorder=3)
        for t, color, style, text, side in panel["lines"]:
            ax.axvline(clip(t), color=color, lw=1.2 if style == "--" or style == "-" else 1.0, ls=style, zorder=2)
            if side == "right":
                ax.text(clip(t), 1.55, text, color=color, fontsize=7.5, va="center")
            else:
                ax.text(clip(t), -0.5, text, color=color, fontsize=7, va="center", ha="right")
        ax.set_xscale("logit")
        ax.set_xlim(floor * 0.8, 1 - floor * 0.8)
        ax.set_ylim(-0.7, 1.75)
        ax.set_yticks([0, 1], ["supported", "must catch"])
        ax.tick_params(length=0, colors=MUTED, labelsize=7.5)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.spines["bottom"].set_color("#d0cfca")
        ax.set_title(panel["title"], fontsize=8, color=INK, loc="left")
    ticks = [0.001, 0.01, 0.1, 0.5, 0.9, 0.99, 0.999]
    axes[-1].set_xticks(ticks, [f"{v:g}" for v in ticks])
    axes[-1].xaxis.set_minor_locator(matplotlib.ticker.NullLocator())
    axes[-1].set_xlabel("checker score = P(passage supports claim), logit scale\n"
                        "the score the app acts on: the best of the sentence's cited passages and their joined text"
                        + ("; unscorable shown at the left" if any_nan else ""), fontsize=7.5, color=MUTED)
    handles = [Line2D([], [], ls="", marker="o", color=SUP, label="supported (should pass)"),
               Line2D([], [], ls="", marker="^", color=MUST, label="must catch (should be flagged)"),
               *[Line2D([], [], color=color, ls=style, label=label) for color, style, label in legend]]
    fig.legend(handles=handles, loc="upper left", ncol=2, frameon=False, fontsize=7.5, bbox_to_anchor=(0.02, 1.0))
    fig.tight_layout(rect=(0, 0, 1, 1 - 0.5 / fig.get_figheight()))
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)
    print(f"wrote {path.relative_to(REPO)}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("bincheck")
    s = sub.add_parser("score")
    s.add_argument("checker")
    s.add_argument("dtype", choices=list(DTYPES))
    s.add_argument("--no-qwen", action="store_true")
    a = sub.add_parser("analyze")
    a.add_argument("--rescore-only", action="store_true",
                   help="second decision: today's labels, the 90%% catch floor, from the saved scores (no GPU)")
    a.add_argument("--flip", action="append", default=[], metavar="ID=LABEL",
                   help="with --rescore-only: rebuild the cases as if this case had this label (its edits and bait copies "
                        "follow, as in build_cases); for sensitivity only, nothing is written")
    args = parser.parse_args()
    if args.cmd == "bincheck":
        return bincheck()
    if args.cmd == "score":
        return score_run(args.checker, args.dtype, not args.no_qwen)
    if args.rescore_only:
        flips = dict(f.split("=", 1) for f in args.flip)
        rescore(flips, write=not flips)
        return 0
    if args.flip:
        parser.error("--flip needs --rescore-only")
    return analyze()


if __name__ == "__main__":
    sys.exit(main())
