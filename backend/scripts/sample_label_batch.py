"""Write the second batch of real claims to hand-label BLIND (no checker score, no current label) to a file OUTSIDE
the repo. Spec: "Owner decision after the first measurement (2026-11-29)".

Batch 2 (one random.Random(SEED), used in this order):
  1. every unlabelled real case of half A;
  2. N_B random unlabelled real cases of half B;
  3. a re-check: every "supported" label of the questions the models scored low (RECHECK_QIDS), plus the same number
     of random other "supported" real labels.
The sheet is shuffled with the same generator, so the re-checks sit between the new ones and are not marked.
Multi-cite sentences show the other cited passages too (a passage that holds only part is "unclear").

The passages come from the PDFs, which are never committed, so the sheet must not land in the repo either.
Only the labels (ids, label, one-line why) go into evals/checker_labels.jsonl.

The selection depends on which cases are labelled already, so it is only reproducible against the same labels.
Batch 2 (118 claims) was drawn against the labels as they were at commit 7d28367, before its own labels were added;
run against today's file it picks fewer (the new labels are no longer "unlabelled"). To redraw batch 2 exactly:
    git show 7d28367:backend/evals/checker_labels.jsonl > /tmp/labels-7d28367.jsonl
    PYTHONPATH=. python scripts/sample_label_batch.py --labels /tmp/labels-7d28367.jsonl /path/outside/the/repo/x.md

Usage (from backend/):
    PYTHONPATH=. python scripts/sample_label_batch.py /path/outside/the/repo/checker-batch2-sheet.md
"""

import argparse
import random
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

from app.evals.checker_cases import LABELS, Case, build_cases, group_of, load_labels   # noqa: E402

SEED = 20261129
N_B = 50
RECHECK_QIDS = ("d2", "p04", "p05")


def select(cases: list[Case], labels: dict[str, tuple[str, str]], seed: int = SEED) -> tuple[list[Case], random.Random]:
    """(the batch: new A, new B, re-checks, in that order; the generator, to shuffle the sheet with)."""
    rng = random.Random(seed)
    real = sorted((c for c in cases if c.kind == "real"), key=lambda c: c.id)
    new_a = [c for c in real if c.id not in labels and c.half == "A"]
    new_b = rng.sample([c for c in real if c.id not in labels and c.half == "B"], N_B)
    supported = [c for c in real if labels.get(c.id, ("",))[0] == "supported"]
    low = [c for c in supported if group_of(c.id) in RECHECK_QIDS]
    other = rng.sample([c for c in supported if group_of(c.id) not in RECHECK_QIDS], len(low))
    return [*new_a, *new_b, *low, *other], rng


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out", type=Path, help="where to write the sheet (must be outside the repo)")
    parser.add_argument("--labels", type=Path, default=LABELS,
                        help="the labels the batch is drawn against (default: the live file; batch 2 used the "
                             "file at commit 7d28367)")
    args = parser.parse_args()
    out = args.out.resolve()
    if out.is_relative_to(REPO):
        print(f"{out} is inside the repo: the sheet quotes the PDFs, write it somewhere else")
        return 1

    cases = build_cases()
    batch, rng = select(cases, load_labels(args.labels))
    rng.shuffle(batch)
    real = {c.id: c for c in cases if c.kind == "real"}

    def others(c: Case) -> list[Case]:
        """The other passages the same sentence cites (same run, question and claim; another n)."""
        stem_qid_k = c.id.rsplit("/", 1)[0]
        return [o for i, o in sorted(real.items()) if i.rsplit("/", 1)[0] == stem_qid_k and i != c.id]

    lines = [f"# Claims to label, batch 2 ({len(batch)})", "",
             '"supported": the passage states it (paraphrase OK). "unsupported": not stated, contradicted, or the '
             'sentence adds an interpretation or link the passage never states. "unclear": genuinely ambiguous '
             '(passage cut off, outside definitions, or a multi-cite where this passage holds only part).', ""]
    for i, c in enumerate(batch, start=1):
        lines += [f"## {i}. {c.id}", "",
                  f"**Previous:** {c.previous or '-'}", "",
                  f"**Claim:** {c.claim}", "",
                  "**Passage:**", "", "```", c.passage, "```", ""]
        for o in others(c):
            lines += [f"*Also cited ({o.id.rsplit('/', 1)[1]}):*", "", "```", o.passage, "```", ""]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines))
    print(f"wrote {len(batch)} claims to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
