import datetime as dt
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


def test_rank_pending_amplifies_focus_sinks_waiting_and_caps(home):
    rows = [
        {"project": "hot", "focus": 20.0, "repo": None, "days": 0, "pending": [], "pending_items": [
            {"id": f"hot#{i}", "text": f"t{i}", "severity": 3, "owner": "user", "waiting_on": None}
            for i in range(5)]},
        {"project": "cold", "focus": 0.0, "repo": None, "days": 60, "pending": [], "pending_items": [
            {"id": "cold#1", "text": "minor", "severity": 3, "owner": "user", "waiting_on": None},
            {"id": "cold#2", "text": "fire", "severity": 1, "owner": "user", "waiting_on": None},
            {"id": "cold#3", "text": "blocked", "severity": 1, "owner": "client",
             "waiting_on": "org:x"}]},
        {"project": "v1", "focus": 5.0, "repo": None, "days": 3, "pending": ["legacy text"],
         "pending_items": []},
    ]
    items = board.rank_pending(rows, limit=0, per_project=3)
    ids = [it["id"] or it["text"] for it in items]
    assert ids[0] == "cold#2"
    assert ids.index("hot#0") < ids.index("cold#1")
    assert ids.index("cold#3") > ids.index("hot#0")
    assert sum(it["project"] == "hot" for it in items) == 3
    assert "legacy text" in ids
    assert len(board.rank_pending(rows, limit=0, per_project=0)) == 9
    assert board.rank_pending(rows, limit=2) == items[:2]
    assert board.rank_pending([]) == []
    assert "cold" in board.format_pending(items)


def test_launch_passes_pending_as_quoted_prompt(monkeypatch):
    monkeypatch.delenv("HERDR_ENV", raising=False)
    it = {"project": "x", "repo": "/tmp", "id": "x#1", "text": "it's urgent"}
    line = board.launch(it, prompt=board.pending_prompt(it))
    assert line == "cd /tmp && claude 'Arrancamos con este pendiente (x#1): it'\"'\"'s urgent'"


def test_wrap_cell_caps_lines_with_ellipsis():
    text = "palabra " * 40
    out = board.wrap_cell(text, 30, lines=3)
    assert out.count("\n") == 2 and out.endswith("…")
    assert all(len(line) <= 30 for line in out.split("\n"))
    assert board.wrap_cell("corto", 30) == "corto"
    assert board.wrap_cell("", 30) == ""


def test_write_selection_keeps_only_review_fields(tmp_path):
    items = [{"id": "x#1", "project": "x", "repo": "/r", "severity": 1, "text": "t", "priority": 9.0}]
    f = board.write_selection(items, tmp_path)
    keep = {"id": "x#1", "project": "x", "repo": "/r", "severity": 1, "text": "t"}
    assert json.loads(f.read_text()) == [keep]


def _row(project, focus, items):
    return {"project": project, "focus": focus, "repo": None, "days": 0, "pending": [],
            "pending_items": items}


def test_group_pending_splits_by_who_moves_next():
    items = [
        {"id": "a#1", "text": "mine", "severity": 2, "owner": "user", "waiting_on": None,
         "created": "2026-11-08"},
        {"id": "a#2", "text": "bot", "severity": 3, "owner": "agent", "waiting_on": None,
         "created": "2026-11-08"},
        {"id": "a#3", "text": "new wait", "severity": 2, "owner": "client", "waiting_on": "org:x",
         "created": "2026-11-08"},
        {"id": "a#4", "text": "old wait", "severity": 3, "owner": "third_party", "waiting_on": None,
         "created": "2026-11-01"},
    ]
    g = board.group_pending([_row("a", 10.0, items)], today="2026-11-09")
    assert [it["id"] for it in g["user"]] == ["a#1"]
    assert [it["id"] for it in g["agent"]] == ["a#2"]
    assert [(it["id"], it["age"]) for it in g["waiting"]] == [("a#4", 8), ("a#3", 1)]


def test_session_for_prefers_agent_pane_inside_repo():
    sessions = [{"cwd": "/r/x/sub", "tab_id": "t1", "agent": None, "status": None},
                {"cwd": "/r/x", "tab_id": "t2", "agent": "claude", "status": "idle"},
                {"cwd": "/r/xy", "tab_id": "t3", "agent": "claude", "status": "idle"}]
    assert board.session_for("/r/x", sessions)["tab_id"] == "t2"
    assert board.session_for("/r/x", sessions[:1])["tab_id"] == "t1"
    assert board.session_for("/r/z", sessions) is None
    assert board.session_for(None, sessions) is None


def test_stale_checkpoints_closed_in_bulk(home):
    core.save_checkpoint("acme-api", "s-old", "old run", status="blocked")
    core.save_checkpoint("acme-api", "s-new", "fresh run")
    later = (dt.date.today() + dt.timedelta(days=10)).isoformat()
    stale = board.stale_checkpoints(today=later)
    assert {c["session_id"] for c in stale} >= {"s-old", "s-new"}
    assert board.close_checkpoints(stale) == len(stale)
    assert board.stale_checkpoints(today=later) == []
    assert core.load_checkpoint("acme-api", "s-old")["status"] == "done"


def test_pending_flow_counts_today(home):
    ev = _v2("2026-09-24T10:00:00Z", pending=WAIT_ITEMS, closes=["x#9"])
    _write_events(core.events_dir() / "mcp" / "2026-09-24.jsonl", [ev])
    assert board.pending_flow(today=TODAY) == {"created": 2, "closed": 1, "dropped": 0, "net": 1}
