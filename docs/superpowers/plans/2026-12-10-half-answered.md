# Half-Answered Questions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Make the answer prompt handle a partially answerable question by answering the supported part and disclosing the unsupported part, then measure the change on a frozen held-out set.

**Architecture:** Add one rule to the existing answer prompt and extend golden scoring only for the new half-answered cases. No new model call or retrieval path is introduced; the feature remains off unless the frozen pass lines pass.

**Tech Stack:** Python, pytest, Ollama/qwen3.5:9b, existing JSONL golden evaluator.

**Spec:** `docs/superpowers/specs/2026-12-10-half-answered-design.md`

## Global Constraints

- The answer uses only passages in `<passages>`.
- Every factual sentence must cite its passage.
- The existing exact refusal remains when no part is answerable.
- The frozen set is written and checksummed before either measured run.
- No tuning after seeing frozen results.

## Review Focus

- One supported and one unsupported clause: answer the supported clause and disclose the missing clause.
- Both clauses unsupported: preserve the exact refusal.
- A supported answer must not satisfy the disclosure requirement merely by mentioning the phrase in an unrelated context.
- Citations for the supported clause must remain valid after the prompt change.
- The new rule must not add a model call or retrieval latency.

### Task 1: Freeze the evaluation contract

**Files:**
- Create: `backend/evals/golden_half_answered.jsonl`
- Modify: `docs/superpowers/specs/2026-12-10-half-answered-design.md`

- [ ] Write 12 fresh half-answered questions from unused slide pages and verify every expected page/keyword manually.
- [ ] Add the SHA-256 and exact question mix to the design doc before running models.
- [ ] Validate the golden file with the existing loader.

### Task 2: Add the prompt rule test-first

**Files:**
- Modify: `backend/app/rag/prompt.py`
- Test: `backend/tests/test_prompt.py`

- [ ] Add a failing assertion that the rules distinguish “one part is missing” from “the whole question is missing”.
- [ ] Run the focused prompt tests and observe the expected failure.
- [ ] Add the minimal rule text.
- [ ] Run prompt and chat tests.

### Task 3: Extend scoring for half-answered cases

**Files:**
- Modify: `backend/app/evals/golden.py`, `backend/app/evals/scoring.py`
- Test: `backend/tests/test_eval_golden.py`, `backend/tests/test_eval_scoring.py`

- [ ] Add a field requiring a missing-part disclosure and test its validation/scoring.
- [ ] Run focused tests RED, implement the smallest scorer change, then run them GREEN.

### Task 4: Measure and record

**Files:**
- Modify: `docs/superpowers/specs/2026-12-10-half-answered-design.md`, `docs/CONTEXT.md`
- Create: `backend/evals/results/<run files>`

- [ ] Run control and rule variants with the same model and six passages.
- [ ] Compare every pass line before deciding whether the rule remains off or is enabled.
- [ ] Run the relevant backend test suite and record the verdict without committing automatically.
