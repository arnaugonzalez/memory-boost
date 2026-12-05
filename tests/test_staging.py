import json

import pytest

from memory_boost import cli, core, lessons, staging

DECISION = """---
title: Use SQLite for the cache
created: 2026-09-20
type: decision
status: {status}
---
# Use SQLite for the cache

Body.
"""


def stage(agent: str, name: str, text: str):
    p = core.wiki_dir() / "staging" / agent / f"{name}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


@pytest.fixture
def strict(home):
    """A schema with a status enum on decisions, so 'invalid' has teeth."""
    (core.wiki_dir() / "_schema.json").write_text(json.dumps({
        "version": 1,
        "types": {
            "decision": {"dir": "decisions", "required": ["title", "created", "type", "status"],
                         "enums": {"status": ["proposed", "accepted"]}},
            "concept": {"dir": "concepts", "required": ["title", "created"]},
            "project": {"dir": "projects", "required": ["title"]},
            "context": {"dir": "context", "required": ["title"]},
        }}), encoding="utf-8")
    return home


def test_merge_moves_a_valid_page(strict, capsys):
    src = stage("hermes", "sqlite-cache", DECISION.format(status="accepted"))
    cli.main(["staging", "merge"])
    out = capsys.readouterr().out
    dest = core.wiki_dir() / "decisions" / "sqlite-cache.md"
    assert dest.read_text() == DECISION.format(status="accepted") and not src.exists()
    assert "movidas 1, rechazadas 0, conflictos 0" in out


def test_merge_rejects_invalid_page_with_errors_file(strict, capsys):
    src = stage("hermes", "sqlite-cache", DECISION.format(status="maybe"))
    with pytest.raises(SystemExit):
        cli.main(["staging", "merge"])
    assert "movidas 0, rechazadas 1, conflictos 0" in capsys.readouterr().out
    assert src.exists() and not (core.wiki_dir() / "decisions" / "sqlite-cache.md").exists()
    errors = src.with_name("sqlite-cache.md.errors").read_text()
    # validated as if it already lived at its destination
    assert "decisions/sqlite-cache.md: status: 'maybe' no es válido" in errors
    # fixed and merged again: moves and clears the stale .errors
    src.write_text(DECISION.format(status="proposed"))
    cli.main(["staging", "merge"])
    assert not src.exists() and not src.with_name("sqlite-cache.md.errors").exists()


def test_merge_rejects_page_without_type(strict):
    src = stage("hermes", "loose", "---\ntitle: Loose\ncreated: 2026-09-20\n---\nx\n")
    res = staging.merge()
    assert len(res["rejected"]) == 1 and "type: falta" in res["rejected"][0]["errors"][0]
    assert src.with_name("loose.md.errors").exists()


def test_merge_never_overwrites_existing_page(strict, capsys):
    dest = core.wiki_dir() / "decisions" / "float-money.md"
    before = dest.read_text()
    src = stage("subagent", "float-money", DECISION.format(status="accepted"))
    with pytest.raises(SystemExit):
        cli.main(["staging", "merge"])
    assert "movidas 0, rechazadas 0, conflictos 1" in capsys.readouterr().out
    assert dest.read_text() == before and src.exists()
    assert src.with_name("float-money.md.conflict").read_text().strip() == str(dest)


def test_dry_run_moves_and_writes_nothing(strict, capsys):
    ok = stage("hermes", "sqlite-cache", DECISION.format(status="accepted"))
    bad = stage("hermes", "bad", DECISION.format(status="maybe"))
    clash = stage("hermes", "float-money", DECISION.format(status="accepted"))
    staged_before = sorted(p.name for p in ok.parent.iterdir())
    with pytest.raises(SystemExit):
        cli.main(["staging", "merge", "--dry-run"])
    assert "movidas 1, rechazadas 1, conflictos 1" in capsys.readouterr().out
    assert sorted(p.name for p in ok.parent.iterdir()) == staged_before
    assert ok.exists() and bad.exists() and clash.exists()
    assert not (core.wiki_dir() / "decisions" / "sqlite-cache.md").exists()


def test_empty_or_missing_staging(home, capsys):
    assert not (core.wiki_dir() / "staging").exists()
    cli.main(["staging", "merge"])
    assert "movidas 0, rechazadas 0, conflictos 0" in capsys.readouterr().out
    cli.main(["staging", "list"])
    assert "(staging vacío)" in capsys.readouterr().out
    (core.wiki_dir() / "staging" / "hermes").mkdir(parents=True)
    assert staging.merge() == {"moved": [], "rejected": [], "conflicts": [], "dry_run": False}
    assert staging.list_pending() == []
    assert "### staging" not in core.brief("acme-api")["text"]


def test_list_shows_agent_age_and_markers(strict, capsys):
    stage("hermes", "bad", DECISION.format(status="maybe"))
    stage("subagent", "sqlite-cache", DECISION.format(status="accepted"))
    staging.merge(dry_run=False)  # bad -> .errors; sqlite-cache moves
    stage("subagent", "float-money", DECISION.format(status="accepted"))
    items = staging.list_pending()
    assert [(i["agent"], i["name"], i["errors"], i["conflict"]) for i in items] == [
        ("hermes", "bad", True, False), ("subagent", "float-money", False, False)]
    cli.main(["staging", "list"])
    out = capsys.readouterr().out
    assert "hermes/bad.md" in out and "[.errors]" in out and items[0]["age"].endswith(("m", "h", "d"))


def test_brief_counts_pending_only_when_any(home):
    stage("hermes", "a", DECISION.format(status="accepted"))
    stage("hermes", "b", DECISION.format(status="accepted"))
    assert "### staging — 2 pendientes (memory-boost staging list)" in core.brief("acme-api")["text"]
    assert "### staging — 2 pendientes" in core.brief(None)["text"]


def test_save_lesson_goes_to_staging_with_agent_env(home, monkeypatch):
    monkeypatch.setenv("MEMORY_BOOST_STAGING_AGENT", "hermes")
    p = lessons.save_lesson("pool-size", "Size the DB pool", ["postgres"], "Pool = workers × 2.\n")
    assert p == core.wiki_dir() / "staging" / "hermes" / "pool-size.md"
    assert not (core.wiki_dir() / "concepts" / "pool-size.md").exists()
    meta, _ = core.parse_frontmatter(p.read_text())
    assert meta["type"] == "concept"
    res = staging.merge()
    assert [r["dest"] for r in res["moved"]] == [str(core.wiki_dir() / "concepts" / "pool-size.md")]


def test_save_lesson_without_env_writes_concepts(home, monkeypatch):
    monkeypatch.delenv("MEMORY_BOOST_STAGING_AGENT", raising=False)
    p = lessons.save_lesson("pool-size", "Size the DB pool", ["postgres"], "Pool.\n")
    assert p == core.wiki_dir() / "concepts" / "pool-size.md"
    assert not (core.wiki_dir() / "staging").exists()
