# Design: answer the supported half of a question and disclose the missing half

Date: 2026-12-10 · Branch: `feat/split-retest` · Status: design for measurement

## Problem

Some student questions contain two requests, but the files answer only one. The current rule 2 encourages a model to
refuse the whole question or answer the supported half without saying that the other half was not found. The known
example is a question asking for cardiac output and a normal breathing rate: the model answered the first and supplied
the resting heart rate for the second.

## Chosen approach

Change the answer prompt only. Tell the model to answer each part separately: use the passages for any part they
answer, and explicitly say when a part is not in the passages. Do not add a model call, retrieval change, or outside
knowledge. The existing exact refusal remains for a question whose parts are all unsupported.

## Frozen evaluation

Create 12 fresh two-part questions from slides not used by the earlier question sets: six digestive slides and six
cardiovascular slides. Each has exactly one supported
part and one unsupported part. The expected answer requires a supported keyword and a disclosure keyword such as
`not in the provided passages`, `not mentioned`, or `not found in the documents`; the exact wording is left to the
model. Freeze `evals/golden_half_answered.jsonl` and record its SHA-256 before either run.
The frozen file has 6 digestive and 6 cardiovascular questions and SHA-256
`85b0e5ad9e361e18488a79632ea4f836d06520aef6fc032149873bcbcc3a9ef3`.

Control: today's prompt, qwen3.5:9b, six passages, judge and splitter/expansion off.

Pass lines, fixed before implementation:

| Measure | To pass |
|---|---|
| Half-answered questions fully handled (supported answer + missing-part disclosure) | rule at least 3 more than control out of 12 |
| Supported page found | rule not lower than control |
| Existing direct questions correct | rule not lower than control |
| Existing “not in the files” refusals | 6 of 6 |
| Median added time | under 0.1 s |

All lines must pass. If any line fails, keep the prompt change off and record the result without tuning on the frozen
questions.

## Result (2026-12-10, qwen3.5:9b, judge off)

The prompt rule was tested behind `HALF_ANSWER_RULE`; the control used the same six passages and all other settings.

| Measure | Control | Rule | To pass | Verdict |
|---|---:|---:|---|---|
| Half-answered questions fully handled (12) | 5 | 6 | rule at least 3 more | **FAIL, +1** |
| Supported page found (12) | 10 | 10 | not lower | pass |
| Median answer time | 2.0 s | 1.8 s | added under 0.1 s | pass |

**Verdict: NO PASS; `HALF_ANSWER_RULE=false`.** The rule caused some answers to disclose the missing part, but only
one additional question met the strict supported-answer-plus-disclosure scorer. No tuning was done after seeing the
frozen results.

## Non-goals

- Guessing what the student meant or correcting a false premise.
- Answering from general knowledge.
- Changing retrieval, query splitting, query expansion, or refusal parsing.
