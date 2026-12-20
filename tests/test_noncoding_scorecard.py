"""Scoring helpers of ``scripts/noncoding_scorecard.py`` (pure functions, no network)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from scripts.noncoding_scorecard import (
    load_tasks,
    normalise,
    pick_token,
    reply_text,
    score,
    summary_lines,
    tool_calls,
)

TASKS_FILE = Path(__file__).resolve().parents[1] / "scripts" / "noncoding_scorecard_tasks.json"


def test_task_file_has_30_unique_tasks_in_three_categories() -> None:
    tasks = load_tasks(TASKS_FILE)
    ids = [task["id"] for task in tasks]
    assert len(ids) == 30
    assert len(set(ids)) == 30
    by_category: dict[str, int] = {}
    for task in tasks:
        by_category[task["category"]] = by_category.get(task["category"], 0) + 1
    assert by_category == {"research": 10, "maths": 10, "data": 10}


def test_hard_task_file_has_12_tasks_that_need_programming() -> None:
    """The second set: loops, precise digits and simulations a calculator cannot do."""
    hard = TASKS_FILE.with_name("noncoding_scorecard_hard_tasks.json")
    tasks = load_tasks(hard)
    assert [task["id"] for task in tasks] == [f"H{number:02d}" for number in range(1, 13)]
    assert {task["category"] for task in tasks} == {"hard"}


def test_number_task_scores_the_last_number_without_losing_precision() -> None:
    task = {"answer": {"number": "83621143489848422977", "tolerance": "0"}}
    assert score(task, {"output": "83621143489848422977"})["correct"] is True
    # A float would round this to ...200; the scorer must not.
    assert score(task, {"output": "836211434898484228000"})["correct"] is False
    close = score(task, {"output": "836211434898484228000, or roughly 5"})
    assert close["correct"] is False and close["matched"] is None
    # A value stated before the final number still counts, and is reported as such.
    earlier = score(task, {"output": "83621143489848422977, or roughly 5"})
    assert earlier["correct"] is True
    assert (earlier["candidate"], earlier["matched"]) == ("5", "83621143489848422977")


def test_real_task_result_shape_is_read_from_summary() -> None:
    """Shape observed live: the reply is ``summary``; metadata carries unrelated numbers."""
    task = {"answer": {"number": "83621143489848422977", "tolerance": "0"}}
    output = {
        "summary": "83,621,143,489,848,422,977 [1]\n\nSources:\n[1] https://example.org/fib/97",
        "partial_answer": "83,621,143,489,848,422,977 [1]",
        "execution_status": "completed",
        "subtasks": 1,
        "subtask_results": [{"id": "tool_loop", "latency_ms": 81940}],
        "verification": "not_performed",
    }
    assert reply_text(output).startswith("83,621,143,489,848,422,977 [1]")
    result = score(task, output)
    assert result["correct"] is True
    assert (result["candidate"], result["matched"]) == ("83621143489848422977",) * 2
    assert result["cited"] is True


def test_number_task_honours_tolerance_and_number_formats() -> None:
    task = {"answer": {"number": "613523.39", "tolerance": "0.02"}}
    assert score(task, {"output": "$613,523.40"})["correct"] is True
    assert score(task, {"output": "613523.50"})["correct"] is False
    assert score(task, {"output": "\u221290"})["candidate"] == "-90"


def test_contains_task_normalises_accents_case_and_punctuation() -> None:
    task = {"answer": {"contains_any": ["nacl"]}}
    assert score(task, {"output": "Sodium chloride (NaCl)."})["correct"] is True
    assert score(task, {"output": "KCl"})["correct"] is False
    accents = {"answer": {"contains_any": ["garcia marquez"]}}
    assert score(accents, {"output": "Gabriel García Márquez"})["correct"] is True
    thousands = {"answer": {"contains_any": ["299792458"]}}
    assert score(thousands, {"output": "299,792,458 m/s"})["correct"] is True


def test_source_required_demands_a_url() -> None:
    task = {"source_required": True, "answer": {"contains_any": ["1912"]}}
    assert score(task, {"output": "The Titanic sank in 1912."})["correct"] is False
    cited = {"output": "The Titanic sank in 1912 [1]. Sources: https://example.org/a"}
    result = score(task, cited)
    assert result["correct"] is True and result["cited"] is True


def test_reply_text_unwraps_final_envelopes_and_nested_outputs() -> None:
    envelope = {"output": json.dumps({"final": "171"})}
    assert reply_text(envelope) == "171"
    assert reply_text(json.dumps({"final": "  50 "})) == "  50 "
    assert reply_text({"messages": [{"content": "8"}]}) == '{"messages": [{"content": "8"}]}'
    assert reply_text(None) == ""


def test_pick_token_prefers_the_agent_role(tmp_path: Path) -> None:
    tokens = tmp_path / "tokens.json"
    tokens.write_text(
        json.dumps(
            [
                {"token": "owner-token-0123456789abcdef", "caller_id": "danny", "role": "owner"},
                {"token": "agent-token-0123456789abcdef", "caller_id": "runner", "role": "agent"},
            ]
        ),
        encoding="utf-8",
    )
    assert pick_token(tokens) == ("agent-token-0123456789abcdef", "runner")
    empty = tmp_path / "empty.json"
    empty.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty JSON array"):
        pick_token(empty)


def test_tool_calls_reads_only_tool_actions(tmp_path: Path) -> None:
    audit_db = tmp_path / "audit.db"
    connection = sqlite3.connect(audit_db)
    connection.execute("CREATE TABLE audit_entries (task TEXT, action TEXT, target TEXT)")
    connection.executemany(
        "INSERT INTO audit_entries VALUES (?, ?, ?)",
        [
            ("t1", "tool.call", "web_search"),
            ("t1", "tool.call", "sandbox_exec"),
            ("t1", "tool.error", "sandbox_exec"),
            ("t1", "execute", "t1"),
            ("t2", "execute", "t2"),
        ],
    )
    connection.commit()
    connection.close()
    assert tool_calls(audit_db, ["t1", "t2"]) == {
        "t1": ["tool.call:web_search", "tool.call:sandbox_exec", "tool.error:sandbox_exec"]
    }
    assert tool_calls(None, ["t1"]) == {}
    assert tool_calls(tmp_path / "absent.db", ["t1"]) == {}


def test_summary_lines_counts_categories_and_tasks() -> None:
    results = [
        {
            "id": "M01",
            "category": "maths",
            "status": "completed",
            "correct": True,
            "candidate": "115",
            "expected": {"number": "115"},
            "seconds": 10.0,
            "tools": [],
        },
        {
            "id": "R01",
            "category": "research",
            "status": "failed",
            "correct": False,
            "candidate": None,
            "expected": {"contains_any": ["1912"]},
            "seconds": 5.0,
            "tools": ["tool.call:web_search"],
        },
    ]
    lines = summary_lines(results)
    assert lines[0] == "TOTAL 1/2 correct; the Agency itself verified 0"
    assert any(line.startswith("maths") and "1/1 correct" in line for line in lines)
    assert any(line.startswith("research") and "0/1 correct" in line for line in lines)
    assert any("R01 failed" in line and "web_search" in line for line in lines)
    assert normalise("  Héllo, World! ") == "hello world"
