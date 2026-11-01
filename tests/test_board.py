import json

from memory_boost import board, core

TODAY = "2026-09-24"


def by_project(rows):
    return {r["project"]: r for r in rows}


def test_streak_counts_consecutive_days_ending_at_last():
    assert board._streak({"2026-09-20", "2026-09-21", "2026-09-22", "2026-09-18"}) == 3
    assert board._streak(set()) == 0


def test_example_wiki_ranks_every_project_page(home):
    rows = board.compute_board(today=TODAY)
    assert {"acme-api", "legacy-dashboard", "pixel-notes"} <= set(by_project(rows))
    for r in rows:
        assert len(r["spark"]) == board.SPARK_DAYS
        assert r["score"] >= r["focus"] >= 0


def test_sustained_recent_work_outranks_a_dormant_fire(home):
    """A recent streak beats an old project with an urgent finding."""
    for d in ("2026-09-22", "2026-09-23", "2026-09-24"):
        core.append_log("pixel-notes", "test", f"work {d}")
    rows = board.sort_rows(board.compute_board(today=TODAY), "focus")
    r = by_project(rows)
    assert r["pixel-notes"]["streak"] >= 1
    assert rows[0]["project"] == "pixel-notes"


def test_old_blocked_checkpoint_is_stale_not_a_fire(home, monkeypatch):
    core.save_checkpoint("acme-api", "s1", "plan run", status="blocked")
    fresh = by_project(board.compute_board(today=core._today()))["acme-api"]
    assert fresh["blocked"] == 1 and fresh["stale_checkpoints"] == 0
    later = by_project(board.compute_board(today="2099-01-01"))["acme-api"]
    assert later["blocked"] == 0 and later["stale_checkpoints"] == 1


def test_sorts_and_outputs_are_deterministic(home):
    rows = board.compute_board(today=TODAY)
    for by in board.SORTS:
        a = board.sort_rows(rows, by)
        assert json.dumps(a) == json.dumps(board.sort_rows(board.compute_board(today=TODAY), by))
    assert board.format_plain(rows).startswith("project")
    assert board.format_line([]) == ""
    assert "#" in board.detail_markdown(rows[0])


def _v2(ts, **kw):
    ev = {
        "schema": board.SCHEMA_V2,
        "ts": ts,
        "agent": "mcp",
        "project": "acme-api",
        "action": "session",
        "result": "ok",
        "detail": "",
        "date_local": ts[:10],
    }
    return ev | kw


WAIT_ITEMS = [
    {"id": "acme-api#1", "text": "wait client", "severity": 2, "owner": "cliente", "waiting_on": "org:acme"},
    {"id": "acme-api#2", "text": "docs", "severity": 3, "owner": "arnau"},
]


def _write_events(path, events):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")


def test_v2_closes_clear_pending_and_waiting_item(home):
    first = _v2("2026-09-23T10:00:00Z", outcome="waiting", pending=WAIT_ITEMS)
    later = _v2("2026-09-23T18:00:00Z", outcome="progress", closes=["acme-api#1"])
    _write_events(core.events_dir() / "mcp" / "2026-09-23.jsonl", [first])
    _write_events(home / "sessions" / "mcp" / "2026-09-24.jsonl", [later])
    row = by_project(board.compute_board(today=TODAY))["acme-api"]
    assert row["pending"] == ["docs"]
    assert [it["id"] for it in row["pending_items"]] == ["acme-api#2"]
    assert row["blocked"] == 0
    assert row["urgency"] >= 0.5


def test_v2_waiting_outcome_blocks_while_item_is_open(home):
    first = _v2("2026-09-23T10:00:00Z", outcome="waiting", pending=WAIT_ITEMS)
    _write_events(core.events_dir() / "mcp" / "2026-09-23.jsonl", [first])
    row = by_project(board.compute_board(today=TODAY))["acme-api"]
    assert row["blocked"] == 1
    assert row["urgency"] >= 4 + 1
    assert "[acme-api#1|s2] wait client" in board.detail_markdown(row)


def test_launch_outside_herdr_returns_shell_line(monkeypatch):
    monkeypatch.delenv("HERDR_ENV", raising=False)
    assert board.launch({"project": "x", "repo": "/tmp"}) == "cd /tmp && claude"
