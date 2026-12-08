"""Summarize cascade manifest statistics for window-selection diagnostics."""

from __future__ import annotations

import argparse
import csv
import math
from pathlib import Path
from statistics import mean, median
from typing import Dict, Iterable, List, Sequence


REPO_ROOT = Path(__file__).resolve().parents[2]
METRICS = [
    "n_replies_in_window",
    "n_replies_after_window_to_horizon",
    "n_replies_total",
]


def _percentile(values: Sequence[float], fraction: float) -> float:
    """Return a percentile using linear interpolation on sorted values."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return float(ordered[lower])
    weight = position - lower
    return float(ordered[lower] * (1 - weight) + ordered[upper] * weight)


def _summary(rows: Sequence[Dict[str, str]]) -> Dict[str, object]:
    """Compute summary statistics for a group of manifest rows."""
    count = len(rows)
    summary: Dict[str, object] = {"n_threads": count}
    for metric in METRICS:
        values = [float(row[metric]) for row in rows]
        summary[metric] = {
            "mean": mean(values) if values else 0.0,
            "median": median(values) if values else 0.0,
            "p90": _percentile(values, 0.9),
            "max": max(values) if values else 0.0,
        }
    in_window = [float(row["n_replies_in_window"]) for row in rows]
    after_window = [float(row["n_replies_after_window_to_horizon"]) for row in rows]
    summary["share_zero_in_window"] = (
        sum(value == 0 for value in in_window) / count if count else 0.0
    )
    summary["share_zero_after_window_to_horizon"] = (
        sum(value == 0 for value in after_window) / count if count else 0.0
    )
    return summary


def _format_metric(stats: Dict[str, float]) -> str:
    return (
        f"mean={stats['mean']:.2f} median={stats['median']:.2f} "
        f"p90={stats['p90']:.2f} max={int(stats['max']) if stats['max'].is_integer() else stats['max']}"
    )


def _print_group(name: str, rows: Sequence[Dict[str, str]]) -> None:
    summary = _summary(rows)
    print(f"[{name}] n_threads={summary['n_threads']}")
    for metric in METRICS:
        print(f"  {metric}: {_format_metric(summary[metric])}")
    print(f"  share_zero_in_window: {summary['share_zero_in_window']:.4f}")
    print(
        "  share_zero_after_window_to_horizon: "
        f"{summary['share_zero_after_window_to_horizon']:.4f}"
    )


def summarize_manifest(manifest_path: Path) -> None:
    """Print overall and per-event statistics for a manifest CSV."""
    with manifest_path.open(newline="", encoding="utf-8") as manifest_file:
        rows = list(csv.DictReader(manifest_file))

    print(f"Manifest: {manifest_path}")
    _print_group("overall", rows)

    events: Dict[str, List[Dict[str, str]]] = {}
    for row in rows:
        events.setdefault(row["event"], []).append(row)
    for event in sorted(events):
        _print_group(f"event={event}", events[event])


def main() -> None:
    """Parse arguments and print manifest summaries."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "manifest",
        type=Path,
        nargs="?",
        default=REPO_ROOT / "outputs/graphs/manifest.csv",
        help="Path to a manifest.csv file",
    )
    args = parser.parse_args()
    summarize_manifest(args.manifest)


if __name__ == "__main__":
    main()
