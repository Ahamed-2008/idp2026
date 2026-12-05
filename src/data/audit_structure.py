"""Audit structure.json tweet IDs against the interactions stored in pheme.db."""

import argparse
import csv
import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Set, Tuple


def load_structure(path: Path) -> Dict[str, Any]:
    """Load a thread's structure, returning an empty mapping for invalid input."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def known_tweet_ids(thread_dir: Path, thread_id: str) -> Set[str]:
    """Collect tweet IDs represented by the source and reaction JSON files."""
    tweet_ids = {thread_id}
    for folder_name in ("source-tweets", "source-tweet", "reactions"):
        folder = thread_dir / folder_name
        if folder.is_dir():
            tweet_ids.update(
                path.stem for path in folder.glob("*.json")
                if not path.name.startswith("._")
            )
    return tweet_ids


def key_tweet_ids(key: str, known_ids: Set[str]) -> List[str]:
    """Resolve normal keys directly and split malformed keys by known IDs."""
    if key.isdigit():
        return [key]
    return [token for token in re.findall(r"\d+", key) if token in known_ids]


def collect_ids_and_occurrences(
    tree: Any,
    known_ids: Set[str],
) -> Tuple[Set[str], Counter, Set[str], Set[str]]:
    """Collect tweet IDs, repeated occurrences, and malformed structure keys."""
    occurrences: Counter = Counter()
    joined_keys: Set[str] = set()
    invalid_keys: Set[str] = set()

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        for raw_key, children in node.items():
            key = str(raw_key)
            tweet_ids = key_tweet_ids(key, known_ids)
            if not tweet_ids:
                invalid_keys.add(key)
            elif len(tweet_ids) > 1 or key not in tweet_ids:
                joined_keys.add(key)
            for tweet_id in tweet_ids:
                occurrences[tweet_id] += 1
            walk(children)

    walk(tree)
    return set(occurrences), occurrences, joined_keys, invalid_keys


def selected_root(structure: Dict[str, Any], thread_id: str) -> str:
    """Reproduce the root-selection behavior in the current loader."""
    if thread_id in structure:
        return thread_id
    if len(structure) == 1:
        return next(iter(structure))
    keys_with_children = [
        key for key, value in structure.items()
        if isinstance(value, dict) and value
    ]
    return keys_with_children[0] if keys_with_children else next(iter(structure), thread_id)


def ids_under(node: Any, known_ids: Set[str]) -> Set[str]:
    """Return all keys below a node, including its immediate keys."""
    found, _, _, _ = collect_ids_and_occurrences(node, known_ids)
    return found


def current_loader_ids(
    structure: Dict[str, Any],
    thread_id: str,
    known_ids: Set[str],
) -> Set[str]:
    """Return child IDs emitted by the current loader's selected root."""
    root = selected_root(structure, thread_id)
    children = structure.get(root)
    return ids_under(children, known_ids)


def classify_missing(
    tweet_id: str,
    structure: Dict[str, Any],
    thread_id: str,
    db_thread_exists: bool,
    known_ids: Set[str],
    joined_ids: Set[str],
) -> str:
    """Attribute a missing ID to the nearest observable cause."""
    if not db_thread_exists:
        return "thread_not_in_db"
    chosen = selected_root(structure, thread_id)
    if len(structure) > 1:
        for root, children in structure.items():
            root_ids = set(key_tweet_ids(str(root), known_ids))
            if root != chosen and tweet_id in (root_ids | ids_under(children, known_ids)):
                suffix = "without_source_key" if thread_id not in structure else "with_source_key"
                return "multi_root_{}".format(suffix)
    if tweet_id in joined_ids:
        return "joined_id_key"
    if tweet_id == selected_root(structure, thread_id) and tweet_id != thread_id:
        return "non_source_root_not_emitted"
    emitted = current_loader_ids(structure, thread_id, known_ids)
    if tweet_id not in emitted:
        return "not_in_selected_tree"
    return "other_loader_or_insert_loss"


def audit(
    data_root: Path,
    db_path: Path,
    output_path: Path,
) -> List[Dict[str, Any]]:
    """Write one comparison row per thread folder and return those rows."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    stored_by_thread: Dict[str, Set[str]] = defaultdict(set)
    for row in conn.execute("SELECT thread_id, child_id FROM interactions"):
        stored_by_thread[str(row["thread_id"])].add(str(row["child_id"]))
    db_threads = {
        str(row[0]) for row in conn.execute("SELECT thread_id FROM threads")
    }

    rows: List[Dict[str, Any]] = []
    for event_dir in sorted(path for path in data_root.iterdir() if path.is_dir()):
        event = event_dir.name.replace("-all-rnr-threads", "")
        for label in ("rumours", "non-rumours"):
            label_dir = event_dir / label
            if not label_dir.is_dir():
                continue
            for thread_dir in sorted(path for path in label_dir.iterdir() if path.is_dir()):
                thread_id = thread_dir.name
                structure = load_structure(thread_dir / "structure.json")
                known_ids = known_tweet_ids(thread_dir, thread_id)
                structure_ids, occurrences, joined_keys, invalid_keys = collect_ids_and_occurrences(
                    structure, known_ids
                )
                expected_ids = structure_ids - {thread_id}
                stored_ids = stored_by_thread.get(thread_id, set())
                missing_ids = expected_ids - stored_ids
                causes = Counter(
                    classify_missing(
                        tweet_id,
                        structure,
                        thread_id,
                        thread_id in db_threads,
                        known_ids,
                        set().union(*(
                            set(key_tweet_ids(key, known_ids)) for key in joined_keys
                        )) if joined_keys else set(),
                    )
                    for tweet_id in missing_ids
                )
                repeated_occurrences = sum(
                    count - 1 for tweet_id, count in occurrences.items()
                    if tweet_id != thread_id and count > 1
                )
                repeated_ids = sum(
                    tweet_id != thread_id and count > 1
                    for tweet_id, count in occurrences.items()
                )
                reaction_ids = {
                    path.stem for path in (thread_dir / "reactions").glob("*.json")
                    if not path.name.startswith("._")
                } if (thread_dir / "reactions").is_dir() else set()
                unrepresented_reactions = reaction_ids - structure_ids
                extra_db_edges = stored_ids - expected_ids
                cause_counts = Counter(causes)
                for cause, count in cause_counts.items():
                    cause_counts[cause] = count
                if unrepresented_reactions:
                    cause_counts["reaction_not_in_structure"] = len(unrepresented_reactions)
                if extra_db_edges:
                    cause_counts["db_edge_not_in_structure"] = len(extra_db_edges)
                if joined_keys:
                    cause_counts["joined_id_keys"] += len(joined_keys)
                if invalid_keys:
                    cause_counts["unresolved_structure_keys"] += len(invalid_keys)
                cause_text = ";".join(
                    "{}:{}".format(cause, count)
                    for cause, count in sorted(cause_counts.items())
                ) or "none"
                rows.append({
                    "thread_id": thread_id,
                    "event": event,
                    "n_root_keys": len(structure),
                    "ids_in_structure": len(structure_ids),
                    "edges_in_db": conn.execute(
                        "SELECT COUNT(*) FROM interactions WHERE thread_id = ?",
                        (thread_id,),
                    ).fetchone()[0],
                    "missing": len(missing_ids),
                    "cause": cause_text,
                    "multi_root_missing": causes["multi_root_without_source_key"]
                    + causes["multi_root_with_source_key"],
                    "multi_root_without_source_key": causes["multi_root_without_source_key"],
                    "joined_ids_missing": causes["joined_id_key"],
                    "reaction_not_in_structure": len(unrepresented_reactions),
                    "extra_db_edges": len(extra_db_edges),
                    "repeated_id_occurrences": repeated_occurrences,
                    "repeated_ids": sum(count > 1 for count in occurrences.values()),
                    "joined_keys": len(joined_keys),
                    "invalid_keys": len(invalid_keys),
                })

    conn.close()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "thread_id", "event", "n_root_keys", "ids_in_structure", "edges_in_db",
        "missing", "cause",
    ]
    with output_path.open("w", newline="", encoding="utf-8") as output_file:
        writer = csv.DictWriter(output_file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows({key: row[key] for key in fieldnames} for row in rows)
    return rows


def print_summary(rows: Iterable[Dict[str, Any]]) -> None:
    """Print dataset totals and cause counts for the audit hypotheses."""
    rows = list(rows)
    cause_threads: Counter = Counter()
    cause_ids: Counter = Counter()
    multi_root_threads = 0
    no_source_root_threads = 0
    repeated_threads = 0
    repeated_occurrences = 0
    joined_keys = 0
    joined_id_missing = 0
    unrepresented_reactions = 0
    extra_db_edges = 0
    missing_structural_ids = 0
    for row in rows:
        for cause_count in row["cause"].split(";"):
            if cause_count == "none":
                continue
            cause, count = cause_count.rsplit(":", 1)
            cause_threads[cause] += 1
            cause_ids[cause] += int(count)
        if row["multi_root_missing"]:
            multi_root_threads += 1
        if row["multi_root_without_source_key"]:
            no_source_root_threads += 1
        if row["repeated_id_occurrences"]:
            repeated_threads += 1
            repeated_occurrences += row["repeated_id_occurrences"]
        joined_keys += row["joined_keys"]
        joined_id_missing += row["joined_ids_missing"]
        unrepresented_reactions += row["reaction_not_in_structure"]
        extra_db_edges += row["extra_db_edges"]
        missing_structural_ids += row["missing"]

    print("Audit summary")
    print("Metric                         Threads      IDs / occurrences")
    print("Total audited threads          {:>7}      -".format(len(rows)))
    print("A. Multi-root, no source key    {:>7}      {:>7}".format(
        no_source_root_threads, cause_ids["multi_root_without_source_key"]
    ))
    print("B. Repeated child IDs           {:>7}      {:>7}".format(
        repeated_threads, repeated_occurrences
    ))
    print("   Missing IDs attributed to B  {:>7}      {:>7}".format(
        cause_threads["repeated_child_loss"], cause_ids["repeated_child_loss"]
    ))
    print("C. Other causes")
    print("   Multi-root, source key kept  {:>7}      {:>7}".format(
        cause_threads["multi_root_with_source_key"],
        cause_ids["multi_root_with_source_key"],
    ))
    print("   Joined-ID keys               {:>7}      {:>7}".format(
        sum(row["joined_keys"] > 0 for row in rows), joined_keys
    ))
    print("   Joined-ID children missing   {:>7}      {:>7}".format(
        sum(row["joined_ids_missing"] > 0 for row in rows), joined_id_missing
    ))
    print("   Reaction IDs not in structure {:>7}      {:>7}".format(
        sum(row["reaction_not_in_structure"] > 0 for row in rows), unrepresented_reactions
    ))
    print("   Extra database edges         {:>7}      {:>7}".format(
        sum(row["extra_db_edges"] > 0 for row in rows), extra_db_edges
    ))
    print("   Other missing structure IDs  {:>7}      {:>7}".format(
        cause_threads["not_in_selected_tree"] + cause_threads["non_source_root_not_emitted"]
        + cause_threads["other_loader_or_insert_loss"],
        cause_ids["not_in_selected_tree"] + cause_ids["non_source_root_not_emitted"]
        + cause_ids["other_loader_or_insert_loss"],
    ))
    for cause in sorted(cause_threads):
        if cause in (
            "multi_root_truncation", "multi_root_with_source_key",
            "multi_root_without_source_key", "repeated_child_loss", "joined_id_key",
            "not_in_selected_tree", "non_source_root_not_emitted",
            "other_loader_or_insert_loss",
        ):
            continue
        print("   {:<30} {:>7}      {:>7}".format(
            cause, cause_threads[cause], cause_ids[cause]
        ))
    print("   Structure IDs missing from DB{:>7}      {:>7}".format(
        sum(row["missing"] > 0 for row in rows), missing_structural_ids
    ))
    print("   Reaction tweets - DB edges   {:>7}      {:>7}".format(
        1, sum(row["reaction_not_in_structure"] for row in rows)
        + missing_structural_ids - extra_db_edges,
    ))


def main() -> None:
    """Parse command-line paths and run the read-only audit."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-root",
        type=Path,
        default=Path("data/raw/all-rnr-annotated-threads"),
    )
    parser.add_argument("--db-path", type=Path, default=Path("data/processed/pheme.db"))
    parser.add_argument("--out", type=Path, default=Path("outputs/audit/edge_gap.csv"))
    args = parser.parse_args()
    rows = audit(args.data_root, args.db_path, args.out)
    print_summary(rows)
    print("Wrote {}".format(args.out))


if __name__ == "__main__":
    main()