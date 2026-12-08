"""Build window-truncated cascade graphs from the canonical PHEME SQLite database.

Normalized degree centrality saturates at 1.0 for stars; prefer `in_degree` and
`out_degree` (raw window-graph counts) as model features.
"""

import argparse
import csv
import json
import logging
import pickle
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import networkx as nx


GRAPH_ATTRIBUTES = [
    "thread_id",
    "event",
    "is_rumour",
    "veracity",
    "window_minutes",
    "n_nodes_in_window",
    "n_unknown_time_nodes",
    "n_negative_time_nodes",
    "n_replies_in_window",
    "n_replies_after_window_to_horizon",  # future information; target components only, never model features
    "n_replies_total",  # future information; target components only, never model features
]

REPO_ROOT = Path(__file__).resolve().parents[2]

CASCADE_QUERY_BASE = """
SELECT
    th.thread_id,
    th.event,
    th.is_rumour,
    th.veracity,
    source.user_id AS source_user_id,
    source.created_ms AS source_created_ms,
    i.id AS interaction_id,
    i.parent_id,
    i.child_id,
    i.interaction_type,
    i.depth,
    i.created_ms AS interaction_created_ms,
    parent.user_id AS parent_user_id,
    parent.created_ms AS parent_created_ms,
    child.tweet_id AS child_tweet_id,
    child.user_id AS child_user_id,
    child.created_ms AS child_created_ms
FROM threads th
LEFT JOIN tweets source
    ON source.thread_id = th.thread_id AND source.tweet_id = th.thread_id
LEFT JOIN interactions i ON i.thread_id = th.thread_id
LEFT JOIN tweets child
    ON child.thread_id = i.thread_id AND child.tweet_id = i.child_id
LEFT JOIN tweets parent
    ON parent.thread_id = i.thread_id AND parent.tweet_id = i.parent_id
"""
CASCADE_QUERY_ORDER = "ORDER BY th.event, th.thread_id, i.depth, i.created_ms, i.child_id"



def load_detection_scores(path: Optional[Path]) -> Dict[str, Dict[str, Any]]:
    """Load optional risk scores and labels keyed by string post ID."""
    if path is None:
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict) and "post_id" not in payload:
        records = []
        for post_id, value in payload.items():
            if isinstance(value, dict):
                records.append(dict(value, post_id=str(post_id)))
            else:
                records.append({"post_id": str(post_id), "risk_score": value})
    elif isinstance(payload, dict):
        records = [payload]
    elif isinstance(payload, list):
        records = payload
    else:
        raise ValueError("detection JSON must contain a record or a list of records")

    scores: Dict[str, Dict[str, Any]] = {}
    for record in records:
        if not isinstance(record, dict) or record.get("post_id") is None:
            continue
        scores[str(record["post_id"])] = {
            "risk_score": record.get("risk_score"),
            "label": record.get("label"),
        }
    return scores


def _integer(value: Any) -> int:
    """Convert a SQLite value to an integer, treating null as unknown zero."""
    return int(value) if value is not None else 0


def _relative_seconds(source_ms: Optional[int], tweet_ms: Optional[int]) -> Optional[float]:
    """Return relative seconds, or None when either timestamp is unknown."""
    if source_ms == 0 or tweet_ms == 0:
        return None
    if source_ms is None or tweet_ms is None:
        return None
    return (tweet_ms - source_ms) / 1000.0


def _node_attributes(
    tweet_id: str,
    depth: int,
    relative_seconds: Optional[float],
    user_id: Optional[str],
    interaction_type: Optional[str],
    detection_scores: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Create the permitted per-tweet node attributes."""
    detection = detection_scores.get(tweet_id, {})
    return {
        "tweet_id": tweet_id,
        "depth": depth,
        "t_rel_seconds": relative_seconds,
        "user_id": str(user_id) if user_id is not None else None,
        "interaction_type": interaction_type,
        "risk_score": detection.get("risk_score"),
        "label": detection.get("label"),
    }


def _build_thread_graph(
    rows: List[sqlite3.Row],
    window_minutes: Optional[int],
    horizon_hours: float,
    detection_scores: Dict[str, Dict[str, Any]],
) -> Tuple[nx.DiGraph, int, bool, int, int]:
    """Build one cascade graph, truncating it before calculating centralities."""
    first_row = rows[0]
    thread_id = str(first_row["thread_id"])
    source_ms = _integer(first_row["source_created_ms"])
    node_data: Dict[str, Dict[str, Any]] = {
        thread_id: _node_attributes(
            thread_id,
            0,
            0.0,
            first_row["source_user_id"],
            None,
            detection_scores,
        )
    }
    edge_data: List[tuple] = []
    total_replies = 0
    after_window_to_horizon = 0
    window_seconds = window_minutes * 60 if window_minutes is not None else None
    horizon_seconds = horizon_hours * 3600

    for row in rows:
        if row["interaction_id"] is None:
            continue
        total_replies += 1
        parent_id = str(row["parent_id"])
        child_id = str(row["child_id"])
        if row["child_tweet_id"] is not None:
            child_ms = _integer(row["child_created_ms"])
        else:
            child_ms = _integer(row["interaction_created_ms"])
        child_relative = _relative_seconds(source_ms, child_ms)
        depth = _integer(row["depth"])
        node_data[child_id] = _node_attributes(
            child_id,
            depth,
            child_relative,
            row["child_user_id"],
            row["interaction_type"],
            detection_scores,
        )

        if parent_id == thread_id:
            parent_relative = 0.0
            parent_depth = 0
        elif parent_id in node_data:
            parent_relative = node_data[parent_id]["t_rel_seconds"]
            parent_depth = max(0, depth - 1)
        else:
            parent_ms = _integer(row["parent_created_ms"])
            parent_relative = _relative_seconds(source_ms, parent_ms)
            parent_depth = max(0, depth - 1)
            node_data[parent_id] = _node_attributes(
                parent_id,
                parent_depth,
                parent_relative,
                row["parent_user_id"],
                None,
                detection_scores,
            )

        edge_data.append((parent_id, child_id, row["interaction_type"]))
        if (
            window_seconds is not None
            and child_relative is not None
            and child_relative > window_seconds
            and child_relative <= horizon_seconds
        ):
            after_window_to_horizon += 1

    unknown_time_node_ids = {
        tweet_id
        for tweet_id, attributes in node_data.items()
        if tweet_id != thread_id and attributes["t_rel_seconds"] is None
    }
    negative_time_node_ids = {
        tweet_id
        for tweet_id, attributes in node_data.items()
        if attributes["t_rel_seconds"] is not None and attributes["t_rel_seconds"] < 0
    }
    if negative_time_node_ids:
        logging.warning(
            "Thread %s has %s nodes with negative relative time",
            thread_id,
            len(negative_time_node_ids),
        )
    source_time_unknown = source_ms == 0
    if source_time_unknown:
        logging.warning(
            "Thread %s has unknown source timestamp; building source-only graph",
            thread_id,
        )

    def _time_kept(attributes: Dict[str, Any]) -> bool:
        if window_seconds is None:
            return True
        relative_seconds = attributes["t_rel_seconds"]
        return relative_seconds is not None and relative_seconds <= window_seconds

    kept_ids = {thread_id}
    graph = nx.DiGraph()
    graph.add_node(thread_id, **node_data[thread_id])

    dropped_parent_edges = 0
    if not source_time_unknown:
        for parent_id, child_id, interaction_type in edge_data:
            child_attributes = node_data.get(child_id)
            if child_attributes is None or not _time_kept(child_attributes):
                continue
            if parent_id not in kept_ids:
                dropped_parent_edges += 1
                continue
            kept_ids.add(child_id)
            graph.add_node(child_id, **child_attributes)
            graph.add_edge(parent_id, child_id, interaction_type=interaction_type)

    if dropped_parent_edges:
        logging.info(
            "Thread %s: dropped %s edges because the parent is outside the window",
            thread_id,
            dropped_parent_edges,
        )
    if not nx.is_weakly_connected(graph):
        logging.error("Thread %s: window graph is not weakly connected", thread_id)

    degree = nx.degree_centrality(graph)
    betweenness = nx.betweenness_centrality(graph)
    pagerank = nx.pagerank(graph)
    for tweet_id in graph.nodes:
        degree_centrality = 0.0 if graph.number_of_nodes() == 1 else degree[tweet_id]
        graph.nodes[tweet_id]["degree_centrality"] = degree_centrality
        graph.nodes[tweet_id]["betweenness_centrality"] = betweenness[tweet_id]
        graph.nodes[tweet_id]["pagerank"] = pagerank[tweet_id]
        graph.nodes[tweet_id]["in_degree"] = graph.in_degree(tweet_id)
        graph.nodes[tweet_id]["out_degree"] = graph.out_degree(tweet_id)

    graph.graph.update({
        "thread_id": thread_id,
        "event": first_row["event"],
        "is_rumour": first_row["is_rumour"],
        "veracity": first_row["veracity"],
        "window_minutes": window_minutes,
        "n_nodes_in_window": graph.number_of_nodes(),
        "n_unknown_time_nodes": len(unknown_time_node_ids),
        "n_negative_time_nodes": len(negative_time_node_ids),
        "n_replies_in_window": graph.number_of_edges(),
        "n_replies_after_window_to_horizon": after_window_to_horizon,
        "n_replies_total": total_replies,
    })
    return graph, dropped_parent_edges, source_time_unknown, len(unknown_time_node_ids), len(negative_time_node_ids)


def build_cascades(
    db_path: Path,
    out_dir: Path,
    window_minutes: Optional[int] = 60,
    horizon_hours: float = 24,
    detection_json: Optional[Path] = None,
    events: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    """Write one pickle per event and a manifest row for every selected thread."""
    detection_scores = load_detection_scores(detection_json)
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    parameters: List[str] = []
    query = CASCADE_QUERY_BASE
    if events:
        placeholders = ",".join("?" for _ in events)
        query += "WHERE th.event IN ({})\n".format(placeholders)
        parameters.extend(str(event) for event in events)
    query += CASCADE_QUERY_ORDER
    groups: Dict[str, List[sqlite3.Row]] = defaultdict(list)
    for row in connection.execute(query, parameters):
        groups[str(row["thread_id"])].append(row)
    if events and not groups:
        distinct_events = [
            str(row["event"])
            for row in connection.execute("SELECT DISTINCT event FROM threads ORDER BY event")
        ]
        logging.error(
            "No threads matched events %s. Available events: %s",
            [str(event) for event in events],
            distinct_events,
        )
        connection.close()
        out_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = out_dir / "manifest.csv"
        with manifest_path.open("w", newline="", encoding="utf-8") as output_file:
            writer = csv.DictWriter(output_file, fieldnames=GRAPH_ATTRIBUTES)
            writer.writeheader()
        return []
    connection.close()

    out_dir.mkdir(parents=True, exist_ok=True)
    graphs_by_event: Dict[str, Dict[str, nx.DiGraph]] = defaultdict(dict)
    manifest: List[Dict[str, Any]] = []
    total_dropped_parent_edges = 0
    threads_with_unknown_source_time = 0
    nodes_with_unknown_time = 0
    nodes_with_negative_time = 0
    for thread_id, rows in groups.items():
        (
            graph,
            dropped_parent_edges,
            source_time_unknown,
            unknown_time_nodes,
            negative_time_nodes,
        ) = _build_thread_graph(
            rows, window_minutes, horizon_hours, detection_scores
        )
        total_dropped_parent_edges += dropped_parent_edges
        threads_with_unknown_source_time += source_time_unknown
        nodes_with_unknown_time += unknown_time_nodes
        nodes_with_negative_time += negative_time_nodes
        event = str(graph.graph["event"])
        graphs_by_event[event][thread_id] = graph
        manifest.append({key: graph.graph[key] for key in GRAPH_ATTRIBUTES})

    for event, event_graphs in graphs_by_event.items():
        with (out_dir / (event + ".pkl")).open("wb") as output_file:
            pickle.dump(event_graphs, output_file, protocol=pickle.HIGHEST_PROTOCOL)

    manifest_path = out_dir / "manifest.csv"
    with manifest_path.open("w", newline="", encoding="utf-8") as output_file:
        writer = csv.DictWriter(output_file, fieldnames=GRAPH_ATTRIBUTES)
        writer.writeheader()
        writer.writerows(manifest)
    logging.info(
        "Dropped %s edges because the parent is outside the window",
        total_dropped_parent_edges,
    )
    logging.info(
        "Unknown timestamps: %s threads with unknown source time; %s nodes with unknown time",
        threads_with_unknown_source_time,
        nodes_with_unknown_time,
    )
    logging.info("Nodes with negative relative time: %s", nodes_with_negative_time)
    return manifest


def parse_window_minutes(value: str) -> Optional[int]:
    """Parse an integer window or the diagnostic-only value 'none'."""
    if value.lower() == "none":
        return None
    try:
        minutes = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            "window minutes must be an integer or 'none'"
        ) from error
    if minutes < 0:
        raise argparse.ArgumentTypeError("window minutes must be non-negative")
    return minutes


def main() -> None:
    """Parse command-line options and build cascade graphs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db-path",
        type=Path,
        default=REPO_ROOT / "data/processed/pheme.db",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=REPO_ROOT / "outputs/graphs",
    )
    parser.add_argument(
        "--window-minutes",
        type=parse_window_minutes,
        default=60,
        help="Reply window in minutes; 'none' keeps full cascades for diagnostics only",
    )
    parser.add_argument("--horizon-hours", type=float, default=24)
    parser.add_argument("--detection-json", type=Path, default=None)
    parser.add_argument(
        "--events",
        nargs="*",
        default=None,
        help="Exact event names, for example charliehebdo",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    manifest = build_cascades(
        args.db_path,
        args.out_dir,
        args.window_minutes,
        args.horizon_hours,
        args.detection_json,
        args.events,
    )
    logging.info("Wrote graphs for %s threads", len(manifest))


if __name__ == "__main__":
    main()