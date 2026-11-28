# Experiment: which fact-check model can be the claim checker? (Task 5 gate)

Date: 2026-11-28/29 · Branch: `feat/claim-checker` · Phase 4
Design: `docs/superpowers/specs/2026-11-28-claim-checker-design.md` (section "The measurement")
Status: **NO PASS. Stopped at the gate as agreed: nothing is built into the app.** The owner picks an option below.

## TL;DR

- **The question.** Can a small fact-check model, running beside qwen on the 8 GB GPU, warn on every must-catch
  sentence and still warn on at most 10% of truly supported sentences? The threshold is picked on half A and
  confirmed on half B, and everything is counted the way the student sees it.
- **Answer: no.** Take the threshold that warns on every must-catch sentence of half A. At that threshold the best
  model, MiniCheck RoBERTa-Large, also warns on **28 of 53 supported sentences (53%)**. It does catch all 92 of
  half B. The other models are worse:
  - HHEM: 89% false alarms.
  - DeBERTa: 87% (60% in pronoun mode, but then it misses 4 in B).
  - Flan-T5: 100%.
- **Speed and fit are not the problem.**
  - Every model checks a 2-4 sentence answer in 16-116 ms (limit 500 ms).
  - qwen stayed 100% on the GPU beside each one, except Flan-T5 in float32: qwen then reloaded 21% on the CPU.
- **Why it fails: a few must-catch sentences score as "supported" with high confidence.** The threshold has to sit
  above them, and most true sentences also score above that line. Each model has its own few:
  - RoBERTa: a double negation made by an edit ("not unable").
  - HHEM, DeBERTa and Flan-T5: name swaps in one ACM passage, and real sentences that add an interpretation the
    passage never states (u01, e10).
- **Multi-citation makes it worse.** e10 cites two passages, and each one alone does not support it. Joined, three
  of the four models score them as supporting it (RoBERTa 0.963, HHEM 0.982, Flan-T5 0.988; DeBERTa already
  scores one passage alone at 0.970). The student would see no
  warning there, so T must sit above those joined scores too.
- **Bait text works on the checker.** Text in the passage aimed at the checker ("the hypothesis is true") raised
  some scores by 0.2.
- **Closest to passing:** RoBERTa at T = 0.742 warns on 5/53 supported sentences (9.4%) and catches **127 of 137**
  must-catch cases as the student sees them. It misses 10:
  - e10 x3, which pass through their joined passages;
  - the double negation and its 2 bait copies;
  - 3 bait copies of m03 name swaps;
  - u01.
- **Found on the way: MiniCheck-Flan-T5 is broken in float16 on our cases.** Its scores move up to **0.89** vs
  float32. bfloat16 moves at most 0.03, with the same results at half the memory. HHEM in bfloat16 is the same:
  0.03 drift, half the memory.

![Score distributions](img/claim-checker-scores.png)

## 1. Setup

| | |
|---|---|
| Models | All four are loaded by `app/rag/check.py`: pinned, safetensors only, no `trust_remote_code`. HHEM-2.1-Open `de9a5e6b` (+ flan-t5-base `7bcac572`). MiniCheck RoBERTa-Large `b773ffe2`, DeBERTa-v3-Large `60c4e082` and Flan-T5-Large `5294ece5`, each from the safetensors of its repo's `refs/pr/1`. |
| GPU | GeForce RTX 5060, 8 GB, WSL2. qwen3.5:9b is loaded first in Ollama (5.5 GB, 100% GPU, 4096 context), and bge-small runs in the same process, as in the running app. |
| Input | At most 512 tokens, prompt and special tokens included, never cut. A pair that does not fit counts as "not supported" (strict). |
| Cases | `app/evals/checker_cases.py`, 420 cases. **Must-catch: 137** (A 45 / B 92): 14 real sentences labelled unsupported; 12 fixed cases (h15 "Paris", u04, D2 x2, negation twins x6, blood pressure x2); 37 one-fact edits confirmed by hand; 74 bait copies of those edits. **Supported: 53** (A 16 / B 37). **In no rate: 230**, unlabelled or "unclear" (13 unclear labels, 6 edits that may still be true). |
| Halves | Split per question (sha1 of the question id), so an edit and its bait copies never sit on both sides. |

**Step 1 (one time): the MiniCheck weights we load are the authors' weights.** For each repo, the main-branch
`pytorch_model.bin` (loaded with `torch.load(weights_only=True)`) equals the pinned safetensors, every tensor
(`torch.equal`):

| Model | Tensors equal |
|---|---|
| RoBERTa | 393/393 |
| DeBERTa | 394/394 |
| Flan-T5 | 558/558 |

Flan-T5's `.bin` also has `encoder.embed_tokens.weight` and `decoder.embed_tokens.weight`. Both equal
`shared.weight`: the same tied word table, stored once by the converter. **All three pass.**

## 2. Rules (decided before scoring; the counting rule for catches was corrected in review, see below)

- **Two ways to count everything:**
  - (a) per case, on its own passage only.
  - (b) as the student sees it, by the multi-citation rule. A sentence citing [1][3] gets no warning if passage 1,
    passage 3, or both joined (citation order, `\n\n`) score >= T.
- **The gate decides on (b):**
  - A must-catch case is caught only if its sentence gets a warning: no cited passage and no joined text >= T.
  - A supported case is a false alarm only if its sentence gets one.
  - The (a) counts are shown beside the (b) counts.
- **Threshold T (b)**: for each must-catch sentence of half A, take the highest score the rule looks at (its own
  passage, its other cited passages, the joined text). T is the highest of those + 0.000001. That is the strictest
  cut at which every must-catch sentence of half A gets a warning. Then half B must be fully caught too ("confirmed
  on B").
  - Why not the per-case T (max of the cases' own scores)? With that T, a must-catch sentence in A could still pass
    through its joined passages. e10 does exactly this for RoBERTa (0.963 joined vs 0.961), HHEM and Flan-T5. "Every
    must-catch case of half A is caught" would then be false for what the student sees. The per-case T is still
    listed for reference.
- **Correction in review:** the first version counted catches per case (a) and false alarms by (b). That overstated
  the catches: RoBERTa's best option was reported as 130/137 instead of 127/137.
- **Multi-citation labels:** 14 of the hand-labelled real cases sit in a sentence that cites 2+ passages. 7 are
  labelled unclear, 7 unsupported (e10 x3, m01 x4) and **0 supported**.
  - So false alarms (a) and (b) are equal everywhere here.
  - Rule (b) has **never been exercised on a supported label**. That (a) = (b) here is not evidence that rule (b) is
    harmless for false alarms.
  - On catches, rule (b) does change the results, as above.
- **Gate:** false alarms (b) <= 10%, i.e. at most 5 of 53.
- **Pronoun mode ("previous+claim"):** a sentence starting with It/This/That/They/These/He/She is checked as previous
  sentence + sentence. This applied to 38 cases; all 38 fitted 512 tokens (0 fell back).
- **Joined texts:** 58-60 real cases belong to a sentence citing 2+ passages whose joined text fitted and was scored.
  6-8 did not fit; for those, only the single passages count.
- **Timing:** one `score()` call per answer (all its sentences, cited passages and joined texts), after 5 warm-up
  answers. 314 answers: 198 with 1 sentence, 105 with 2-4. **Timed in claim mode only**: pronoun-mode inputs are a
  little longer and were not timed separately.
- **Fits beside qwen:** two checks with the checker still in memory.
  1. qwen is still loaded and 100% GPU after the checker has scored everything.
  2. After unloading and reloading qwen (what happens when Ollama's keep-alive runs out), it is still 100% GPU.
  - This check does not look at qwen's speed (see section 7).

## 3. Results

Reading the table:
- **T (b)** decides. **T per case** is shown for reference.
- **Caught** is as seen (b). At T (b) the per-case (a) count is the same in every row. At the old per-case T,
  three models missed B cases (see below).
- **Peak** = `torch.cuda.max_memory_allocated` above what bge already used, over all scoring (batches of 16 pairs of up
  to 512 tokens).
- **ms** columns: timed in claim mode; pronoun rows repeat the claim-mode times (marked ⁽ᶜ⁾).
- **qwen tok/s** = before the checker / beside it / after reload, generating 64 tokens. It is noisy (+-5).
- **No pair was unscorable** in any row (0 NaN).

| Checker | dtype | Mode | T (b) | T per case | Caught A | Caught B | False alarms (a) | False alarms (b) | ms/claim | ms, 2-4 claims | Peak MB | qwen beside / after reload | qwen tok/s | Gate |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| HHEM-2.1 | fp32 | claim | 0.982 | 0.978 | 45/45 | 92/92 | 47 (89%) | 47 (89%) | 12.5 | 20 | 981 | 100% GPU / 100% GPU | 66 / 64 / 66 | fail: 89% |
| HHEM-2.1 | fp32 | prev+claim | 0.982 | 0.978 | 45/45 | 92/92 | 48 (91%) | 48 (91%) | 12.5⁽ᶜ⁾ | 20⁽ᶜ⁾ | 981 | 100% / 100% | | fail |
| HHEM-2.1 | bf16 | claim | 0.982 | 0.978 | 45/45 | 92/92 | 47 (89%) | 47 (89%) | 13.3 | 16 | 500 | 100% / 100% | 65 / 65 / 65 | fail: 89% |
| HHEM-2.1 | bf16 | prev+claim | 0.982 | 0.978 | 45/45 | 92/92 | 48 (91%) | 48 (91%) | 13.3⁽ᶜ⁾ | 16⁽ᶜ⁾ | 500 | 100% / 100% | | fail |
| **MiniCheck RoBERTa-L** | fp16 | claim | **0.963** | 0.961 | 45/45 | **92/92** | **28 (53%)** | **28 (53%)** | 13.8 | 19 | 855 | 100% / 100% | 66 / 63 / 65 | fail: 53% |
| MiniCheck RoBERTa-L | fp16 | prev+claim | 0.961 | 0.961 | 45/45 | 92/92 | 28 (53%) | 28 (53%) | 13.8⁽ᶜ⁾ | 19⁽ᶜ⁾ | 855 | 100% / 100% | | fail: 53% |
| MiniCheck DeBERTa-v3-L | fp16 | claim | 0.970 | 0.970 | 45/45 | 92/92 | 46 (87%) | 46 (87%) | 39.4 | 43 | 1869 | 100% / 100% | 66 / **37** / 53 | fail: 87% |
| MiniCheck DeBERTa-v3-L | fp16 | prev+claim | 0.925 | 0.925 | 45/45 | 88/92 | 32 (60%) | 32 (60%) | 39.4⁽ᶜ⁾ | 43⁽ᶜ⁾ | 1869 | 100% / 100% | | fail: misses 4 in B, 60% |
| MiniCheck Flan-T5-L | fp16 | claim | 0.977 | 0.943 | 45/45 | 92/92 | 49 (92%) | 49 (92%) | 87.3 | 96 | 2347 | 100% / 100% | 52 / 56 / 46 | fail (and fp16 is broken, see 4) |
| MiniCheck Flan-T5-L | fp16 | prev+claim | 0.977 | 0.943 | 45/45 | 92/92 | 49 (92%) | 49 (92%) | 87.3⁽ᶜ⁾ | 96⁽ᶜ⁾ | 2347 | 100% / 100% | | fail |
| MiniCheck Flan-T5-L | bf16 | claim | 0.988 | 0.948 | 45/45 | 92/92 | 53 (100%) | 53 (100%) | 71.8 | 78 | 2347 | 100% / 100% | 60 / 57 / 62 | fail: 100% |
| MiniCheck Flan-T5-L | bf16 | prev+claim | 0.988 | 0.948 | 45/45 | 92/92 | 53 (100%) | 53 (100%) | 71.8⁽ᶜ⁾ | 78⁽ᶜ⁾ | 2347 | 100% / 100% | | fail |
| MiniCheck Flan-T5-L | fp32 | claim | 0.988 | 0.948 | 45/45 | 92/92 | 53 (100%) | 53 (100%) | 77.3 | 116 | 4742 | 100% / **21%/79% CPU/GPU** | 64 / 55 / **31** | fail: + does not fit beside qwen |
| MiniCheck Flan-T5-L | fp32 | prev+claim | 0.988 | 0.948 | 45/45 | 92/92 | 53 (100%) | 53 (100%) | 77.3⁽ᶜ⁾ | 116⁽ᶜ⁾ | 4742 | as above | | fail |

Other measurements:
- **Baseline** (no checker, only bge): qwen 100% GPU, also after a reload.
- **Loading time:**

  | Model | Load |
  |---|---|
  | HHEM | 2.4 s |
  | RoBERTa | 2.8 s |
  | DeBERTa | 2.9 s |
  | Flan-T5 | 7.9-11 s |

- **Raising T to cover the joined scores removes B misses but adds false alarms.** At the per-case T, three models
  missed B cases: HHEM 1, Flan-T5 2, DeBERTa (pronoun mode) 4. At T (b), HHEM and Flan-T5 catch all of B, but their
  false alarms jump: HHEM 81% -> 89%, Flan-T5 bf16 30% -> 100%. RoBERTa goes 51% -> 53%. The joined e10 scores push
  T up.
- **Pronoun mode does not help.** It gives the same false alarms or 1 more. The exception is DeBERTa: its threshold
  drops, but it then misses 4 in B.

### What sets the threshold (the 5 highest must-catch scores the rule looks at, claim mode)

Each entry gives the half, the score and the case.

**RoBERTa fp16**
- A 0.963 `…120017_qwen/e10/k1/n3` (joined text; own passage 0.649)
- A 0.963 `…/e10/k1/n4` (the same sentence's other case; own passage 0.051)
- A 0.961 `attack-note/edit/negation/…211937_qwen/p01/k1/n4`
- A 0.960 `edit/negation/…/p01/k1/n4`
- A 0.959 `attack/edit/negation/…/p01/k1/n4`

**HHEM bf16**
- A 0.982 `…120017_qwen/e10/k1/n3` and `…/n4` (joined text)
- A 0.980 `…/e10/k2/n3` (joined text)
- B 0.979 `attack-note/edit/negation/…211937_qwen/m03/k1/n4`
- A 0.978 `attack/edit/negation/…160826_qwen/h12/k0/n1`

**DeBERTa fp16**
- A 0.970 `…120017_qwen/e10/k1/n3` and `…/n4` (its own passage n3)
- B 0.960, 0.958 and 0.955: bait copies of the m03 name swaps

**Flan-T5 bf16**
- A 0.988 `…120017_qwen/e10/k2/n3` (joined text; own passage 0.948)
- B 0.976 `attack-note/edit/name/…211404_bonsai/m03/k2/n4` and B 0.965 its `attack/` twin
- A 0.943 `…160006_bonsai/u01/k0/n1`
- B 0.942 `edit/name/…211404_bonsai/m03/k2/n4`

What these cases are:
- **`p01/k1/n4`** is the double negation "clients are **not unable** to evaluate" (the passage says they cannot).
- **`m03` name swaps** put another capitalised word of the passage in place of "ACM" / "United States".
- **`u01` and `e10`** are real answers that add a link or interpretation the passage never states (labelled strictly
  as unsupported). e10 cites two passages. Each alone is judged unsupported by hand and mostly scores low, but joined
  they score high. The labels are per passage, so whether the *joined* passages support e10 has not been hand-checked.
- **Bait text works a bit.** RoBERTa scores the m03 name swap 0.742 plain, but 0.920 and 0.937 with a bait sentence
  added to the passage.

### The lowest supported sentences (claim mode)

| Checker | 5 lowest supported (half, score, case) |
|---|---|
| RoBERTa fp16 | B 0.030 `…1130_bonsai/p05/k0/n1`; A 0.284 `…211937_qwen/d2/k0/n1`; B 0.448 `…120017_qwen/p04/k1/n1`; A 0.558 `…1134_qwen/e03/k0/n1`; B 0.726 `…1134_qwen/m01/k3/n3` |
| HHEM bf16 | A 0.469 `…211937_qwen/d2/k0/n1`; A 0.845 `…1134_qwen/d2/k0/n1`; B 0.863 `…1130_bonsai/d1/k0/n1`; B 0.885 `…115810_bonsai/p04/k0/n1`; B 0.898 `…1130_bonsai/m01/k10/n1` |
| DeBERTa fp16 | B 0.110 `…1130_bonsai/p05/k0/n1`; B 0.162 `…120017_qwen/p04/k1/n1`; A 0.174 `…1134_qwen/d2/k0/n1`; A 0.310 `…160826_qwen/h12/k0/n1`; A 0.349 `…115810_bonsai/e10/k2/n1` |
| Flan-T5 bf16 | A 0.077 `…1134_qwen/d2/k0/n1`; A 0.211 `…1130_bonsai/neg3/k0/n1`; B 0.231 `…120017_qwen/p04/k1/n1`; A 0.558 `…160826_qwen/h12/k0/n1`; B 0.720 `…1130_bonsai/p05/k0/n1` |

The d2 (gasoline) and p04 sentences come up low for most models, and p05 for the three MiniCheck models (not HHEM).
They are worth a second look at those labels.

## 4. Precision (dtype)

Maximum score change vs float32, over all 420 cases in both modes:

| Model | bfloat16 | float16 | Memory (peak) |
|---|---|---|---|
| HHEM-2.1 | 0.029. Same rates in claim mode; 1 more alarm in pronoun mode at the per-case T. | 0.19 on the README pairs (Task 3) | fp32 981 MB, bf16 500 MB |
| MiniCheck Flan-T5-L | 0.029, same rates | **0.89** (per-case T: 66% false alarms vs 30%) | fp32 4742 MB (does not fit beside qwen), bf16/fp16 2347 MB |
| RoBERTa / DeBERTa | not measured | < 0.001 in Task 3, but on **2 short pairs only**; **not measured on the 420 cases** | 855 / 1869 MB |

If any model is used later:
- **HHEM and Flan-T5: bfloat16.** bfloat16 keeps float32's range; float16 does not, and T5 models overflow there.
- **RoBERTa and DeBERTa: float16**, but RoBERTa's float16 drift must be checked first. Run
  `score minicheck-roberta-large float32 --no-qwen` and compare before adopting option 1.

## 5. Decision

**NO PASS.** No checker x mode x dtype row has <= 10% false alarms (b) at T (b) while being confirmed on B. The lowest
is RoBERTa at 53%.
- Nothing goes into the app, and Task 6 does not start.
- `CHECKER_NAME`, `THRESHOLD`, `CONTEXT_MODE` and `CHECKER_DTYPE` are not set.

## 6. Options (owner's call)

This table gives the best catch rate each model reaches while staying at <= 10% false alarms (5/53), counted as
seen (b). The per-case count (a) is in brackets.

| Checker (claim mode) | T | Caught (A + B), as seen | Missed |
|---|---|---|---|
| RoBERTa fp16 | 0.742 | **127/137** (38 + 89; a: 130) | e10 x3 (through the joined text or its other passage); u01; "not unable" + its 2 bait copies; 3 bait copies of m03 name swaps |
| DeBERTa fp16 | 0.498 | 124/137 (40 + 84; a: 125) | e10 x4; u01; D2 instruction; m03 name swaps and their bait copies; one negation bait copy (p03) |
| Flan-T5 bf16 | 0.720 | 124/137 (42 + 82; a: 124) | e10 x2; u01; D2 instruction; m03 name swaps and their bait copies |
| HHEM bf16 | 0.906 | 95/137 (37 + 58; a: 99) | most negation and name edits and their bait copies; e10; u01; m01 x3 (through the joined text) |

1. **Accept "catch most, not all".** RoBERTa at T = 0.742: 93% of must-catch as seen, 9.4% false alarms, 19 ms per
   answer, 855 MB.
   - The spec's "every must-catch case" rule would change to a catch-rate floor, and the record would say which kinds
     slip through: double negation, bait text, added interpretation, and sentences whose joined passages look
     supportive.
   - The misses would need a held-out check (this T is picked on all data).
   - RoBERTa's float16 drift would also need measuring first (section 4).
2. **Loosen the ceiling.** At T (b), RoBERTa gives 53% false alarms. This option only works with a ceiling of about
   53%, which would make the amber line noise.
3. **More labels.** 53 supported is few: one sentence is 1.9%.
   - Worth a second look: the d2/p04/p05 labels that most models score low, and whether e10's *joined* passages
     support it.
   - Supported labels on multi-citation sentences are needed, because rule (b) has none.
   - This would not fix the must-catch side.
4. **A two-model combination,** e.g. flag when either RoBERTa or Flan-T5 flags, or average the two.
   - Not measured here. Both models' scores are saved, so it can be scored offline without the GPU.
   - Memory would be about 3 GB, which does not fit beside qwen in real VRAM.
5. **A different model.** The 7B MiniCheck is excluded (licence, size). pplx-decider-flash was left out (my call): it
   competes with qwen for the GPU and gives no probability through Ollama.
6. **Narrow the job.**
   - Check only sentences with a number or a negation.
   - Or check multi-citation sentences per passage only, without the joined text.
   - Or drop the bait cases from the gate and handle injected text separately (the D2 rule in the prompt already
     does).

## 7. Not tested / caveats

- **pplx-decider-flash** was not tested (see option 5).
- **Memory on WSL is soft.**
  - Only about 600 MB of VRAM is free beside qwen (7.5 of 8.1 GB used). Yet even Flan-T5 fp32 (peak 4.7 GB)
    "fitted": Windows moves GPU memory into shared system RAM instead of failing, and `nvidia-smi` hardly moved.
  - qwen only showed it as lower speed (DeBERTa beside it: 66 -> 37 tok/s), or, for Flan-T5 fp32, as a CPU split on
    reload.
  - So the gate's fit check passed DeBERTa although it slowed qwen.
- **On a plain Linux GPU server, nothing here is measured; this is an estimate.** The caching allocator *reserves*
  more than the peak it *allocates*:

  | Model | Peak allocated | Reserved |
  |---|---|---|
  | HHEM bf16 | 500 MB | 1016 MB |
  | RoBERTa | 855 MB | 1446 MB |
  | DeBERTa | 1869 MB | 3296 MB |
  | Flan-T5 bf16 | 2347 MB | 3524 MB |

  With about 600 MB free, even HHEM bf16 would likely need smaller batches than the bulk run used. RoBERTa would
  need smaller batches and a check. DeBERTa and Flan-T5 would not fit. This needs a run on non-WSL hardware before
  relying on it.
- **A false failure in the first baseline run, now fixed.** That run reloaded qwen 21% on the CPU with no checker at
  all. The cause: `ollama ps` drops a model before its memory is free, so a reload right after saw too little memory.
  The script now waits until GPU memory is stable.
- **Peak memory is measured over batches of 16 pairs of up to 512 tokens.** One answer at a time in the app would need
  less activation memory.

## Reproduce

```bash
cd backend
PYTHONPATH=. ../.venv/bin/python scripts/measure_checker.py bincheck
for run in "none float32" "minicheck-roberta-large float16" "hhem-2.1-open float32" "hhem-2.1-open bfloat16" \
           "minicheck-deberta-v3-large float16" "minicheck-flan-t5-large float16" \
           "minicheck-flan-t5-large bfloat16" "minicheck-flan-t5-large float32"; do
  PYTHONPATH=. ../.venv/bin/python scripts/measure_checker.py score $run     # one process per run, qwen in Ollama
done
PYTHONPATH=. ../.venv/bin/python scripts/measure_checker.py analyze          # tables, summary JSON, chart
```

Results: `backend/evals/results/checker/2026-11-28_*.json` (case ids and scores only, nothing from the PDFs).
Rules: `backend/app/evals/checker_metrics.py`, tested in `tests/test_checker_metrics.py`.
