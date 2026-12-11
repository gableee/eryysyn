"""Plot recorded retrieval experiments. Run from the repository root with .venv/bin/python."""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "backend/evals/results"
OUT = ROOT / "docs/experiments/img/retrieval-history-2026-12-11.png"


def summary(name: str) -> dict:
    return json.loads((RESULTS / name).read_text())["summary"]


def main() -> None:
    fresh5 = summary("2026-12-10_103249_qwen3.5-9b.json")
    fresh6 = summary("2026-12-10_103359_qwen3.5-9b.json")
    golden5 = summary("2026-12-10_111530_qwen3.5-9b.json")
    golden6 = summary("2026-12-10_112326_qwen3.5-9b.json")
    held5 = summary("2026-12-10_112455_qwen3.5-9b.json")
    held6 = summary("2026-12-10_120413_qwen3.5-9b.json")

    fig, axes = plt.subplots(1, 3, figsize=(14, 5.5), layout="constrained")
    fig.suptitle("Retrieval experiments: recorded results", fontsize=16, fontweight="bold")
    colors = ("#2675a7", "#e18832")

    ax = axes[0]
    values = [fresh5["hit_at_k"] * 100, fresh6["hit_at_k"] * 100]
    bars = ax.bar([0, 1], values, color=colors, width=0.55)
    ax.bar_label(bars, labels=[f"{fresh5['hits']}/8\n{values[0]:.1f}%", f"{fresh6['hits']}/8\n{values[1]:.1f}%"], padding=4)
    ax.set_xticks([0, 1], ["k=5", "k=6"])
    ax.set(title="Both source pages found\n8 cross-document questions", ylabel="Questions with a hit (%)", ylim=(0, 110))
    ax.text(0.5, -0.20, "Measured 2026-12-10", transform=ax.transAxes, ha="center")

    ax = axes[1]
    groups = np.arange(2)
    for offset, label, data, color in [(-0.18, "k=5", [golden5, held5], colors[0]), (0.18, "k=6", [golden6, held6], colors[1])]:
        vals = [d["precision_at_k"] * 100 for d in data]
        bars = ax.bar(groups + offset, vals, width=0.36, label=label, color=color)
        ax.bar_label(bars, labels=[f"{v:.1f}%" for v in vals], padding=3, fontsize=9)
    ax.set_xticks(groups, ["Golden ethics\n25 questions", "Held-out\n21 questions"])
    ax.set(title="Expected-page precision\n(top-k chunks)", ylabel="Average precision (%)", ylim=(0, 55))
    ax.legend(frameon=False)
    ax.text(0.5, -0.20, "Measured 2026-12-10", transform=ax.transAxes, ha="center")

    ax = axes[2]
    bars = ax.bar([0, 1], [39.4, 40.0], color=colors, width=0.55)
    ax.bar_label(bars, labels=["39.4%", "40.0%"], padding=4)
    ax.set_xticks([0, 1], ["Keep chunks", "Drop <50 tokens"])
    ax.set(title="Tiny-chunk experiment\n32 answerable ethics questions", ylabel="Precision@5 (%)", ylim=(0, 55))
    ax.text(0.5, -0.20, "Recorded 2026-11-21; rounded values", transform=ax.transAxes, ha="center")

    for ax in axes:
        ax.spines[["top", "right"]].set_visible(False)
        ax.grid(axis="y", alpha=0.2)
        ax.set_axisbelow(True)
    fig.savefig(OUT, dpi=160, bbox_inches="tight")
    print(OUT)


if __name__ == "__main__":
    main()
