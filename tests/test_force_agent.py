"""MEMORY_BOOST_FORCE_AGENT: the server owner, not the model, sets the author tag."""
import json

import pytest

from memory_boost import core, lessons

TAG = "hermes/vps-auto"


@pytest.fixture
def forced(home, monkeypatch):
    monkeypatch.setenv("MEMORY_BOOST_FORCE_AGENT", TAG)
    return home


def test_unset_changes_nothing(home, monkeypatch):
    monkeypatch.delenv("MEMORY_BOOST_FORCE_AGENT", raising=False)
    core.save_full("acme-api", "hello", agent="me")
    assert (home / "events" / "me").is_dir()
    assert "[hermes" not in (home / "wiki" / "log.md").read_text()


def test_save_overrides_agent_and_marks_log(forced):
    core.save_full("acme-api", "hello", agent="claude")
    assert not (forced / "events" / "claude").exists()
    ev = next((forced / "events" / "hermes-vps-auto").glob("*.jsonl")).read_text()
    assert json.loads(ev.splitlines()[-1])["action"] == f"[{TAG}] hello"
    log = (forced / "wiki" / "log.md").read_text()
    assert f"hermes-vps-auto | acme-api | [{TAG}] hello" in log


def test_tag_is_idempotent(forced):
    assert core.force_text(f"[{TAG}] x") == f"[{TAG}] x"


def test_checkpoint_overrides_agent_and_task(forced):
    c = core.save_checkpoint("acme-api", "s1", "tarea", agent="claude")
    assert c["agent"] == TAG and c["task"] == f"[{TAG}] tarea"


def test_shelf_marked(forced):
    out = core.shelf("idea suelta")
    assert f"[{TAG}] idea suelta" in out["line"]


def test_lesson_body_marked(forced):
    p = lessons.save_lesson("leccion-x", "Titulo", ["acme-api"], "cuerpo")
    assert f"[{TAG}] cuerpo" in p.read_text()


def test_invalid_tag_fails_closed(home, monkeypatch):
    monkeypatch.setenv("MEMORY_BOOST_FORCE_AGENT", "../evil")
    with pytest.raises(ValueError):
        core.save_full("acme-api", "x")


def test_question_marked_and_closed(forced):
    try:
        p = core.save_question("acme-api", "Hacemos X", "user", body="detalle")
    except ValueError as e:  # example wiki without the `pregunta` type
        pytest.skip(str(e))
    assert f"[{TAG}] detalle" in p.read_text()
    q = core.close_question(p.stem, status="descartada")
    assert f"[{TAG}] cerrada: descartada" in q.read_text()
