"""Select a reproducible, biased PHEME test sample from pheme.db.

WARNING: This is a biased test sample, not a sample for reporting metrics.
"""

import argparse
import json
import random
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


ThreadRecord = Dict[str, Any]
THREADS_PER_EVENT = 10
RANDOM_SEED = 42


def load_threads(db_path: Path) -> Dict[str, List[ThreadRecord]]:
    """Load thread labels and cascade sizes from the canonical database."""
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        """
        SELECT
            th.thread_id,
            th.event,
            th.is_rumour,
            th.veracity,
            COUNT(DISTINCT i.child_id) AS n_replies
        FROM threads th
        LEFT JOIN interactions i ON i.thread_id = th.thread_id
        GROUP BY th.thread_id, th.event, th.is_rumour, th.veracity
        ORDER BY th.event, th.thread_id
        """
    ).fetchall()
    connection.close()

    threads: Dict[str, List[ThreadRecord]] = defaultdict(list)
    for row in rows:
        threads[str(row["event"])].append({
            "thread_id": str(row["thread_id"]),
            "is_rumour": str(row["is_rumour"]),
            "veracity": row["veracity"],
            "n_replies": int(row["n_replies"]),
        })
    return dict(threads)


def priority_threads(
    records: List[ThreadRecord],
) -> Tuple[List[str], List[str], List[str]]:
    """Return source-only, largest, and protected priority thread IDs."""
    source_only = [record["thread_id"] for record in records if record["n_replies"] == 0]
    largest_records = sorted(
        records,
        key=lambda record: (-record["n_replies"], record["thread_id"]),
    )[:2]
    largest = [record["thread_id"] for record in largest_records]
    priority = []
    for thread_id in source_only[:2] + largest:
        if thread_id not in priority:
            priority.append(thread_id)
    return source_only, largest, priority


def balance_labels(
    records: List[ThreadRecord],
    selected: List[str],
    priority: List[str],
    rng: random.Random,
) -> List[str]:
    """Ensure each available rumour class is represented when possible."""
    labels = sorted({record["is_rumour"] for record in records})
    record_labels = {record["thread_id"]: record["is_rumour"] for record in records}
    for label in labels:
        if any(record_labels[thread_id] == label for thread_id in selected):
            continue
        alternatives = [
            record["thread_id"] for record in records
            if record["is_rumour"] == label and record["thread_id"] not in selected
        ]
        if not alternatives:
            continue
        replacement = rng.choice(alternatives)
        replaceable = [
            index for index, thread_id in enumerate(selected)
            if thread_id not in priority and record_labels[thread_id] != label
        ]
        if replaceable:
            selected[replaceable[-1]] = replacement
        elif len(selected) < THREADS_PER_EVENT:
            selected.append(replacement)
    return selected


def select_threads(
    records: List[ThreadRecord],
    rng: random.Random,
) -> Tuple[List[str], List[str]]:
    """Choose up to ten threads, prioritizing source-only and largest cascades."""
    source_only, largest, priority = priority_threads(records)
    selected = list(priority)
    remaining = [
        record["thread_id"] for record in records
        if record["thread_id"] not in selected
    ]
    rng.shuffle(remaining)
    selected.extend(remaining[: max(0, THREADS_PER_EVENT - len(selected))])
    balance_labels(records, selected, priority, rng)

    shortfalls = []
    if len(source_only) < 2:
        shortfalls.append("source-only={}<2".format(len(source_only)))
    if len(largest) < 2:
        shortfalls.append("largest={}<2".format(len(largest)))
    labels = sorted({record["is_rumour"] for record in records})
    selected_labels = {record["is_rumour"] for record in records if record["thread_id"] in selected}
    if len(labels) == 1:
        shortfalls.append("only-label={}".format(labels[0]))
    for label in labels:
        if label not in selected_labels:
            shortfalls.append("missing-label={}".format(label))
    return selected[:THREADS_PER_EVENT], shortfalls


def build_sample(db_path: Path, output_path: Path) -> Dict[str, Any]:
    """Select ten threads per event and write the sample JSON file."""
    threads_by_event = load_threads(db_path)
    rng = random.Random(RANDOM_SEED)
    output: Dict[str, Any] = {
        "seed": RANDOM_SEED,
        "threads_per_event": THREADS_PER_EVENT,
        "events": {},
        "shortfalls": {},
    }
    for event in sorted(threads_by_event):
        selected, shortfalls = select_threads(threads_by_event[event], rng)
        output["events"][event] = selected
        if shortfalls:
            output["shortfalls"][event] = "; ".join(shortfalls)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(output, indent=2), encoding="utf-8")
    return output


def print_summary(
    output: Dict[str, Any],
    threads_by_event: Dict[str, List[ThreadRecord]],
    output_path: Path,
) -> None:
    """Print per-event sample sizes and label counts."""
    for event, thread_ids in output["events"].items():
        records = {record["thread_id"]: record for record in threads_by_event[event]}
        label_counts: Dict[str, int] = defaultdict(int)
        source_only_count = 0
        total_replies = 0
        for thread_id in thread_ids:
            record = records[thread_id]
            label_counts[record["is_rumour"]] += 1
            source_only_count += record["n_replies"] == 0
            total_replies += record["n_replies"]
        print(
            "{}: {} threads, {} source-only, labels={}, replies={}".format(
                event,
                len(thread_ids),
                source_only_count,
                dict(sorted(label_counts.items())),
                total_replies,
            )
        )
    print("Wrote {}".format(output_path))


def main() -> None:
    """Parse options, build the sample, and print a concise summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", type=Path, default=Path("data/processed/pheme.db"))
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("data/samples/sample_threads.json"),
    )
    args = parser.parse_args()
    threads_by_event = load_threads(args.db_path)
    output = build_sample(args.db_path, args.out)
    print_summary(output, threads_by_event, args.out)


if __name__ == "__main__":
    main()
