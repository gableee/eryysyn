# Retrieval baseline ledger

Recorded 2026-12-11 from existing saved runs, not a new evaluation. These are measurements on small, specific question sets, not overall retrieval accuracy. Preserve each golden file and its scoring rules when comparing a later run. The result JSONs record `80dd449+dirty`: the exact uncommitted source state at the time is not independently pinned, so repeat the baseline on a clean commit for a stronger future comparison.

## Student-worded questions: 6 passages

Sixteen questions in `backend/evals/golden_expand_fresh.jsonl` (SHA-256 `fdada60cb13a45c905e37b9497e25df95e85f23149ad9a9e9c8dee78cca113a7`), evaluated 2026-12-10 on the study slides, local qwen3.5:9b, BAAI/bge-small-en-v1.5, k=6, judge off. Control has split and expansion off. Saved [control](../../backend/evals/results/2026-12-10_150231_qwen3.5-9b.json) and [expansion](../../backend/evals/results/2026-12-10_152159_qwen3.5-9b.json).

| Metric | Control | Expansion experiment |
| --- | ---: | ---: |
| Hit@6 | 12/16 (75%) | 16/16 (100%) |
| MRR | 0.5125 | 0.653125 |
| Expected-page recall@6 | 0.75 | 1.00 |
| Expected-page chunk precision@6 | 0.125 | 0.1667 |
| Answers correct | 7/16 (43.75%) | 9/16 (56.25%) |
| Median answer time | 4.125 s | 7.085 s |

Hit@6 improved by 25 percentage points on this set; this does not mean every future question will retrieve correctly. Expansion failed the pre-agreed under-2-second additional latency line and remains off. These questions were held out when first measured; now they have been inspected, they should be treated as a regression set, not as a fresh final test for future tuning. [Experiment record](../superpowers/specs/2026-12-10-query-expansion-design.md).

## Cross-document questions: 7-passage control

Twenty questions in `backend/evals/golden_split_retest.jsonl` (SHA-256 `76664652dfc60c968c708cf3524191a58504b14b337d7598341ca42bafb1150f`), same study slides, embedding model and local answer model. On 2026-12-10 the no-split k=7 control found at least one expected page for **each source** in 10/20 questions (50%); split with k=6 plus one merged seat found both in 20/20 (100%). Answers were 7/20 versus 17/20; median time was 2.445 versus 4.665 s. The split failed the pre-agreed under-2-second latency line and remains off. This k=7 control is not the ordinary k=6 app baseline. [Control](../../backend/evals/results/2026-12-10_135229_qwen3.5-9b.json), [split](../../backend/evals/results/2026-12-10_140122_qwen3.5-9b.json), [experiment record](../superpowers/specs/2026-12-10-query-split-design.md).

## How to compare a future change

- Run the current default and proposed change on the same frozen questions, source documents, k, scorer and environment; save both result files and record a clean commit, model versions and timing conditions.
- Report counts, percentages and absolute percentage-point differences, together with answer correctness, refusal/citation safety and latency. Report any changed k or other confounder.
- Expected-page recall measures pages listed in the answer key, not every relevant page that might exist. Precision counts chunks on listed expected pages; relevant unlisted pages may count against it. On cross-document questions, Hit requires a page for every required source and reciprocal rank uses the rank by which all sources appear.
- Use existing cases to develop and regression-test; freeze a separate new set before final evaluation, and describe its sample size and limits when making a portfolio or résumé claim.

Earlier golden ethics results at k=5 (Hit@5 100%, MRR 0.98, recall 0.98, precision 0.35) are in [CONTEXT](../CONTEXT.md); they are a different dataset and cannot be compared directly with the k=6 study set. Existing Matplotlib plots include [answer accuracy](img/d3-answers-correct.png), [held-out answers by kind](img/d3-holdout-by-kind.png), [follow-up modes](img/follow-up-modes.png), and [cloud versus local attack results](2026-12-09-cloud-vs-local.png). They do not chart this retrieval baseline. `backend/scripts/plot_eval.py` re-scores against the current golden file, so historical plots may change if that file or the scorer changes.

## Earlier precision and the change from five to six passages

The [dated retrieval history chart](img/retrieval-history-2026-12-11.png) visualizes these experiments; its panels use different question sets and must not be compared against each other. Recreate it from the repository root with `.venv/bin/python backend/scripts/plot_retrieval_history.py`.

**2026-12-10, k comparison:** On eight cross-document questions, the same-day no-split runs found all required sources in 2/8 at k=5 and 3/8 at k=6 ([k=5](../../backend/evals/results/2026-12-10_103249_qwen3.5-9b.json), [k=6](../../backend/evals/results/2026-12-10_103359_qwen3.5-9b.json)). Separately, 11 cross-document questions yielded 4/11 versus 6/11, as recorded in [CONTEXT](../CONTEXT.md). These are small samples and the sets overlap; do not add their counts together.

The ethics golden run's expected-page precision changed 0.352 → 0.313 at k=5 → 6; held-out precision changed 0.381 → 0.340. Hit stayed 25/25 and 21/21 respectively. Correct answers were 24/25 → 23/25 on golden and 17/21 → 18/21 on held-out; refusal scores stayed 6/6 and 5/6. The golden k=6 failure was manually checked: its additional citation was a relevant page absent from the answer key. The user accepted the documented pass-line override and switched the app to six passages. Saved results: [golden k=5](../../backend/evals/results/2026-12-10_111530_qwen3.5-9b.json), [golden k=6](../../backend/evals/results/2026-12-10_112326_qwen3.5-9b.json), [held-out k=5](../../backend/evals/results/2026-12-10_112455_qwen3.5-9b.json), [held-out k=6](../../backend/evals/results/2026-12-10_120413_qwen3.5-9b.json). The extra slot can bring more useful evidence while lowering precision because the fraction has a larger denominator; an unlisted relevant page can also be counted as noise.

**2026-11-21, tiny-chunk experiment:** Offline search on 32 answerable ethics questions gave precision@5 of 0.394 with all chunks versus 0.400 after dropping chunks under 50 tokens. Hit@5 remained 32/32 and MRR remained 0.959; tiny chunks appearing in the top five dropped from 9 to 0. The original values are rounded numbers recorded in CONTEXT, not a saved per-run JSON. The choice was to keep the existing chunks: the small precision gain did not justify dropping potentially useful text. Experiment code: `backend/scripts/chunk_experiment.py`.
