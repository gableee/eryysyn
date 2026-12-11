# Phase 5 LangChain comparison plan

## Scope

Compare an isolated LangChain implementation with the current native RAG implementation. No production default changes and no replacement of the existing pipeline during the experiment.

## Tasks

1. Inventory the native retrieval, prompt, citation, and evaluation contracts.
2. Add LangChain as an explicitly pinned, isolated dependency only if the environment supports it safely.
3. Write contract tests first for retrieved passage identity, prompt inputs, citation parsing, refusal behavior, and error handling.
4. Implement the smallest adapter possible, reusing the existing database and local model client.
5. Add an evaluator mode that records `implementation=native|langchain` without changing scoring.
6. Run the pre-registered frozen and fresh evaluations, including latency and safety checks.
7. Review failures against source PDFs and record the adopt/keep-native decision. Agree on specific quality, safety and latency criteria before implementation; an identical retriever is not expected to improve retrieval.

## Stop conditions

- Dependency or model behavior changes the control inputs.
- Secrets or real documents would leave the local environment.
- The candidate cannot meet the quality, safety, or latency criteria agreed before the run.
