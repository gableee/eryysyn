# Design: split a two-topic question into one search per topic

Date: 2026-12-10 · Branch: `feat/query-split` · Status: built, measured, FAILED two pass lines, off by default

## Why

On my lecture slides both models answered correctly whenever the right page reached them. The failures were search:
a question about two topics becomes one embedding, a blend that lands near neither (vague "overview" slides win).
Today search finds both sides for 4 of 11 two-document questions.

## How

1. One small model call turns the question into 1 to 3 search queries (one per line). A simple question
   stays one query. The splitter sees only the question, never document text.
2. Search once per query, plus once with the original question (`search_for_answer`, unchanged).
3. Merge by taking turns (best of each list, then second best, ...), drop repeated chunks, keep 6.
4. The model answers the ORIGINAL question with those passages. Prompt, embedding model and chunking unchanged.

If the split call fails or returns nonsense: search as today. Left-out notes (flagged passages) are merged the same
way, so a flagged page is still named.

## Approaches considered

- **Split with a model call (chosen):** handles any wording; costs one extra call.
- Split with rules ("and", "compare"): free, but "signs and symptoms" is one topic.
- Best passages from each file: measured offline, no better than fetching one more chunk. Rejected.
- Bigger k: top 10 finds one more question, not the ones that matter. Rejected.

## Pass lines (fixed before building)

Baseline = today's app, same 38 questions (`golden_study.jsonl`, `golden_study_probe.jsonl`, `study` set).

| Measure | Today | To pass |
|---|---|---|
| Two-document questions with both pages found | 4 of 11 | at least 7 of 11 |
| Same, against the control "today's search with 6 passages" | to be measured | at least 2 more than the control |
| Single-file questions with the page found | 19 of 21 | at least 19 |
| "Not in the files" questions refused (qwen) | 6 of 6 | 6 of 6 |
| Extra time per answer, median (qwen) | 0 s | under 2 s |
| Fresh two-document questions (8, written and frozen before building) | to be measured | more found than today |

Also reported, not a pass line: document recall (share of needed files whose page came back; today 0.55 on the
two-document questions), answers correct, and bonsai.

The control matters: the split sends 6 passages instead of 5, and one extra passage alone helps a little. The split
must beat that, or it is not the split doing the work.

If a line fails: report it, keep the setting off, do not tune on the fresh questions.

## Limits, known in advance

- The offline best case used splits written by hand; a real model will do worse.
- The vague "how do these two systems work together" questions stayed unfound with every method tried.
- The 38 baseline questions are seen; only the 8 fresh ones are an unseen test, and 8 is a small sample.

## Not in this change

Everyday wording to textbook terms (query expansion) and half-answered questions. One change at a time, so a result
has one cause.

## Result (2026-12-10, qwen3.5:9b, judge off)

The 8 fresh questions were written and frozen before the splitter existed (`golden_split_fresh.jsonl`, sha256
`4ad03a14...0818ca`).

| Measure | Today | Control (6 passages) | Split | To pass | Verdict |
|---|---|---|---|---|---|
| Two-document, both pages found (11) | 4 | 6 | 6 | at least 7 | **FAIL** |
| Same, more than the control | | | +0 | at least +2 | **FAIL** |
| Single-file, page found (21) | 19 | 20 | 21 | at least 19 | pass |
| "Not in the files" refused (6) | 6 | 6 | 6 | 6 | pass |
| Extra time per answer, median | | | +1.4 s | under 2 s | pass |
| Fresh two-document, both pages found (8) | 2 | 3 | 6 | more than today | pass |

Reported, not lines: document recall on the 11: 0.55 / 0.64 / 0.77. Answers correct on the 11: 3 / 4 / 6; on the
fresh 8: 2 / 3 / 6.

**Verdict: not passed, `QUERY_SPLIT` stays off.** On the questions I had already studied, the split finds no more
than one extra passage does. On the fresh ones it does clearly better (6 against 3 for the control), but 8 questions
is a small sample, and I will not pick the numbers I like after seeing them. Nothing was tuned after the run.
Times were measured on a busy laptop on different runs, so read the +1.4 s as rough.

## Retest (2026-12-10, written before any retest run)

Why: the first test disagreed with itself (no better than the control on seen questions, clearly better on 8 fresh
ones). This is the fair second test I decided on, against the new app, which now sends 6 passages.

- 20 fresh two-document questions, written from slides no earlier question used, frozen before running:
  `evals/golden_split_retest.jsonl`, sha256 `76664652dfc60c968c708cf3524191a58504b14b337d7598341ca42bafb1150f`. Mix: 8 joined with "and", 4 compare, 4 two
  sentences, 3 typed like a student, 2 that share a word. Strict scoring: only the one expected page per file counts.
- The split sends 7 passages (6 + 1), so the control is the app WITHOUT the split at 7 passages.

| Measure | To pass |
|---|---|
| Fresh 20: both pages found | split at least 3 more than the control (k=7) |
| Fresh 20: answers correct | split not lower than the control |
| Old single-file questions (21): page found | split not lower than today's app (k=6) |
| Old "not in the files" questions (6): refused | 6 of 6 |
| Median extra time against the control | under 2 s |

All must pass to switch it on. Same model (qwen3.5:9b), judge off, same day. Nothing is tuned after the first run.

## Retest result (2026-12-10)

The frozen retest completed before the Claude session was interrupted. The control used k=7; the splitter used k=6
and its extra merged seat, so both gave the answer model the same effective seven-passages budget.

| Measure | Control | Split | To pass | Verdict |
|---|---:|---:|---|---|
| Fresh two-document questions with both pages found (20) | 10 | 20 | split at least 3 more | pass |
| Fresh answers correct (20) | 7 | 17 | split not lower | pass |
| Old single-file questions (21): page found | 19 today | 20 | not lower than today | pass |
| Old "not in the files" questions (6): refused | — | 6 | 6 | pass |
| Median answer time | 2.445 s | 4.665 s | extra under 2 s | **FAIL, +2.22 s** |

**Verdict: NO PASS; `QUERY_SPLIT` stays off.** The splitter finds substantially more fresh pages and preserves the
safety checks, but its extra model call is over the fixed latency line on this machine. The fresh run also had a 330 s
single-answer outlier while the machine was under memory pressure. No tuning was done after seeing these results.
