import json
import os
import subprocess
import sys
from importlib import resources

from memory_boost import __version__, cli, core


def run(args, stdin="", env=None):
    return subprocess.run([sys.executable, "-m", "memory_boost.cli", *args], input=stdin,
                          capture_output=True, text=True, env={**os.environ, **(env or {})})


def test_help_and_version(home):
    assert run(["--help"]).returncode == 0
    assert __version__ in run(["--version"]).stdout


def test_init_example_on_fresh_home(tmp_path):
    env = {"MEMORY_BOOST_HOME": str(tmp_path / "h"), "XDG_CACHE_HOME": str(tmp_path / "c")}
    assert run(["init", "--example"], env=env).returncode == 0
    r = run(["recall", "idempotency"], env=env)
    assert "acme-api" in r.stdout
    again = run(["init", "--example"], env=env)
    assert again.returncode != 0 and "not empty" in again.stderr
    assert run(["init"], env=env).returncode == 0  # plain init is idempotent


def test_cli_error_is_readable(home):
    r = run(["save", "--project", "../x", "--action", "a"])
    assert r.returncode == 2 and r.stderr.startswith("error: invalid project")


def test_serve_rejects_bad_port(home):
    for bad in ("0", "65536", "http"):
        r = run(["serve", "--http", "--port", bad])
        assert r.returncode == 2 and "--port" in r.stderr
    args = cli.build_parser().parse_args(["serve", "--http"])
    assert (args.http, args.host, args.port) == (True, "127.0.0.1", 8765)
    assert cli.build_parser().parse_args(["serve"]).http is False


def test_hook_session_start_claude_envelope(home, tmp_path):
    ev = {"cwd": str(tmp_path / "acme-api"), "session_id": "abc", "source": "startup"}
    r = run(["hook", "session-start"], stdin=json.dumps(ev))
    out = json.loads(r.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "SessionStart"
    assert "acme-api — context" in out["additionalContext"]
    assert "checkpoint_session=abc" in out["additionalContext"]


def test_hook_after_compact_injects_only_checkpoint(home):
    core.save_checkpoint("acme-api", "abc", "ship v2", next_step="deploy")
    text = cli.session_start_payload({"cwd": "/w/acme-api", "session_id": "abc", "source": "compact"})
    assert text.startswith("## Session checkpoint") and "deploy" in text
    assert "### Index" not in text
    assert cli.session_start_payload({"cwd": "/w/unknown", "source": "compact"}) is None


def test_hook_resume_shows_own_active_checkpoint(home):
    core.save_checkpoint("acme-api", "abc", "ship v2")
    text = cli.session_start_payload({"cwd": "/w/acme-api", "session_id": "abc", "source": "resume"})
    assert "**Task:** ship v2" in text


def test_hook_never_fails(home):
    for stdin in ["", "not json", "[]"]:
        r = run(["hook", "session-start"], stdin=stdin)
        assert r.returncode == 0


def test_hook_text_format(home):
    r = run(["hook", "session-start", "--format", "text"], stdin=json.dumps({"cwd": "/w/acme-api"}))
    assert r.stdout.startswith("## Memory")


def test_deterministic_output(home):
    a = run(["brief", "--project", "acme-api"]).stdout
    b = run(["brief", "--project", "acme-api"]).stdout
    assert a == b and a


def test_drift_mine_lessons_cli(home):
    r = run(["drift"])
    assert r.returncode == 0 and "pin-postgres-15" in r.stdout
    assert json.loads(run(["drift", "--json"]).stdout)["totals"]["findings"] == 6
    assert run(["drift", "--project", "pixel-notes"]).stdout.startswith("- project-no-decisions")
    assert run(["drift", "--project", "nope"]).stdout.strip() == "(nothing drifted)"
    root = str(resources.files("memory_boost") / "example_transcripts")
    r = run(["mine", "--root", root])
    assert r.returncode == 0 and "sessions      3" in r.stdout
    assert json.loads(run(["mine", "--root", root, "--json", "--since", "5d"]).stdout)["sessions"] == 0
    assert "retry-jobs-idempotently" in run(["lessons", "--project", "acme-api"]).stdout
    r = run(["lesson", "--name", "x", "--title", "X", "--applies-when", "fastapi", "--body", "-"],
            stdin="body\n")
    assert r.returncode == 0 and (home / "wiki" / "concepts" / "x.md").exists()
    r = run(["lesson", "--name", "../x", "--title", "X", "--applies-when", "a", "--body", "b"])
    assert r.returncode == 2 and "error:" in r.stderr


def test_agent_contract_exit_codes_and_stderr(home, tmp_path):
    """stdout = data, stderr = errors with a fix line, exit 1 = not found, 2 = usage."""
    r = run(["page", "nope"])
    assert r.returncode == 1 and r.stdout == "" and "not found" in r.stderr and "fix:" in r.stderr
    r = run(["page", "acme-api", "--section", "nope"])
    assert r.returncode == 1 and r.stdout == ""
    r = run(["recall", "zzzqqq-nothing-matches"])
    assert r.returncode == 1 and r.stdout == ""
    r = run(["drift"], env={"MEMORY_BOOST_WIKI": str(tmp_path / "missing")})
    assert r.returncode == 1 and "does not exist" in r.stderr and "init" in r.stderr
    r = run(["mine", "--root", str(tmp_path / "missing")])
    assert r.returncode == 1 and "warning:" in r.stderr and "fix:" in r.stderr
    r = run(["mine", "--root", str(tmp_path / "missing"),
             "--root", str(resources.files("memory_boost") / "example_transcripts")])
    assert r.returncode == 0 and "sessions      3" in r.stdout and "warning:" in r.stderr
    r = run(["lesson", "--name", "../x", "--title", "X", "--applies-when", "a", "--body", "b"])
    assert r.returncode == 2


def test_json_everywhere_with_version(home):
    root = str(resources.files("memory_boost") / "example_transcripts")
    for args in (["brief", "--project", "acme-api"], ["page", "acme-api"], ["recall", "postgres"],
                 ["lessons"], ["lessons", "--project", "acme-api"], ["checkpoints"],
                 ["resume", "--project", "acme-api"], ["drift"], ["mine", "--root", root], ["index"]):
        r = run([*args, "--json"])
        assert r.returncode == 0, args
        assert json.loads(r.stdout)["version"] == 1, args


def test_reports_end_with_next_command_and_help_has_examples(home):
    root = str(resources.files("memory_boost") / "example_transcripts")
    assert "next: memory-boost page pin-postgres-15" in run(["drift"]).stdout
    assert "next: memory-boost lesson" in run(["mine", "--root", root]).stdout
    h = run(["--help"]).stdout
    assert "examples:" in h and "exit codes:" in h
    assert "--json" in run(["brief", "--help"]).stdout


def _broken_decision(wiki):
    p = wiki / "decisions" / "broken.md"
    p.write_text("---\ntitle: Broken\ncreated: 2026-13-40\n---\n# Broken\n")
    return p


def test_check_clean_wiki_and_broken_page(home):
    wiki = home / "wiki"
    r = run(["check", "--all", "--json"])
    assert r.returncode == 0, r.stdout
    out = json.loads(r.stdout)
    assert out["errors"] == [] and out["checked"] == 12 - 1  # every page but log.md
    bad = _broken_decision(wiki)
    r = run(["check", str(bad)])
    assert r.returncode == 1
    assert r.stdout.strip() == ("decisions/broken.md: created: '2026-13-40' no es una fecha "
                                "(esperado: YYYY-MM-DD)")
    assert run(["check", str(wiki / "decisions" / "float-money.md")]).returncode == 0
    (wiki / "staging" / "hermes").mkdir(parents=True)
    (wiki / "staging" / "hermes" / "x.md").write_text("no frontmatter\n")
    (wiki / "_notes.md").write_text("no frontmatter\n")
    (wiki / "SCHEMA.md").write_text("# docs at the wiki root, not a page\n")
    assert json.loads(run(["check", "--all", "--json"]).stdout)["checked"] == 12  # + broken.md only
    assert run(["check"]).returncode == 2


def _post_write(path):
    return run(["hook", "post-write"], stdin=json.dumps(
        {"tool_name": "Write", "tool_input": {"file_path": str(path)}}))


def test_hook_post_write_outside_wiki_is_silent(home, tmp_path):
    outside = tmp_path / "notes.md"
    outside.write_text("no frontmatter\n")
    r = _post_write(outside)
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")
    staged = home / "wiki" / "staging" / "hermes" / "x.md"
    staged.parent.mkdir(parents=True)
    staged.write_text("no frontmatter\n")
    assert (_post_write(staged).returncode, _post_write(staged).stderr) == (0, "")
    assert _post_write(home / "wiki" / "decisions" / "float-money.md").returncode == 0


def test_hook_post_write_rejects_broken_page(home):
    r = _post_write(_broken_decision(home / "wiki"))
    assert r.returncode == 2 and r.stdout == ""
    assert r.stderr.startswith(cli.SCHEMA_REJECT + "\n")
    assert "decisions/broken.md: created: '2026-13-40' no es una fecha" in r.stderr


def test_hook_post_write_malformed_stdin_warns_and_passes(home):
    r = run(["hook", "post-write"], stdin="{not json")
    assert r.returncode == 0 and r.stdout == "" and "memory-boost hook post-write" in r.stderr


def _qo_schema(home):
    s = {"version": 1, "scope": {"required": False},
         "types": {"project": {"dir": "projects", "required": ["title"]},
                   "decision": {"dir": "decisions", "required": ["title"]},
                   "concept": {"dir": "concepts", "required": ["title"]},
                   "context": {"dir": "context", "required": ["title"]},
                   "pregunta": {"dir": "preguntas", "required": ["title", "project", "status", "decide"]},
                   "oferta": {"dir": "ofertas", "required": ["title", "cliente", "status", "project"]}},
         "relations": {}, "rules": []}
    (home / "wiki/_schema.json").write_text(json.dumps(s), encoding="utf-8")


def test_cli_question_open_close_and_offer(home):
    _qo_schema(home)
    r = run(["question", "open", "--project", "acme-api", "--title", "¿Monorepo?", "--decide", "user",
             "--opciones", "sí||no"])
    assert r.returncode == 0, r.stderr
    p = home / "wiki/preguntas/monorepo.md"
    assert "opciones: [sí, no]" in p.read_text()
    assert run(["question", "close", "--slug", "monorepo"]).returncode == 0
    assert "status: respondida" in p.read_text()
    assert run(["question", "open", "--project", "acme-api"]).returncode == 2
    r = run(["offer", "--project", "acme-api", "--cliente", "acme", "--title", "Web", "--status",
             "enviada", "--importe", "800"])
    assert r.returncode == 0, r.stderr
    assert "importe: 800" in (home / "wiki/ofertas/web.md").read_text()


def test_cli_offer_drafts_dry_run_then_apply(home):
    _qo_schema(home)
    core.save_full("acme-api", "presupuesto", agent="test", orgs=["Nova"],
                   money=[{"kind": "quote", "status": "sent", "ref": "p.pdf", "amount": 500}])
    r = run(["offer", "drafts"])
    assert r.returncode == 0 and "(dry-run) 1 borrador" in r.stdout
    assert not (home / "wiki/staging/drafts").exists()
    r = run(["offer", "drafts", "--apply", "--json"])
    assert [d["cliente"] for d in json.loads(r.stdout)["drafts"]] == ["nova"]
    assert len(list((home / "wiki/staging/drafts").glob("*.md"))) == 1
    assert "no hay ofertas nuevas" in run(["offer", "drafts", "--apply"]).stdout
    assert len(list((home / "wiki/staging/drafts").glob("*.md"))) == 1
