# Design: search the textbook words too (query expansion)

Date: 2026-12-10 · Branch: `feat/split-retest` (steps 1 to 3 on one branch) · Status: pass lines fixed, nothing built

## Why

A student types "why cant my heart pump anything when it just shakes??"; the slide says "ventricular fibrillation ...
ventricles quiver". They share almost no words, so search misses the slide and the model says "not found" (probe f1).

## How

1. One small model call writes the question again in textbook terms ("ventricular fibrillation, the ventricles quiver
   and cannot pump blood"). It sees only the question, never document text.
2. Search twice: the question as typed AND the textbook version.
3. Merge by taking turns into the SAME number of passages as today (6), so any gain is the expansion, not an extra
   passage. The model answers the question as typed.

If the call fails or returns nonsense: search as today. Off by default until it passes.

Risk: the model can guess the wrong medical term and pull in a wrong slide. The search as typed always stays, which
limits the damage.

## Pass lines (fixed before building)

16 fresh questions typed the way a student would, one per slide, written from slides no earlier question used and
frozen before building: `evals/golden_expand_fresh.jsonl`, sha256 `fdada60cb13a45c905e37b9497e25df95e85f23149ad9a9e9c8dee78cca113a7`. Control: today's app (6 passages).

| Measure | To pass |
|---|---|
| Fresh 16: right page found | expansion at least 3 more than the control |
| Fresh 16: answers correct | expansion not lower than the control |
| Old single-file questions (21): page found | not lower than today's app |
| Old "not in the files" questions (6): refused | 6 of 6 |
| Median extra time against the control | under 2 s |

Same model (qwen3.5:9b), judge off. Nothing tuned after the first run.

## Result (2026-12-10, qwen3.5:9b, judge off)

The expansion was implemented behind `QUERY_EXPAND` (off by default) and evaluated on the frozen set. The control
searched the typed question with six passages; expansion searched the typed question and one textbook-word rewrite,
then merged the same six seats.

| Measure | Control | Expansion | To pass | Verdict |
|---|---:|---:|---|---|
| Fresh 16: right page found | 12 | 16 | expansion at least 3 more | pass |
| Fresh 16: answers correct | 7 | 9 | not lower | pass |
| Old single-file questions (21): page found | — | 21 | not lower than today | pass |
| Old "not in the files" questions (6): refused | — | 6 | 6 | pass |
| Median answer time | 4.1 s | 7.1 s | extra under 2 s | **FAIL, +3.0 s** |

**Verdict: NO PASS; `QUERY_EXPAND` stays off.** It fixed all four fresh retrieval misses, but the additional model call
missed the latency line by about one second. No tuning was done after seeing the held-out results.
