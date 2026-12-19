"""After /save-session + /clear the next session must see where the last one left off."""
import json

from memory_boost import autosave, cli, core


def _close(project, sid, nxt, plan=None, pane=None, agent=core.SAVE_SESSION_AGENT):
    c = core.save_checkpoint(project, sid, f"task {sid}", agent=agent, next_step=nxt,
                             plan_ref=plan, status="done")
    if pane:
        c = core.write_checkpoint(project, sid, dict(c, pane=pane))
    return c


def _start(cwd, sid, source="clear"):
    return cli.session_start_payload({"cwd": cwd, "session_id": sid, "source": source})


def test_clear_shows_last_closure_with_next_and_handoff_first(home):
    _close("acme-api", "old", "seguir con el paso 3", plan="/r/.planning/handoffs/H.md")
    text = _start("/w/acme-api", "new")
    assert text.startswith("## Último cierre")
    assert "seguir con el paso 3" in text and "/r/.planning/handoffs/H.md" in text


def test_auto_hook_and_old_closures_are_not_offered(home):
    _close("acme-api", "auto", "x", agent=core.AUTO_HOOK_AGENT)
    c = _close("acme-api", "viejo", "y")
    core.write_checkpoint("acme-api", "viejo", dict(c, updated="2026-01-01T00:00:00Z"))
    assert "Último cierre" not in _start("/w/acme-api", "new")


def test_clear_keeping_the_session_id_still_shows_its_own_closure(home):
    _close("acme-api", "same", "paso siguiente")
    assert "paso siguiente" in _start("/w/acme-api", "same", source="clear")
    assert "paso siguiente" not in _start("/w/acme-api", "same", source="startup")


def test_cwd_without_project_prefers_this_pane(home, monkeypatch):
    monkeypatch.setenv("HERDR_PANE_ID", "p1")
    monkeypatch.delenv("TMUX_PANE", raising=False)
    _close("acme-api", "mine", "lo mío", pane="herdr:p1")
    _close("pixel-notes", "other", "lo de otra ventana", pane="herdr:p2")
    text = _start("/home/u/code", "new")
    assert "lo mío" in text and "lo de otra ventana" not in text


def test_cwd_without_project_falls_back_to_one_other_pane(home, monkeypatch):
    monkeypatch.setenv("HERDR_PANE_ID", "p9")
    _close("acme-api", "a", "uno", pane="herdr:p1")
    _close("pixel-notes", "b", "dos", pane="herdr:p2")
    text = _start("/home/u/code", "new")
    assert text.count("(otra ventana)") == 1


def test_save_session_closure_wins_over_a_child_closure(home, monkeypatch):
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    _close("acme-api", "humano", "lo humano")
    _close("acme-api", "hija1", "hija 1", agent="agent")
    _close("acme-api", "hija2", "hija 2", agent="agent")
    cl = core.recent_closures("acme-api", limit=1)
    assert cl[0]["session_id"] == "humano"


def test_compact_in_code_dir_finds_checkpoint_by_session_id(home):
    core.save_checkpoint("acme-api", "s-code", "trabajo desde ~/code", next_step="n1")
    text = _start("/home/u/code", "s-code", source="compact")
    assert text and "trabajo desde ~/code" in text and "n1" in text


def test_resume_reopens_a_closed_session(home):
    _close("acme-api", "s1", "seguir")
    text = _start("/w/acme-api", "s1", source="resume")
    assert core.load_checkpoint("acme-api", "s1")["status"] == "active"
    assert "Session checkpoint" in text and "Último cierre" not in text


def test_autosave_in_code_dir_updates_the_agent_checkpoint_and_stamps_pane(home, tmp_path, monkeypatch):
    monkeypatch.setenv("HERDR_PANE_ID", "p7")
    core.save_checkpoint("acme-api", "s-code", "t", next_step="n", plan_ref="H.md")
    t = tmp_path / "t.jsonl"
    t.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "hola"}}) + "\n")
    ev = {"session_id": "s-code", "transcript_path": str(t), "cwd": "/home/u/code"}
    c = autosave.autosave(ev, "session-end")
    assert c["status"] == "done" and c["pane"] == "herdr:p7"
    assert c["next"] == "n" and c["plan_ref"] == "H.md"
    # a later memory_checkpoint (MCP, no pane in its env) keeps the pane
    assert core.save_checkpoint("acme-api", "s-code", "t", status="done")["pane"] == "herdr:p7"


def test_recent_pending_goes_first_and_machine_log_entries_are_counted(home):
    for i in range(10):
        core.save_full("acme-api", f"old {i}", pending=[{"text": f"urgente {i}", "severity": 1}])
    core.save_full("acme-api", "handoff", pending=[{"text": "Seguir el handoff H.md", "severity": 3}])
    for i in range(4):
        core.append_log("acme-api", "hermes-vps-auto", f"encargo {i}")
    text = core.brief("acme-api")["text"]
    pend = text.split("open pending")[1]
    first = [ln for ln in pend.splitlines() if ln.startswith("- [")][0]
    assert "Seguir el handoff" in first
    latest = text.split("latest sessions")[1].split("###")[0]
    assert "handoff" in latest and "encargo 3" not in latest
    assert "hermes-vps-auto 4" in latest


def test_other_sessions_group_auto_hook(home):
    for i in range(5):
        core.write_checkpoint("acme-api", f"a{i}", {
            "project": "acme-api", "session_id": f"a{i}", "agent": core.AUTO_HOOK_AGENT,
            "created": core._now_iso(), "updated": core._now_iso(), "status": "active",
            "task": "prompt", "done": [], "next": "", "files": [], "notes": []})
    core.save_checkpoint("acme-api", "ag", "real", next_step="n")
    lines = core.format_other_sessions(core.list_checkpoints("acme-api"))
    assert lines[0].startswith("- [agent") and lines[-1].startswith("- +5 automáticas")
