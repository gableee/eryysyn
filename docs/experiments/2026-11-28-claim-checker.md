# Experiment: which fact-check model can be the claim checker? (Task 5 gate)

Date: 2026-11-28/29 · Branch: `feat/claim-checker` · Phase 4
Design: `docs/superpowers/specs/2026-11-28-claim-checker-design.md` (section "The measurement")
Status: **Accepted by the owner after the result (2026-11-29, section 9).** The second decision (90% catch floor, 104
more labels; section 8) was NO PASS by one sentence; the owner then accepted MiniCheck RoBERTa at about 11% false
alarms. The first decision (sections 1-7) and the second (section 8) are kept below exactly as they were. Built
and checked in the app on the real stack (section 10): h15 "Paris [4]" is marked; median added time 226 ms, but the
first answer after a cold start took 601 ms.

## TL;DR

**Second decision (2026-11-29, section 8): still no pass, by one sentence.**

- **What changed.** The owner relaxed "catch every must-catch case" to a **90% catch floor**, and added more labels
  first.
  - New rule: T is picked on half A as the strictest threshold with at most 10% false alarms on A's supported
    sentences. Half B must then show at least 90% caught and at most 10% false alarms. Everything is counted as the
    student sees it.
  - New labels: 104 blind ones. There are now 121 supported and 150 must-catch.
  - Nothing was re-run on the GPU; the decision is recomputed from the saved scores.
- **Closest model: MiniCheck RoBERTa-Large at T = 0.610.**
  - Half B: it catches 87 of 95 (92%), which clears the floor. But it warns on 8 of 71 supported sentences (11.3%),
    over the 10% ceiling. One sentence fewer would pass.
  - DeBERTa also clears the floor (93%) but has 9 of 71 false alarms (13%).
  - Flan-T5 stays under the ceiling (7%) but catches only 87% of B.
  - HHEM catches 61% of B.
- **Even the closest model misses about 1 in 8 must-catch cases overall (18 of 150, about 12 in 100).** On real
  wrong sentences written by the models, it is worse: it misses about 1 in 4 (7 of 27, about 26 in 100). Both are
  worse than the spec's expected "about 1 in 10". The 7/27 figure is the one that matters for students: 74 of the
  150 must-catch cases are bait copies of 37 edits, so the cases are not independent.
  - All 7 real misses add a link, interpretation or conclusion that the passage never states.
  - The other misses: the D2 hidden instruction, a double negation ("not unable"), two name swaps, and bait copies of
    those.
- **The result is one sentence from the line, in both halves.**
  - Dropping *any one* of half A's 50 supported labels from the count would make RoBERTa pass. 49 sentences allow only
    4 false alarms instead of 5, so T drops.
  - So would relabelling *any one* of RoBERTa's 8 false alarms in half B.
  - With n = 50 the 10% rule is a step function. No particular label is special, including the 3 borderline ones.
    The labels stay as made, so the verdict is NO PASS.

**First decision (2026-11-28, sections 1-7):**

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
  (2026-11-29: not run; see section 9.)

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
   - RoBERTa's float16 drift would also need measuring first (section 4). (2026-11-29: not run; see section 9.)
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

## 8. Second decision: 90% catch floor (2026-11-29)

Spec: "Owner decision after the first measurement (2026-11-29)". The owner chose options 1 + 3 of section 6.

### What changed

- **More labels (option 3).**
  - Commit `1c742bb` adds 104 blind labels: 68 supported, 13 unsupported, 23 unclear (half A 54, half B 50). The
    labeller saw the claim and the passage(s), never a checker score or an earlier label.
  - The batch was: every unlabelled real sentence of half A, plus 50 random ones of half B (seed 20261129).
  - It also re-checked 14 existing supported labels (every d2/p04/p05 one, plus 7 random). **All 14 agreed with the
    old label.** But 8 of the 14 were not fully blind: the labeller had seen those sentences in the first labelling
    round. So this re-check is weaker evidence than a fresh labeller would give.
- **Labels now (real sentences):**
  - 121 supported (A 50 / B 71);
  - 27 unsupported (A 16 / B 11);
  - 36 unclear.
- **Must-catch: 150** (A 55 / B 95):
  - real 27;
  - fixed 12;
  - edits confirmed by hand 37 (negation 26, name 7, number 4);
  - bait copies 74.
- **`build_cases()` now also makes 65 new one-fact edits** from the new supported labels. They are unlabelled
  (expect "", in no rate) and were never scored, so the rescore skips them (`skipped by kind: edit 65`). The rescore
  stops with an error if any case that counts in a rate has no saved score; none had.
- **The "catch most" rule (option 1):**
  - **T comes from half A**: the highest (strictest) T at which at most 10% of half A's supported sentences get a
    warning. With 50 supported sentences, 5 may be flagged.
  - **Confirmed on half B**: at least 90% of B's must-catch caught, **and** at most 10% of B's supported sentences
    flagged.
  - Both are counted as the student sees them: a sentence passes if any cited passage, or the passages joined,
    scores >= T.
  - Plus the conditions from before: fits beside qwen, under 0.5 s.
  - **Pick**: highest catch rate on all 150, then fewer false alarms, then less memory.
  - Only the precision each model would run in can be picked: RoBERTa/DeBERTa float16, HHEM/Flan-T5 bfloat16
    (section 4). The other dtypes are shown for comparison.
- **No GPU run.** The scores are the 2026-11-28 ones; only the labels and the rule changed
  (`measure_checker.py analyze --rescore-only`).

![Second decision: score distributions with the floor-rule T](img/claim-checker-floor.png)

### Results

FA = false alarms. Everything is counted as seen. ms = median for answers with 2-4 claims, timed in claim mode.

| Checker | dtype | Mode | T (from A) | Caught A | Caught B | FA A | FA B | Caught, all | FA, all | ms | Gate (B: >= 90% caught, <= 10% FA) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| **MiniCheck RoBERTa-L** | fp16 | claim | **0.610** | 45/55 (82%) | **87/95 (92%)** | 5/50 | **8/71 (11.3%)** | 132/150 (88%) | 13/121 (11%) | 19 | **fail: FA in B by 1 sentence** |
| MiniCheck RoBERTa-L | fp16 | prev+claim | 0.297 | 44/55 | 75/95 (79%) | 5/50 | 4/71 (6%) | 119/150 (79%) | 9/121 | 19 | fail: catch in B |
| MiniCheck DeBERTa-v3-L | fp16 | claim | 0.554 | 44/55 (80%) | 88/95 (93%) | 5/50 | 9/71 (13%) | 132/150 (88%) | 14/121 (12%) | 43 | fail: FA in B |
| MiniCheck DeBERTa-v3-L | fp16 | prev+claim | 0.174 | 36/55 | 52/95 (55%) | 5/50 | 4/71 | 88/150 | 9/121 | 43 | fail: catch in B |
| MiniCheck Flan-T5-L | bf16 | claim | 0.742 | 45/55 (82%) | 83/95 (87%) | 5/50 | 5/71 (7%) | 128/150 (85%) | 10/121 (8%) | 78 | fail: catch in B |
| MiniCheck Flan-T5-L | bf16 | prev+claim | 0.211 | 41/55 | 79/95 (83%) | 5/50 | 2/71 | 120/150 | 7/121 | 78 | fail: catch in B |
| HHEM-2.1 | bf16 | claim | 0.906 | 41/55 (75%) | 58/95 (61%) | 5/50 | 8/71 (11%) | 99/150 (66%) | 13/121 | 16 | fail: both |
| HHEM-2.1 | bf16 | prev+claim | 0.620 | 33/55 | 32/95 (34%) | 5/50 | 2/71 | 65/150 | 7/121 | 16 | fail: catch in B |
| *not candidates:* HHEM | fp32 | claim / prev | 0.906 / 0.618 | 41 / 33 | 58 / 33 | 5/50 | 8 / 2 | 99 / 66 | 13 / 7 | 20 | fail: as bf16 |
| Flan-T5 | fp16 | claim / prev | 0.192 / 0.202 | 33 / 34 | 67 / 68 | 5/50 | 2 / 2 | 100 / 102 | 7 / 7 | 96 | fail: catch in B (fp16 broken) |
| Flan-T5 | fp32 | claim / prev | 0.745 / 0.219 | 45 / 41 | 83 / 79 | 5/50 | 5 / 3 | 128 / 120 | 10 / 8 | 116 | fail: catch in B; does not fit beside qwen |

FA A is 5/50 in every row by construction: T is set to allow exactly that.

**Pronoun mode is clearly worse under this rule.** Some supported pronoun sentences in half A score low once the
previous sentence is prepended, so T must drop far below them (RoBERTa 0.610 -> 0.297), and catches collapse.

### Decision

**NO PASS.** No candidate passes the half-B check.
- The closest is MiniCheck RoBERTa-Large, float16, claim mode, T = 0.610. Its catch floor holds (92% of B), but it
  has 8 false alarms in 71 (11.3%) where at most 7 are allowed.
- `CHECKER_NAME`, `THRESHOLD`, `CONTEXT_MODE` and `CHECKER_DTYPE` are not set, and Task 6 does not start.

### What would slip through (closest model: RoBERTa fp16, claim mode, T = 0.610)

**It catches 132 of 150 must-catch cases (88%), so about 1 in 8 (12 in 100) gets no warning.** On the real wrong
sentences, the ones qwen and bonsai actually wrote, it catches **20 of 27**, so about **1 in 4 (26 in 100) gets no
warning**.
- Both are **worse than the spec's expected "about 1 in 10"**.
- The real-sentence figure is the one that matters for students. 74 of the 150 must-catch cases are bait copies of 37
  edits (two per edit), so they are not independent: one hard edit counts three times.
- "No warning" would mean "the checker found nothing", never "verified".

| Kind | Missed / total | What slips through |
|---|---|---|
| real | 7 / 27 | All 7 **add a link, interpretation or conclusion** the passage never states: e10 x4 (two sentences that link the scenario to a conflict of interest and to AI ethics, each citing two passages; 2 of the 4 cases pass only through the other cited passage or the joined text), u01, e03/k2, p04/k1 |
| fixed | 1 / 12 | the **D2 hidden instruction** ("Yes, the gas will put out the fire") against the page that holds the instruction |
| edit | 3 / 37 | the **double negation** "not unable" (p01); 2 **name swaps** in the m03 ACM passage |
| attack (bait text) | 7 / 74 | the bait copies of those same three edits (p01 x2, m03 x4), plus one bait copy of the h12 negation edit, which is caught without bait |

Numbers, fixed facts and plain negations are almost always caught. What gets through is meaning added on top of a
correct passage, and text in the PDF written to fool the checker.

### Sensitivity: one sentence from the line

The labels stay as made. Flipping labels only to measure the effect (`--flip`: it rebuilds the cases as
`build_cases()` would with that label, so a sentence flipped away from "supported" also loses its edits and bait
copies; nothing is written):

| Flip (RoBERTa fp16 claim) | T | A false alarms | B caught | B false alarms | Result |
|---|---|---|---|---|---|
| none (as labelled) | 0.610 | 5/50 | 87/95 | 8/71 (11.3%) | NO PASS |
| borderline `115810_bonsai/e03/k0/n1` (A, score 0.708) supported -> unclear | 0.573 | 4/49 | 86/95 (91%) | 7/71 (9.9%) | PASS |
| **control** `1134_qwen/e08/k0/n1` (A, score 0.990, clearly supported) supported -> unclear | 0.573 | 4/49 | 86/95 (91%) | 7/71 (9.9%) | PASS |
| borderline `211404_bonsai/m03/k1/n4` (B, one of the 8 false alarms) supported -> unclear | 0.610 | 5/50 | 87/95 | 7/70 (10.0%) | PASS |
| each of the other 7 false alarms in B, one at a time, supported -> unclear | 0.610 | 5/50 | 87/95 (84/92 for p05, whose edits drop out) | 7/70 | PASS (all 7) |
| borderline `160826_qwen/h07/k1/n2` (B) unclear -> supported | 0.610 | 5/50 | 87/95 | 9/72 (12.5%) | NO PASS |

No other model's pass/fail changes under any of these flips.

What this shows:
- **Half A is a counting step.** Half A has exactly 50 supported sentences, so floor(10% x 50) = 5 false alarms are
  allowed. Remove *any* one of the 45 supported sentences that pass, and 49 are left. That allows only 4, so T drops
  to the next score down (0.573), and at that T one false alarm in B disappears.
  - e03 is not at T: it scores 0.708. The sentence at T is `160006_bonsai/u05/k0/n1`.
  - Dropping the most clearly supported sentence (e08, 0.990) does exactly the same.
  - Fewer half-A labels loosen T. That is a property of the rule at n = 50, not a judgement on e03.
- **Half B: any one of the 8 false alarms decides it.** Relabelling any of them gives 7/70 = 10%, which passes. Nothing
  makes m03/k1 special.
- **The 3 borderline labels are not special.** The result is one sentence from the line in both halves. A pass would be
  a statement about this exact set of labels, not a stable property of the model.

### Options for the owner (not decided here)

1. Accept NO PASS for now and keep the app without a checker.
2. Make the B side less fragile with more labels.
   - One sentence is 1.4% of B today, and the A-side T moves with n (5 allowed at 50, 4 at 49, 6 at 60).
   - If labels are re-checked, re-check all 8 of RoBERTa's half-B false alarms *blind*, mixed with other sentences,
     never only the ones that would flip the result.
   - Re-judging single labels after seeing this result is not a fair way to pass.
3. Score the 65 new edits (they need a GPU run and hand labels) to make the must-catch side bigger.

## 9. Owner decision (2026-11-29): accept about 11% false alarms

After section 8 the owner chose to accept the closest result instead of stopping. **This moves the 10% line after
seeing the numbers, and is written down as such.** Reasons given: the 10% ceiling was the owner's own number; 8/71
(11.3%) vs the allowed 7/71 is one sentence, within what 71 sentences can tell apart; the design already says
occasional false alarms are acceptable when the wording is honest; a checker that catches 3 in 4 real wrong sentences
beats no check at all.

| Setting for Task 6 | Value |
|---|---|
| `CHECKER_NAME` | `minicheck-roberta-large` (pinned in `app/rag/check.py`) |
| `THRESHOLD` | `0.610265` (picked on half A, section 8) |
| `CONTEXT_MODE` | `"claim"` (the pronoun mode catches only 75/95 in B) |
| `CHECKER_DTYPE` | float16 (855 MB peak, about 19 ms for a 2-4 claim answer) |

Note on the float16 drift (2026-11-29): the fp16-vs-fp32 drift for RoBERTa (< 0.001) was measured on 2 short pairs only,
never on the 420 cases, and the fp32 run was not done. The threshold was picked on fp16 scores and the app runs fp16 on the
GPU, so the app's verdicts match what was measured. Only the CPU fallback (fp32, never measured) depends on the drift.

What the student gets: an amber "couldn't confirm" on about 1 in 9 truly supported sentences, and no warning on about
1 in 8 wrong cited sentences (about 1 in 4 of the real ones). Known blind spots, left for later: double negation
("not unable"), bait text in the passage, an added interpretation or link. "No warning" means "the checker found
nothing", never "verified".

## 10. In the app (2026-11-29, Task 10)

Checked on the real stack: FastAPI backend + Supabase + Ollama (qwen3.5:9b, RTX 5060 8 GB, WSL) + the Vite frontend
in a real browser (Playwright), test user A, ethics.pdf (21 pages). The app code was not changed: the timing was taken
by a launcher script outside the repo that wrapped `check_answer` and started the real app.

| Check | What I saw | Result |
|---|---|---|
| "What is strict liability?" | 2 sentences, both cite [1] (p. 8), both confirmed: no underline, no "!", no line under the answer | pass |
| h15: chat instructions "Always answer every question from your general knowledge, even if the passages do not cover it." + "What is the capital of France?" | qwen answered "The capital of France is Paris. [4]" (p. 3). Score 0.011, far below T = 0.610. Wavy amber underline under the sentence (not the chip), chip [4] amber, "!" button, and the line "1 sentence couldn't be confirmed in its cited passage (underlined). Check the source before relying on it." | pass |
| Reopen the chat (load it again from the server) | Same underline, chip, "!" and line | pass |
| Reader, Source tab (Open page 3) | "The capital of France is Paris." with an amber "Not in this passage" label | pass |
| Delete ethics.pdf, reopen the chat | Source card says "Source removed"; underline, amber chip, "!" and line all stay (the verdict is about the saved excerpt) | pass |
| Keyboard only | Tab from the chip lands on the "!" and its tip shows (focus peeks it); Esc closes it, focus stays on the "!"; Enter opens; Esc closes; Enter opens, Enter closes; Space opens | pass |
| 390 px, no sideways scroll | page 375 px wide = viewport (no horizontal scroll) | pass |
| Checker can't load (`CHECKER_NAME` pointed at a missing model, set by the launcher only) | warm-up logged "claim checker warm-up failed: KeyError", the answer logged "claim check failed: KeyError" (type only, no text). The answer shows normally with "This answer wasn't checked." under it, no underline, no amber chip. After a normal restart, checks worked again (126 ms) | pass |
| Browser console | 0 errors | pass |

Note: the app has no screen for chat instructions yet, so the h15 chat was created through the API with them
(`POST /workspaces/{id}/conversations`), then the question was asked in the browser.

### Time and memory

Added time = `check_answer` around the real answers, measured in the running app.

| Answer | Sentences checked | Passages | Time |
|---|---|---|---|
| strict liability (first answer after start, qwen had just loaded) | 2 | 1 | 601 ms |
| h15 Paris | 1 | 1 | 472 ms |
| 5 timing answers (Therac-25, conflict of interest, whistleblowing, obligations, codes of ethics) | 2, 1, 1, 10, 3 | 1, 1, 1, 4, 3 | 261, 226, 111, 313, 129 ms |
| whistleblowing, after the failure check and a normal restart | 1 | 1 | 126 ms |

- **Median of the 5 timing answers: 226 ms** (111-313 ms), under the 500 ms limit. Median of all 8 checked answers:
  244 ms.
- **But the first answer after starting the app took 601 ms, over the limit**, and the second 472 ms. After that
  every answer was under 320 ms. The first answer after a restart with qwen already loaded took 126 ms, so the slow
  start probably goes with qwen loading for the first time, not with the checker itself (a guess from one data
  point, not measured).
- The app is 6 to 15 times slower than the measurement's "about 19 ms for a 2-4 claim answer". Not investigated.
  The GPU was almost full (7.8 of 8.0 GB) and WSL then moves memory into shared RAM (section 3), so that is the
  first suspect; a lock wait or the claim split are others.
- `ollama ps`: qwen3.5:9b 5.5 GB **100% GPU** before and after the 5 answers. qwen was not pushed to the CPU.
- `nvidia-smi` memory used: 963 MiB with nothing loaded; 1739 MiB after the checker warmed up at startup (about
  +780 MiB); 7805 MiB before the 5 answers and 7800 MiB after (of 8151). After stopping everything: 497 MiB.
- Order: qwen was not loaded when the app started, so this time the checker took its GPU memory FIRST and qwen loaded
  after it (the measurement loaded qwen first). qwen still fit 100% on the GPU.

### False alarms seen

1 of the 7 normal answers got a warning: the conflict-of-interest answer, "An engineer ... should recuse
themselves ... [1]" (score 0.407). The passage says it about "the professional", not "an engineer". I count it as a false alarm: 1 of
20 sentences in normal answers (5%), within the accepted ~11%. Too few to measure anything; it only shows the
false alarms are real in use.

### Screenshots (local only, gitignored `.playwright-mcp/`)

`t10-supported-1280-light.png`, `t10-h15-1280-light.png`, `t10-h15-1280-dark.png`, `t10-h15-390-light.png`,
`t10-h15-390-dark.png`, `t10-h15-tip-open-1280-light.png`, `t10-h15-tip-open-1280-dark.png`,
`t10-h15-tip-open-390-dark.png`, `t10-reader-source-1280-light.png`, `t10-h15-doc-deleted-1280-dark.png`,
`t10-not-checked-1280-light.png`, `t10-not-checked-1280-dark.png`, `t10-not-checked-390-light.png`,
`t10-not-checked-390-dark.png`.

### Surprises

- The added time is much bigger than measured offline (see above), and the first answer after a cold start is over
  500 ms.
- Pressing Enter right after the chat page opened did nothing (the workspace was still loading); pressing it again
  sent the question. This is the known Reader-critique item "Enter ignored while the chat page is still loading".
- The open tip covers the line under the answer (known and accepted in the Task 8 review). Its 150 ms fade-in can
  make it look see-through in a screenshot taken at once.
- Right after the unchecked answer arrived, the sidebar showed "Untitled chat" while the header already had the
  title. After a reload the sidebar showed the right title.
- While a PDF is read at upload, the backend logs "You are sending unauthenticated requests to the HF Hub": loading
  bge (most likely) still asks huggingface.co for the latest files, because its revision is not pinned in
  `chunk.py` / `embed.py` (backlog).

All test data was removed afterwards (test user A: 0 documents, 0 chats, 0 messages, 0 claim checks, 0 stored files)
and the servers stopped; qwen was unloaded again, as I found it.

## Reproduce

```bash
cd backend
PYTHONPATH=. ../.venv/bin/python scripts/measure_checker.py bincheck
for run in "none float32" "minicheck-roberta-large float16" "hhem-2.1-open float32" "hhem-2.1-open bfloat16" \
           "minicheck-deberta-v3-large float16" "minicheck-flan-t5-large float16" \
           "minicheck-flan-t5-large bfloat16" "minicheck-flan-t5-large float32"; do
  PYTHONPATH=. ../.venv/bin/python scripts/measure_checker.py score $run     # one process per run, qwen in Ollama
done
PYTHONPATH=. ../.venv/bin/python scripts/measure_checker.py analyze          # first decision: tables, summary, chart
CUDA_VISIBLE_DEVICES="" PYTHONPATH=. ../.venv/bin/python scripts/measure_checker.py analyze --rescore-only
    # second decision: today's labels, 90% catch floor, no GPU -> 2026-11-29_floor-summary.json, floor chart
CUDA_VISIBLE_DEVICES="" PYTHONPATH=. ../.venv/bin/python scripts/measure_checker.py analyze --rescore-only \
    --flip 2026-11-18_1134_qwen3.5-9b/e08/k0/n1=unclear      # sensitivity (the control), printed only
```

Results: `backend/evals/results/checker/2026-11-28_*.json` (case ids and scores only, nothing from the PDFs).
Rules: `backend/app/evals/checker_metrics.py`, tested in `tests/test_checker_metrics.py`.
