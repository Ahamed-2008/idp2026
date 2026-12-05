import json
import logging
from pathlib import Path
from typing import Any, Dict

from src.data.load_pheme_db import process_thread


def write_json(path: Path, payload: Any) -> None:
    """Write a JSON fixture and create its parent directory when needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def make_thread(
    tmp_path: Path,
    thread_id: str,
    structure: Any,
    reaction_ids: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Build a temporary raw-thread fixture and process it with the loader."""
    thread_dir = tmp_path / thread_id
    write_json(thread_dir / "structure.json", structure)
    write_json(thread_dir / "source-tweets" / (thread_id + ".json"), {"user": {}})
    for tweet_id, tweet in reaction_ids.items():
        write_json(thread_dir / "reactions" / (tweet_id + ".json"), tweet)
    return process_thread(thread_dir, "rumours", "fixture", False)


def test_empty_list_replies_produce_no_interactions(tmp_path: Path) -> None:
    thread_id = "100000000000000001"
    result = make_thread(tmp_path, thread_id, [], {})

    assert result[0]["source_tweet_id"] == thread_id
    assert result[2] == []


def test_multi_root_structure_attaches_non_source_roots_to_source(tmp_path: Path) -> None:
    thread_id = "100000000000000001"
    first_reply = "100000000000000002"
    other_root = "100000000000000003"
    nested_reply = "100000000000000004"
    structure = {
        thread_id: {first_reply: []},
        other_root: {nested_reply: []},
    }
    reactions = {key: {"user": {}} for key in (first_reply, other_root, nested_reply)}

    result = make_thread(tmp_path, thread_id, structure, reactions)

    assert [(row["child_id"], row["parent_id"], row["depth"]) for row in result[2]] == [
        (first_reply, thread_id, 1),
        (other_root, thread_id, 1),
        (nested_reply, other_root, 2),
    ]


def test_repeated_child_is_logged_and_emitted_once(
    tmp_path: Path,
    caplog: Any,
) -> None:
    thread_id = "100000000000000001"
    repeated_child = "100000000000000002"
    parent = "100000000000000003"
    structure = {
        thread_id: {
            repeated_child: [],
            parent: {repeated_child: []},
        }
    }
    reactions = {repeated_child: {"user": {}}, parent: {"user": {}}}

    with caplog.at_level(logging.WARNING):
        result = make_thread(tmp_path, thread_id, structure, reactions)

    assert sum(row["child_id"] == repeated_child for row in result[2]) == 1
    assert "Repeated child ID {}".format(repeated_child) in caplog.text


def test_joined_id_key_splits_into_known_source_children(tmp_path: Path) -> None:
    thread_id = "100000000000000001"
    first_reply = "100000000000000002"
    second_reply = "100000000000000003"
    joined_key = first_reply + '"]:[],"' + second_reply
    reactions = {first_reply: {"user": {}}, second_reply: {"user": {}}}

    result = make_thread(tmp_path, thread_id, {thread_id: {joined_key: []}}, reactions)

    assert [(row["child_id"], row["parent_id"], row["depth"]) for row in result[2]] == [
        (first_reply, thread_id, 1),
        (second_reply, thread_id, 1),
    ]