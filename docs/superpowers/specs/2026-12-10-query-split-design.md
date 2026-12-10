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
