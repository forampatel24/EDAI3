"""Paper-ready figures for the CGGS evaluation payloads.

Pure rendering: takes the ``{meta, summary, rows}`` payload(s) the runner
writes and emits PNG (300 dpi) + SVG figures plus a ``figures.json`` index.
matplotlib is imported lazily so the rest of the eval package stays usable
without it, and the Agg backend is forced so headless runs never need a display.
"""

from __future__ import annotations

import json
from pathlib import Path
from statistics import mean, median
from typing import Any, Callable, Optional, Sequence

from .cgss import DEFAULT_WEIGHTS

DIM_LABELS = {
    "cgss_es": "Evidence Support",
    "cgss_ca": "Curriculum Alignment",
    "cgss_cc": "Citation Coverage",
    "cgss_sc": "Scope Compliance",
}
# established metrics used for the correlation figure
METRIC_COLUMNS = ("groundedness", "hallucination_rate", "correctness", "p_at_5", "latency_s")


def _mean(values: Sequence[Optional[float]]) -> Optional[float]:
    vals = [float(v) for v in values if v is not None]
    return mean(vals) if vals else None


def _eligible(rows: Sequence[dict]) -> list[dict]:
    return [r for r in rows if r.get("cgss_eligible")]


def _render(
    plt, out_dir: Path, name: str, draw: Callable[[Any], None], dpi: int, title: str, caption: str
) -> Optional[dict]:
    """Draw one figure on a single axes, save PNG+SVG, return its index entry."""
    try:
        fig, ax = plt.subplots(figsize=(7.0, 4.5))
        draw(ax)
        fig.tight_layout()
        base = out_dir / name
        fig.savefig(base.with_suffix(".png"), dpi=dpi, bbox_inches="tight")
        fig.savefig(base.with_suffix(".svg"), bbox_inches="tight")
        plt.close(fig)
        return {"title": title, "caption": caption, "path": str(base.with_suffix(".png"))}
    except Exception as exc:  # noqa: BLE001 - one bad figure must not kill the run
        print(f"[cgss] figure {name} skipped: {exc}")
        return None


def make_all_figures(
    payloads: Sequence[dict], out_dir: Path, *, dpi: int = 300
) -> list[dict]:
    """Render the CGGS figure set from one or more payloads. Returns index entries."""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception as exc:  # noqa: BLE001 - degrade gracefully, no traceback
        print(f"[cgss] matplotlib unavailable ({exc}); skipping figures.")
        return []

    import numpy as np

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict] = []
    for payload in payloads:
        difficulty = (payload.get("meta") or {}).get("difficulty")
        for row in payload.get("rows") or []:
            merged = dict(row)
            merged.setdefault("_difficulty", difficulty)
            rows.append(merged)
    meta = (payloads[0].get("meta") if payloads else {}) or {}
    summary = (payloads[0].get("summary") if payloads else {}) or {}
    eligible = _eligible(rows)
    entries: list[dict] = []

    # fig1 — dimension means (+ overall CGGS)
    def draw1(ax):
        names, means, errs = [], [], []
        for key, label in DIM_LABELS.items():
            vals = [r.get(key) for r in eligible if r.get(key) is not None]
            names.append(label.replace(" ", "\n"))
            means.append(_mean(vals) or 0.0)
            errs.append(float(np.std(vals)) if len(vals) > 1 else 0.0)
        bars = ax.bar(names, means, yerr=errs, capsize=4, color="#4c72b0", alpha=0.85)
        cgss_mean = _mean([r.get("cgss") for r in eligible])
        if cgss_mean is not None:
            ax.axhline(cgss_mean, color="#c44e52", linestyle="--", linewidth=1.5,
                       label=f"overall CGGS = {cgss_mean:.2f}")
            ax.legend(loc="lower right", fontsize=8)
        ax.set_ylim(0, 1)
        ax.set_ylabel("score (0–1)")
        ax.set_title("CGGS dimensions (mean ± SD)")
        for b, m in zip(bars, means):
            ax.text(b.get_x() + b.get_width() / 2, m + 0.02, f"{m:.2f}",
                    ha="center", va="bottom", fontsize=8)

    entry = _render(plt, out_dir, "fig1_dimension_means", draw1, dpi,
                    "CGGS dimensions",
                    "Mean (error bars = SD) of the four CGGS dimensions over eligible "
                    "generations; dashed line is the combined CGGS. Judge-based proxy.")
    if entry:
        entries.append(entry)

    # fig2 — CGSS distribution
    def draw2(ax):
        vals = [r.get("cgss") for r in eligible if r.get("cgss") is not None]
        ax.hist(vals, bins=min(10, max(3, len(vals))), range=(0, 1),
                color="#55a868", alpha=0.85, edgecolor="white")
        if vals:
            ax.axvline(mean(vals), color="#c44e52", linestyle="--",
                       label=f"mean = {mean(vals):.2f}")
            ax.axvline(median(vals), color="#8172b3", linestyle=":",
                       label=f"median = {median(vals):.2f}")
            ax.legend(fontsize=8)
        ax.set_xlim(0, 1)
        ax.set_xlabel("CGGS")
        ax.set_ylabel("generations")
        ax.set_title("Distribution of CGGS")

    entry = _render(plt, out_dir, "fig2_cgss_distribution", draw2, dpi,
                    "CGGS distribution",
                    "Histogram of the combined CGGS across eligible generations, with the mean.")
    if entry:
        entries.append(entry)

    # fig3 — per-query weighted contributions
    def draw3(ax):
        labels = [str(r.get("query", r.get("id", "")))[:26] for r in eligible]
        keys = ["cgss_es", "cgss_ca", "cgss_cc", "cgss_sc"]
        bottoms = np.zeros(len(eligible))
        colors = {"cgss_es": "#4c72b0", "cgss_ca": "#55a868",
                  "cgss_cc": "#c44e52", "cgss_sc": "#8172b3"}
        for key in keys:
            contrib = np.array([
                (r.get("cgss_weights", DEFAULT_WEIGHTS).get(key[5:], DEFAULT_WEIGHTS.get(key[5:], 0.0)))
                * (r.get(key) or 0.0)
                for r in eligible
            ])
            ax.barh(labels, contrib, left=bottoms, color=colors[key], label=DIM_LABELS[key])
            bottoms = bottoms + contrib
        ax.set_xlim(0, 1)
        ax.set_xlabel("weighted contribution to CGGS")
        ax.set_title("Per-query CGGS breakdown")
        ax.legend(fontsize=8, loc="lower right")

    entry = _render(plt, out_dir, "fig3_per_query_breakdown", draw3, dpi,
                    "Per-query CGGS breakdown",
                    "Stacked weighted contributions of each dimension to the CGGS per query.")
    if entry:
        entries.append(entry)

    # fig4 — Spearman correlation heatmap (CGGS dims vs established metrics)
    def draw4(ax):
        from scipy.stats import spearmanr

        row_keys = ["cgss", "cgss_es", "cgss_ca", "cgss_cc", "cgss_sc"]
        col_keys = [m for m in METRIC_COLUMNS]
        matrix = np.full((len(row_keys), len(col_keys)), np.nan)
        for i, rk in enumerate(row_keys):
            for j, ck in enumerate(col_keys):
                pairs = [(r.get(rk), r.get(ck)) for r in rows
                         if r.get(rk) is not None and r.get(ck) is not None]
                if len(pairs) >= 3 and len({p[0] for p in pairs}) > 1 and len({p[1] for p in pairs}) > 1:
                    rho = spearmanr([p[0] for p in pairs], [p[1] for p in pairs]).correlation
                    matrix[i, j] = rho
        im = ax.imshow(matrix, cmap="RdBu_r", vmin=-1, vmax=1, aspect="auto")
        ax.set_xticks(range(len(col_keys)), col_keys, rotation=30, ha="right", fontsize=8)
        ax.set_yticks(range(len(row_keys)), row_keys, fontsize=8)
        for i in range(len(row_keys)):
            for j in range(len(col_keys)):
                if not np.isnan(matrix[i, j]):
                    ax.text(j, i, f"{matrix[i, j]:.2f}", ha="center", va="center", fontsize=8)
        ax.set_title("CGGS vs established metrics (Spearman ρ)")
        plt.colorbar(im, ax=ax, fraction=0.046, pad=0.04)

    entry = _render(plt, out_dir, "fig4_metric_correlation", draw4, dpi,
                    "CGGS vs established metrics",
                    "Spearman correlation of CGGS and its dimensions with groundedness, "
                    "hallucination, correctness and Precision@5. CGGS is related but not redundant.")
    if entry:
        entries.append(entry)

    # fig5 — CGGS vs hallucination
    def draw5(ax):
        pairs = [(r.get("cgss"), r.get("hallucination_rate")) for r in eligible
                 if r.get("cgss") is not None and r.get("hallucination_rate") is not None]
        if pairs:
            xs = np.array([p[0] for p in pairs], dtype=float)
            ys = np.array([p[1] for p in pairs], dtype=float)
            ax.scatter(xs, ys, color="#4c72b0", alpha=0.8)
            if len(xs) >= 2 and len(set(xs)) > 1:
                slope, intercept = np.polyfit(xs, ys, 1)
                xline = np.linspace(xs.min(), xs.max(), 50)
                ax.plot(xline, slope * xline + intercept, color="#c44e52", linestyle="--")
        ax.set_xlim(0, 1)
        ax.set_ylim(0, 1)
        ax.set_xlabel("CGGS")
        ax.set_ylabel("hallucination rate")
        ax.set_title("CGGS vs hallucination rate")

    entry = _render(plt, out_dir, "fig5_cgss_vs_hallucination", draw5, dpi,
                    "CGGS vs hallucination rate",
                    "Higher CGGS should track lower hallucination; dashed line is a least-squares fit.")
    if entry:
        entries.append(entry)

    # fig6 — scope / abstention
    def draw6(ax):
        caught = summary.get("out_of_scope_caught", 0)
        total = summary.get("out_of_scope_total", 0)
        false_abs = summary.get("n_false_abstention", 0)
        n_elig = summary.get("n_eligible", len(eligible))
        ax.bar(["out-of-scope\ncaught", "in-scope\nfalse abstain", "eligible\ngenerations"],
               [caught, false_abs, n_elig], color=["#55a868", "#c44e52", "#4c72b0"], alpha=0.85)
        ax.set_ylabel("count")
        ax.set_title(f"Scope & abstention (out-of-scope total = {total})")

    entry = _render(plt, out_dir, "fig6_scope_abstention", draw6, dpi,
                    "Scope & abstention",
                    "Out-of-scope queries correctly abstained vs in-scope false abstentions.")
    if entry:
        entries.append(entry)

    # fig7 — CGGS by difficulty (only with >=2 difficulties across payloads)
    difficulties = sorted({r.get("_difficulty") for r in rows if r.get("_difficulty")})
    if len(difficulties) >= 2:
        def draw7(ax):
            means = []
            errs = []
            for d in difficulties:
                vals = [r.get("cgss") for r in eligible if r.get("_difficulty") == d and r.get("cgss") is not None]
                means.append(_mean(vals) or 0.0)
                errs.append(float(np.std(vals)) if len(vals) > 1 else 0.0)
            ax.bar(difficulties, means, yerr=errs, capsize=4, color="#8172b3", alpha=0.85)
            ax.set_ylim(0, 1)
            ax.set_ylabel("mean CGGS")
            ax.set_title("CGGS by difficulty")

        entry = _render(plt, out_dir, "fig7_difficulty_effect", draw7, dpi,
                        "CGGS by difficulty",
                        "Mean CGGS per difficulty level (rendered only when >1 difficulty is evaluated).")
        if entry:
            entries.append(entry)

    (out_dir / "figures.json").write_text(
        json.dumps({"meta": meta, "figures": entries}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return entries


def cli(argv: Optional[Sequence[str]] = None) -> int:
    """Standalone figure CLI: render from one or more ``cgss_*.json`` payloads.

    Pass ≥2 payloads with different ``meta.difficulty`` to also get fig7.
    """
    import argparse

    parser = argparse.ArgumentParser(description="Render CGGS figures from cgss_*.json payloads.")
    parser.add_argument("payloads", nargs="+", help="One or more cgss_*.json files.")
    parser.add_argument("--out-dir", default="results/figures", help="Where to write figures.")
    parser.add_argument("--dpi", type=int, default=300)
    args = parser.parse_args(argv)

    loaded = [json.loads(Path(p).read_text(encoding="utf-8")) for p in args.payloads]
    entries = make_all_figures(loaded, Path(args.out_dir), dpi=args.dpi)
    print(f"Wrote {len(entries)} figures to {args.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
