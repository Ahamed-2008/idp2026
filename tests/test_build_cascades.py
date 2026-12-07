import csv
import pickle
import sqlite3
from pathlib import Path
from typing import Dict, Tuple

import argparse

import pytest

from src.graph.build_cascades import build_cascades, parse_window_minutes


def create_database(path: Path) -> sqlite3.Connection:
    """Create the small subset of the PHEME schema used by graph construction."""
    connection = sqlite3.connect(str(path))
    connection.executescript(
        """
        CREATE TABLE threads (
            thread_id TEXT PRIMARY KEY,
            event TEXT,
            is_rumour TEXT,
            veracity TEXT
        );
        CREATE TABLE tweets (
            thread_id TEXT,
            tweet_id TEXT,
            user_id TEXT,
            created_ms INTEGER,
            followers_count INTEGER,
            retweet_count INTEGER,
            favorite_count INTEGER
        );
        CREATE TABLE interactions (
            id INTEGER PRIMARY KEY,
            thread_id TEXT,
            parent_id TEXT,
            child_id TEXT,
            interaction_type TEXT,
            depth INTEGER,
            created_ms INTEGER
        );
        """
    )
    return connection


def add_thread(
    connection: sqlite3.Connection,
    thread_id: str,
    source_ms: int,
    replies: Tuple[Tuple[str, str, int, int], ...] = (),
) -> None:
    """Insert a source tweet and reply tuples (ID, parent, time, depth)."""
    connection.execute(
        "INSERT INTO threads VALUES (?, ?, ?, ?)",
        (thread_id, "fixture-event", "rumour", "unverified"),
    )
    connection.execute(
        "INSERT INTO tweets VALUES (?, ?, ?, ?, ?, ?, ?)",
        (thread_id, thread_id, "source-user", source_ms, 500, 10, 10),
    )
    for reply_id, parent_id, created_ms, depth in replies:
        connection.execute(
            "INSERT INTO tweets VALUES (?, ?, ?, ?, ?, ?, ?)",
            (thread_id, reply_id, "reply-user", created_ms, 900, 20, 30),
        )
        connection.execute(
            "INSERT INTO interactions VALUES (NULL, ?, ?, ?, ?, ?, ?)",
            (thread_id, parent_id, reply_id, "reply", depth, created_ms),
        )
    connection.commit()


def read_graph(out_dir: Path, thread_id: str) -> Dict[str, object]:
    """Load a thread graph from its event pickle."""
    with (out_dir / "fixture-event.pkl").open("rb") as graph_file:
        return pickle.load(graph_file)[thread_id]


def test_after_window_reply_does_not_change_window_centrality(tmp_path: Path) -> None:
    db_path = tmp_path / "pheme.db"
    connection = create_database(db_path)
    source_ms = 1_000_000
    thread_id = "source-1"
    add_thread(
        connection,
        thread_id,
        source_ms,
        (("reply-1", thread_id, source_ms + 600_000, 1),),
    )
    first_out = tmp_path / "first"
    build_cascades(db_path, first_out, window_minutes=60)
    first_graph = read_graph(first_out, thread_id)
    first_centralities = {
        tweet_id: {
            name: data[name]
            for name in ("degree_centrality", "betweenness_centrality", "pagerank")
        }
        for tweet_id, data in first_graph.nodes(data=True)
    }

    connection.execute(
        "INSERT INTO tweets VALUES (?, ?, ?, ?, ?, ?, ?)",
        (thread_id, "reply-late", "late-user", source_ms + 7_200_000, 1000, 40, 50),
    )
    connection.execute(
        "INSERT INTO interactions VALUES (NULL, ?, ?, ?, ?, ?, ?)",
        (thread_id, thread_id, "reply-late", "reply", 1, source_ms + 7_200_000),
    )
    connection.commit()

    second_out = tmp_path / "second"
    build_cascades(db_path, second_out, window_minutes=60)
    second_graph = read_graph(second_out, thread_id)
    second_centralities = {
        tweet_id: {
            name: data[name]
            for name in ("degree_centrality", "betweenness_centrality", "pagerank")
        }
        for tweet_id, data in second_graph.nodes(data=True)
    }

    assert first_centralities == second_centralities
    assert "reply-late" not in second_graph


def test_zero_reply_thread_produces_source_only_graph(tmp_path: Path) -> None:
    db_path = tmp_path / "pheme.db"
    connection = create_database(db_path)
    add_thread(connection, "source-only", 1_000_000)
    out_dir = tmp_path / "graphs"

    manifest = build_cascades(db_path, out_dir)
    graph = read_graph(out_dir, "source-only")

    assert list(graph.nodes) == ["source-only"]
    assert graph.number_of_edges() == 0
    assert manifest[0]["n_nodes_in_window"] == 1
    assert manifest[0]["n_replies_total"] == 0


def test_manifest_counts_match_database(tmp_path: Path) -> None:
    db_path = tmp_path / "pheme.db"
    connection = create_database(db_path)
    source_ms = 5_000_000
    thread_id = "count-thread"
    replies = (
        ("inside", thread_id, source_ms + 300_000, 1),
        ("within-horizon", thread_id, source_ms + 7_200_000, 1),
        ("outside-horizon", thread_id, source_ms + 108_000_000, 1),
    )
    add_thread(connection, thread_id, source_ms, replies)
    out_dir = tmp_path / "graphs"

    manifest = build_cascades(db_path, out_dir, window_minutes=60, horizon_hours=24)

    assert manifest == [{
        "thread_id": thread_id,
        "event": "fixture-event",
        "is_rumour": "rumour",
        "veracity": "unverified",
        "window_minutes": 60,
        "n_nodes_in_window": 2,
        "n_unknown_time_nodes": 0,
        "n_negative_time_nodes": 0,
        "n_replies_in_window": 1,
        "n_replies_after_window_to_horizon": 1,
        "n_replies_total": 3,
    }]
    with (out_dir / "manifest.csv").open(newline="", encoding="utf-8") as manifest_file:
        csv_rows = list(csv.DictReader(manifest_file))
    assert csv_rows[0]["n_replies_total"] == "3"


def test_unknown_reply_time_is_excluded_and_counted(tmp_path: Path) -> None:
    db_path = tmp_path / "pheme.db"
    connection = create_database(db_path)
    thread_id = "unknown-reply-thread"
    add_thread(connection, thread_id, 1_000_000, (("unknown-reply", thread_id, 0, 1),))
    out_dir = tmp_path / "graphs"

    manifest = build_cascades(db_path, out_dir, window_minutes=60)
    graph = read_graph(out_dir, thread_id)

    assert list(graph.nodes) == [thread_id]
    assert manifest[0]["n_unknown_time_nodes"] == 1

    diagnostic_out = tmp_path / "diagnostic-graphs"
    diagnostic_manifest = build_cascades(db_path, diagnostic_out, window_minutes=None)
    diagnostic_graph = read_graph(diagnostic_out, thread_id)
    assert "unknown-reply" in diagnostic_graph
    assert diagnostic_manifest[0]["n_unknown_time_nodes"] == 1


def test_unknown_source_time_builds_source_only_graph_with_warning(
    tmp_path: Path,
    caplog: object,
) -> None:
    db_path = tmp_path / "pheme.db"
    connection = create_database(db_path)
    thread_id = "unknown-source-thread"
    add_thread(connection, thread_id, 0, (("reply", thread_id, 1_000_000, 1),))
    out_dir = tmp_path / "graphs"

    manifest = build_cascades(db_path, out_dir, window_minutes=60)
    graph = read_graph(out_dir, thread_id)

    assert list(graph.nodes) == [thread_id]
    assert manifest[0]["n_unknown_time_nodes"] == 1
    assert "unknown source timestamp" in caplog.text
    assert thread_id in caplog.text


def test_negative_time_reply_is_counted(tmp_path: Path, caplog: object) -> None:
    db_path = tmp_path / "pheme.db"
    connection = create_database(db_path)
    source_ms = 1_000_000
    thread_id = "negative-time-thread"
    add_thread(
        connection,
        thread_id,
        source_ms,
        (("early-reply", thread_id, source_ms - 60_000, 1),),
    )
    out_dir = tmp_path / "graphs"

    with caplog.at_level("INFO"):
        manifest = build_cascades(db_path, out_dir, window_minutes=60)
    graph = read_graph(out_dir, thread_id)

    assert "early-reply" in graph.nodes
    assert manifest[0]["n_negative_time_nodes"] == 1
    assert "negative relative time" in caplog.text.lower()


def test_parse_window_minutes_rejects_non_integer() -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        parse_window_minutes("abc")


def test_unknown_event_returns_empty_manifest(tmp_path: Path, caplog: object) -> None:
    db_path = tmp_path / "pheme.db"
    connection = create_database(db_path)
    add_thread(connection, "source-only", 1_000_000)
    out_dir = tmp_path / "graphs"

    with caplog.at_level("INFO"):
        manifest = build_cascades(db_path, out_dir, events=["no-such-event"])

    assert manifest == []
    with (out_dir / "manifest.csv").open(newline="", encoding="utf-8") as manifest_file:
        rows = list(csv.DictReader(manifest_file))
    assert rows == []
    assert "Available events" in caplog.text
    assert "fixture-event" in caplog.text


def test_source_only_graph_has_zero_degree_features(tmp_path: Path) -> None:
    db_path = tmp_path / "pheme.db"
    connection = create_database(db_path)
    add_thread(connection, "source-only", 1_000_000)
    out_dir = tmp_path / "graphs"

    build_cascades(db_path, out_dir)
    graph = read_graph(out_dir, "source-only")
    node = graph.nodes["source-only"]

    assert node["degree_centrality"] == 0.0
    assert node["out_degree"] == 0
    assert node["in_degree"] == 0


def test_source_out_degree_counts_direct_replies(tmp_path: Path) -> None:
    db_path = tmp_path / "pheme.db"
    connection = create_database(db_path)
    source_ms = 1_000_000
    thread_id = "star-thread"
    add_thread(
        connection,
        thread_id,
        source_ms,
        (
            ("r1", thread_id, source_ms + 60_000, 1),
            ("r2", thread_id, source_ms + 120_000, 1),
            ("r3", thread_id, source_ms + 180_000, 1),
        ),
    )
    out_dir = tmp_path / "graphs"

    build_cascades(db_path, out_dir, window_minutes=60)
    graph = read_graph(out_dir, thread_id)

    assert graph.nodes[thread_id]["out_degree"] == 3
    assert graph.nodes[thread_id]["in_degree"] == 0
    for reply_id in ("r1", "r2", "r3"):
        assert graph.nodes[reply_id]["in_degree"] == 1
        assert graph.nodes[reply_id]["out_degree"] == 0


def test_child_with_kept_time_is_dropped_when_parent_unknown(tmp_path: Path, caplog: object) -> None:
    db_path = tmp_path / "pheme.db"
    connection = create_database(db_path)
    thread_id = "orphan-child-thread"
    source_ms = 1_000_000
    add_thread(
        connection,
        thread_id,
        source_ms,
        (
            ("parent-unknown", thread_id, 0, 1),
            ("child-known", "parent-unknown", source_ms + 120_000, 2),
        ),
    )
    out_dir = tmp_path / "graphs"

    with caplog.at_level("INFO"):
        manifest = build_cascades(db_path, out_dir, window_minutes=60)
    graph = read_graph(out_dir, thread_id)

    assert "child-known" not in graph.nodes
    assert "parent-unknown" not in graph.nodes
    assert list(graph.nodes) == [thread_id]
    assert graph.number_of_edges() == 0
    assert manifest[0]["n_replies_in_window"] == 0
    assert manifest[0]["n_replies_total"] == 2
    assert manifest[0]["n_unknown_time_nodes"] == 1
    import networkx as nx

    assert nx.is_weakly_connected(graph)
    assert "dropped 1 edges because the parent is outside the window" in caplog.text
