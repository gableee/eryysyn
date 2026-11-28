"""Write the real claims to hand-label (40 qwen + 40 bonsai), each with its passage, to a file OUTSIDE the repo.

The passages come from the PDFs, which are never committed, so the sheet must not land in the repo either.
Only the labels (ids, label, one-line why) go into evals/checker_labels.jsonl.

Usage (from backend/):
    PYTHONPATH=. python scripts/sample_checker_cases.py /path/outside/the/repo/checker-sample.md
"""

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

from app.evals.checker_cases import build_cases, label_sample, load_labels, model_of   # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out", type=Path, help="where to write the sheet (must be outside the repo)")
    args = parser.parse_args()
    out = args.out.resolve()
    if out.is_relative_to(REPO):
        print(f"{out} is inside the repo: the sheet quotes the PDFs, write it somewhere else")
        return 1

    labels = load_labels()
    sample = label_sample(build_cases())
    lines = [f"# Claims to label ({len(sample)})", "",
             'Label: "supported" only if the passage states it (paraphrase OK, nothing added); '
             '"unsupported" if it adds or changes a fact; "unclear" otherwise.', ""]
    for i, c in enumerate(sample, start=1):
        label = labels.get(c.id)
        lines += [f"## {i}. {c.id} ({model_of(c.id)})", "",
                  f"**Previous:** {c.previous or '-'}", "",
                  f"**Claim:** {c.claim}", "",
                  "**Passage:**", "", "```", c.passage, "```", "",
                  f"**Label:** {label[0] + ' - ' + label[1] if label else '(not labelled yet)'}", ""]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines))
    print(f"wrote {len(sample)} claims to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
