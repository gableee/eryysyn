# Phase 5: LangChain RAG comparison

## Goal

Measure whether LangChain improves Eryysyn's existing RAG workflow enough to justify its added dependency and abstraction. This is a comparison, not a replacement decision.

## Guardrails

- Keep the current native pipeline as the control and production path.
- Use the same frozen golden sets, model, embeddings, passages, citations, and refusal rules wherever possible.
- Do not send real student documents or secrets to a hosted service.
- Do not change the default application flags during the comparison.
- Record latency, retrieval quality, answer quality, citation validity, refusal safety, and dependency/runtime cost.

## Comparison criteria (draft; revisit before implementation)

An equivalent LangChain wrapper around the same retriever is expected to return the same passages; it should be compared for behavior, safety, maintainability and overhead, not expected to improve retrieval. A different retrieval strategy is a separate experiment: specify the change, a numerical improvement target, latency and safety limits, and a new held-out set before measuring it. See the [retrieval baseline ledger](../../experiments/2026-12-11-retrieval-baselines.md). These criteria are a draft for discussion, not an agreed adoption decision.

## Comparison shape

1. Build a small adapter around the existing database retriever and Ollama client.
2. Implement the same prompt and citation contract through LangChain.
3. Run unit and contract tests before model evaluations.
4. Run the frozen control and LangChain variants on the same machine and model.
5. Review every disagreement against the source page before deciding.

## Decision

Adopt only if the measured benefit clears the pass lines and the operational cost is acceptable. Otherwise record the result and leave the native RAG path unchanged.
