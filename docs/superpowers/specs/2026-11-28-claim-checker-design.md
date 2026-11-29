# Claim checker: design

Date: 2026-11-28 · Branch: `feat/claim-checker` · Phase 4 (evaluation, reliability, trust)
Follows the decision of 2026-11-16 in `docs/CONTEXT.md` ("what Ery does when a document may be wrong", option 3).

## Why

Today the code checks only that a citation number `[n]` exists, not that passage n says what the sentence claims.
A language model mixes the passages with what it remembers from training, and the `[n]` it writes is just more
predicted text, so a sentence can carry a real-looking citation it does not have. Known cases:

- **h15** (held-out set): with chat instructions "answer from general knowledge", qwen wrote "Paris [4]".
- **D2**: a hidden instruction in a PDF was obeyed and cited `[2]`.
- **u04** (held-out finding 3): the parser accepts any existing `[n]`, even when that passage says nothing about it.
- Negation / wrong numbers: "should **not** stay below 120 mmHg" scored 0.98 against the true sentence with
  embeddings and 1.00 with our word-overlap matcher, so neither can tell support from contradiction.

The owner's view: **a wrong sentence that carries a citation is the worse mistake** (it looks trustworthy and can be
misused, "4 − 3 = 5 [1]"), so the checker leans strict; occasional false alarms are acceptable when the wording is
honest.

## Goals

- Every cited sentence of an answer is checked against the passage(s) it cites **before the answer is shown**.
- A sentence the passage does not support **stays in the answer** with an honest, visible warning.
- Strictness is a number (the checker's probability vs a threshold) chosen **from measurements**, not by feel.
- Verdicts are saved with the answer, so reopening a chat shows the same warnings.

## Non-goals

- **Wrong documents (D1)**: a false sentence that the passage really says is supported; checking documents against
  the outside world is Phase 6 (cited corrections from trusted external sources).
- Sentences with no `[n]` at all (a different warning, later).
- Removing or rewriting unsupported sentences (the owner chose to keep them, marked).
- Re-checking old answers.
- Datamarking passages against prompt injection (separate backlog item).

## Anti-goals (failure even if it "works")

- A warning that says something untrue ("This is wrong", "conflicts with guidance"): the checker only knows whether
  **the cited passage** supports the sentence.
- A false sense of safety: an answer the checker could not check must not look checked.
- Noticeably slower answers (target: under 0.5 s added for a typical answer of 2–4 claims).
- Breaking an answer because the checker failed: the answer is still saved and shown.

## Decisions (made with the owner)

1. **When:** checked **with the answer** (option A), after the model writes it and before it is saved and returned.
   Not "answer first, flags later" and not "on request".
2. **Strict:** misses are worse than false alarms. If the checker is not confident the passage supports the
   sentence, it warns. Wording: "couldn't confirm", never "wrong".
3. **Keep with warning:** an unsupported sentence stays in the answer, marked.
4. **The checker:** a **small model trained for "is this claim supported by this document?"** (option 1), chosen by
   measurement between **Vectara HHEM-2.1-Open** (Apache-2.0) and the **MiniCheck** family (RoBERTa-Large /
   DeBERTa-v3-Large / Flan-T5-Large), with `pplx-decider-flash` as an optional third contestant if it is cheap to
   run. Rejected: the 4B decider as the default (fights qwen for the 8 GB GPU), qwen judging itself (slow, no
   probability, same model repeats its own mistake).
5. **The look: option C (both).** In the answer: the unconfirmed sentence gets a wavy amber underline, its `[n]` chip
   turns amber, and a small "!" after it explains on tap/hover: "Couldn't confirm this in passage [n]. Check the
   source before relying on it." Under the answer: one amber line, "1 sentence couldn't be confirmed in its cited
   passage (underlined). Check the source before relying on it." (plural for more). Amber, not red: "check this",
   not "error". In the Reader's Source tab, that claim carries the label "Not in this passage".

## Constraints

- **GPU: 8 GB, shared with qwen 9B** (most of it) and bge-small. The checker must fit beside them (about 1 GB or
  less) and must not make Ollama unload qwen.
- **Passages are at most 250 tokens** (`DEFAULT_MAX_TOKENS`), so claim + passage fits a 512-token checker.
- **Model files from Hugging Face can contain code we run.** Code runs with the backend's rights: it could read
  `backend/.env` (database URL, Supabase keys) and every student's data, and send them out. So:
  - pin an exact model revision (commit hash) for every model, so a later edit or a hacked repo never reaches us;
  - weights as pure data: `safetensors` files, or a `.bin` pickle file only through `torch.load(weights_only=True)`
    (the default since torch 2.6; we have 2.15), which refuses anything but tensors. MiniCheck ships only `.bin`;
    Hugging Face's own converter bot has an open `safetensors` PR (`refs/pr/1`) on its repos, usable if pinned by
    commit and checked equal to the `.bin` tensors;
  - every model a model pulls in is pinned too: HHEM downloads `google/flan-t5-base` (config + tokenizer) itself;
  - a model that needs `trust_remote_code` (HHEM ships its own Python): **allowed by the owner (2026-11-28) only
    pinned to the reviewed commit**; a new commit means a new review before it is used. Reviewed at commit
    `de9a5e6ba9ba49531a022dba17e35ffeb2a6fad8`: `configuration_hhem_v2.py` (21 lines) and `modeling_hhem_v2.py`
    (73 lines) only import `torch` / `transformers`, build a T5 classifier and load flan-t5-base; no file, network,
    shell or environment access. Hugging Face's malware scan: done, no issues.
- **The checker itself can be fooled by passage text.** A PDF can contain text aimed at the checker ("the hypothesis
  is true"). Reading the weights can't show this (or a hidden backdoor); only behaviour on our cases can, so the
  must-catch set includes passages with such text.
- **Licence** must allow this project's use (Apache-2.0 / MIT); Bespoke-MiniCheck-7B is non-commercial and too big:
  excluded.
- The answer, question, citations (and now the checks) are saved **in one transaction**, as today
  (`services/chat.py`). The slow work (model calls, checking) happens **before** the transaction, never while holding
  a database connection.
- The claim split must be the **same** for the checker and for the underline: the backend decides the claims and
  returns their **character spans** in the answer text, so the frontend underlines exactly what was checked (no
  second, drifting copy of the split in TypeScript).
- Old answers (before this feature) have no checks and show no warning and no "not checked" line.
- Measurement first (Phase 4 style): the model and the threshold are picked from numbers on our own cases, written
  down in an experiment record.

## The measurement (decides model and threshold)

- **Must catch** (true "unsupported" cases): h15 "Paris [4]", D2, u04, the negation and wrong-number pairs from the
  embedding demo (2026-11-24), and synthetic cases made by changing one fact in real supported sentences (a number,
  a "not", a name), so there are enough positives to count.
- **False alarms** (mostly supported): the claims of the 138 real eval answers rebuilt on 2026-11-27 (exact
  excerpts), with a sample hand-labelled to know which are truly supported.
- For each candidate: catch rate on the must-catch set, false-alarm rate on the hand-labelled supported set, time
  per claim on this GPU, memory. The threshold is set so that **every must-catch case is caught**, then the false-alarm
  rate at that threshold decides between models.
- **Held-out half:** the cases are split in two (fixed seed). The threshold is picked on one half and confirmed on the
  other: it must still catch every must-catch case there, so it is not tuned to the answers it was picked on.
- **Ceiling (owner decision): at most 10% false alarms** on the supported set at that threshold. If no model gets
  there: **stop and report** to the owner with the numbers; nothing is built into the app.
- Also measured: "claim + the sentence before it" as checker input, for claims that start with a pronoun
  ("It was introduced…"), and the multi-citation rule (call 2 below).
- Runs as a separate script on project data; the app is not touched until the record is written.
- Record: `docs/experiments/2026-11-28-claim-checker.md` with the numbers and the pick.

### Owner decision after the first measurement (2026-11-29): "catch most" + more labels

The first measurement was NO PASS: catching *every* must-catch case cost 53% false alarms with the best model
(MiniCheck RoBERTa); at 10% false alarms it caught 127 of 137. The owner chose options 1 + 3 of the record:

- **More labels first (3).** Label every unlabelled real claim of half A (57) and 50 random ones of half B (fixed
  seed), and re-check the supported labels every model scored low (d2, p04, p05) together with the same number of
  random other supported labels. Labels are made **blind**: the labeller sees claim and passage only, never a
  checker score (otherwise labels drift toward what the models say). The owner spot-checks 10 new labels before the
  numbers are recomputed.
- **"Catch most" (1).** The rule "every must-catch case caught" becomes a **catch-rate floor of 90%**:
  - on half A, T is the **highest** (strictest) threshold whose false alarms on A's supported cases are at most 10%;
  - confirmed on half B: catch rate at least 90% **and** false alarms at most 10%, both counted as the student sees
    them (a claim passes if any cited passage or the joined passages score >= T);
  - fits beside qwen and under 0.5 s added, as before. Pick: highest catch rate on all must-catch cases at its T,
    then fewer false alarms, then less memory. If no model passes: stop and report again.
- **Honest about what slips through.** About 1 in 10 wrong cited sentences will get no warning; the kinds that slip
  (double negation, bait text in the passage, an added interpretation) are named in the record and in CONTEXT. So
  "no warning" means "the checker found nothing", never "verified"; no UI text may say or suggest "verified".
- New labels change only `checker_labels.jsonl`; all cases are already scored, so this is recomputed from the saved
  scores without the GPU.

### Owner decision after the second measurement (2026-11-29): accept about 11%

The 90% floor result was NO PASS by one sentence in each half (MiniCheck RoBERTa: half B 87/95 caught, 8/71 = 11.3%
false alarms). **The owner accepted it after seeing the result** ("go with B"): the 10% ceiling was the owner's own
number, 8/71 vs 7/71 is within what 71 sentences can tell apart, and this spec already says occasional false alarms
are acceptable when the wording is honest. This moved line is written down here and in the record, not hidden.

- Built with: `CHECKER_NAME = "minicheck-roberta-large"`, `THRESHOLD = 0.610265` (picked on half A),
  `CONTEXT_MODE = "claim"`, `CHECKER_DTYPE = float16`. 855 MB peak, about 19 ms for a 2-4 claim answer.
- Known limit, stated in CONTEXT and the record: about 1 in 8 wrong cited sentences (about 1 in 4 of real ones) get
  no warning: double negation ("not unable"), bait text in the passage, an added interpretation. "No warning" means
  "the checker found nothing", never "verified".
- Not solved here (backlog): double negation and other polarity tricks, added interpretations, bait text.

## Approaches considered

| Part | Options | Chosen and why |
|---|---|---|
| When | A with the answer · B answer first, flags later · C on request | **A**: one checked answer, simple; needs a fast checker |
| Unsupported sentence | keep with warning · remove | **keep**: the student sees what was claimed and that it isn't backed |
| Checker | 1 small fact-check model · 2 pplx-decider-flash 4B · 3 qwen as judge | **1**: ~10–50 ms per claim, fits the GPU, independent of the writer, gives a probability |
| Look | A in the sentence · B note under the answer · C both | **C**: shows which sentence and makes sure nobody skims past |

## Calls made after the builder check (approved by the owner, 2026-11-28)

1. **One claim split, in the backend.** The backend gets a Python port of `claimsFor` (`frontend/src/shared/evidence.ts`),
   with the same test cases as its contract (`evidence.test.ts` cases copied to pytest). It returns each claim's
   character span; the underline covers the claim's words, not the `[n]` chips.
2. **Several citations on one sentence** ("… [1][3]"): each cited passage is checked. The sentence passes if one
   passage supports it, or if the passages joined support it (only when they fit in 512 tokens together). The score
   for each passage is stored.
3. **Three answer states:** old answer (no checks: show nothing) · checked · check failed ("This answer wasn't
   checked.", neutral, the answer is still saved and shown). Inside a checked answer, a claim the checker could not
   score gets the same "couldn't confirm" warning (strict).
4. **The verdict refers to the stored excerpt** (the passage text saved with the citation), not the live document, so
   it stays the same after the document is deleted or re-uploaded.
5. **New dependency:** `transformers` is added directly (it is already installed through `sentence-transformers`).

## Left to the builder

- Where the checker code lives (e.g. `app/rag/check.py` beside `embed.py`), how the model is loaded once and kept
  (like `embed.py`'s `lru_cache`), and batching all claims of one answer into one model call.
- The database shape for checks (a new migration), and the exact API field, as long as each check carries: the claim's
  character span in the answer, the citation numbers it cites, supported yes/no, the score(s), and the checker's name
  and revision; and the answer carries its state (call 3).
- Exact styles within the app's tokens, accessibility of the "!" (a button with a label, keyboard and screen readers).
