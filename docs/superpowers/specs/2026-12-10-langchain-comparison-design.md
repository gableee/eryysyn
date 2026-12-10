# Phase 5: LangChain RAG comparison

## Goal

Measure whether LangChain improves Eryysyn's existing RAG workflow enough to justify its added dependency and abstraction. This is a comparison, not a replacement decision.

## Guardrails

- Keep the current native pipeline as the control and production path.
- Use the same frozen golden sets, model, embeddings, passages, citations, and refusal rules wherever possible.
- Do not send real student documents or secrets to a hosted service.
- Do not change the default application flags during the comparison.
- Record latency, retrieval quality, answer quality, citation validity, refusal safety, and dependency/runtime cost.

## Pass lines, written before implementation

LangChain must match or improve the control on answer correctness, valid citations, and refusal safety; improve at least one retrieval measure by a meaningful amount on a fresh held-out set; and add no more than 0.5 seconds median answer time. If it does not pass, keep the native implementation and remove or isolate the experiment.

## Comparison shape

1. Build a small adapter around the existing database retriever and Ollama client.
2. Implement the same prompt and citation contract through LangChain.
3. Run unit and contract tests before model evaluations.
4. Run the frozen control and LangChain variants on the same machine and model.
5. Review every disagreement against the source page before deciding.

## Decision

Adopt only if the measured benefit clears the pass lines and the operational cost is acceptable. Otherwise record the result and leave the native RAG path unchanged.
