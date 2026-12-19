"""memory-boost CLI: the same operations as the MCP tools, plus `init`, `index`,
`serve` and the harness hook. The hook path imports only the stdlib so session
start stays instant.

Contract for agents: data on stdout, warnings and errors on stderr, `--json` on
every reading command (always with a "version" field), exit 0 = stdout is
trustworthy, 1 = nothing found / nothing to read, 2 = usage or invalid input."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sys
from importlib import resources
from pathlib import Path

from memory_boost import __version__, core, semantic

JSON_VERSION = 1
EXIT_NOT_FOUND = 1
EXIT_USAGE = 2

EXAMPLES = """\
examples:
  memory-boost init --example                 seed a sample wiki + synthetic transcripts
  memory-boost drift                          what in the wiki expired, went silent or was never written
  memory-boost friction --since 7d            setup friction from saved sessions, grouped by cause
  memory-boost mine --since 7d                digest of your local Claude Code transcripts (aggregates)
  memory-boost brief --project acme-api       what an agent gets at session start (add --json)
  memory-boost recall "retry jobs" --json     full-text search, machine-readable
  memory-boost lessons --project acme-api     lessons from *other* projects that apply here
  memory-boost page queue-in-postgres         print a page; exit 1 if it does not exist
  memory-boost check --all                    validate every wiki page against wiki/_schema.json
  memory-boost serve --http --port 8765       MCP over streamable HTTP at http://127.0.0.1:8765/mcp

exit codes: 0 ok · 1 not found / nothing to read · 2 usage or invalid input
"""


def _json_out(obj) -> None:
    """Every JSON result carries the schema version so agents can pin it."""
    if isinstance(obj, list):
        obj = {"results": obj}
    print(json.dumps({"version": JSON_VERSION, **obj}, ensure_ascii=False, indent=2,
                     default=lambda v: sorted(v) if isinstance(v, set) else str(v)))


def _fail(msg: str, fix: str | None = None, code: int = EXIT_NOT_FOUND) -> None:
    print(f"error: {msg}", file=sys.stderr)
    if fix:
        print(f"fix: {fix}", file=sys.stderr)
    sys.exit(code)


def _warn(msg: str) -> None:
    print(f"warning: {msg}", file=sys.stderr)


def _hook_envelope(text: str) -> str:
    return json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                              "additionalContext": text}}, ensure_ascii=False)


def session_start_payload(event: dict) -> str | None:
    """Text to inject for a SessionStart event ({cwd, session_id, source}).
    After a compaction the brief is already in the summary: only the exact
    checkpoint of this session is missing, so that is all we inject."""
    cwd = event.get("cwd") or str(Path.cwd())
    sid = event.get("session_id") or None
    source = event.get("source")
    project = core.resolve_project(cwd)
    # A cwd with no project (~/code) still finds the checkpoint its agent wrote.
    hit = None if project or not sid else core.find_checkpoint_by_sid(sid)
    ckpt_project = project or (hit[0] if hit else None)
    if source == "compact":
        return core.resume_text(ckpt_project, sid) if ckpt_project else None

    own = core.load_checkpoint(ckpt_project, sid) if ckpt_project and sid else None
    if own and own.get("status") == "done" and source == "resume":
        # Reopened with --resume/--continue: the session is alive again, so it is no longer
        # a «last closure» for others and it gets its own state back.
        own = core.write_checkpoint(ckpt_project, sid, dict(own, status="active"))

    result = core.brief(cwd)
    text = result["text"]
    # /clear may keep the session id: then this session's own closure is the one wanted.
    exclude = None if source == "clear" else sid
    if closures := core.recent_closures(project, exclude_sid=exclude, pane=core.terminal_id()):
        # First, so the brief's truncation never hides where the last session left off.
        text = core.format_closures(closures) + "\n\n" + text
    if sid:
        text += (f"\n\ncheckpoint_session={sid} — after each milestone call memory_checkpoint("
                 "project, session_id=this, task, done, next_step, files); it survives compaction "
                 "and parallel sessions can see it.")
    if ckpt_project:
        if own and own.get("status") != "done":
            text += "\n\n" + core.resume_text(ckpt_project, sid, budget=900)
        else:
            others = [c for c in core.list_checkpoints(ckpt_project) if c["session_id"] != sid]
            if others:
                text += "\n\nOther active sessions on this project:\n" + "\n".join(
                    core.format_other_sessions(others))
    return text


SCHEMA_REJECT = ("memory-boost: la página no cumple el esquema (wiki/_schema.json). "
                 "Corrige y vuelve a escribir:")
CHECK_SKIP_FILES = ("log.md", "log-archive.md", "index.md")


def _checkable(path: Path, wiki: Path) -> bool:
    """A wiki page `check` validates: .md inside a type folder (root files such as
    SCHEMA.md or log.md are docs, not pages), not in staging/, no `_*` part."""
    try:
        parts = path.relative_to(wiki).parts
    except ValueError:
        return path.suffix == ".md"  # outside the wiki: the caller asked for it explicitly
    if len(parts) < 2 or path.suffix != ".md" or parts[0] == "staging" or path.name in CHECK_SKIP_FILES:
        return False
    return not any(part.startswith("_") for part in parts)


def check_paths(paths: list[Path], wiki: Path) -> tuple[list[str], int]:
    """(errors, pages checked) for `paths` (files or directories) against the wiki schema."""
    from memory_boost import schema
    sch = schema.load_schema(wiki)
    files: list[Path] = []
    for p in paths:
        if p.is_dir():
            files += [f for f in sorted(p.rglob("*.md")) if _checkable(f, wiki)]
        else:
            files.append(p)
    clients = schema.client_index(sch, wiki)  # once per call: every page reuses it
    errors = [e for f in files for e in schema.check_page(f, sch, wiki, clients)]
    return errors, len(files)


def cmd_check(args):
    wiki = core.wiki_dir().resolve()
    if args.all:
        paths = [wiki]
    elif args.paths:
        paths = [Path(p).expanduser().resolve() for p in args.paths]
    else:
        raise ValueError("nothing to check: give page paths or --all")
    errors, checked = check_paths(paths, wiki)
    if args.json:
        _json_out({"errors": errors, "checked": checked})
    else:
        for e in errors:
            print(e)
    if errors:
        sys.exit(EXIT_NOT_FOUND)


def post_write_errors(event: dict) -> list[str]:
    """Schema errors of the page a Write/Edit just touched; [] if it is not a checkable wiki page."""
    raw = (event.get("tool_input") or {}).get("file_path")
    if not raw:
        return []
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path(event.get("cwd") or Path.cwd()) / path
    path, wiki = path.resolve(), core.wiki_dir().resolve()
    if not path.is_relative_to(wiki) or not path.is_file() or not _checkable(path, wiki):
        return []
    return check_paths([path], wiki)[0]


def cmd_hook(args):
    # A hook must never block or break the session: any failure -> no output, exit 0.
    if args.event == "post-write":
        try:
            event = json.loads(sys.stdin.read() or "{}")
            if not isinstance(event, dict):
                raise ValueError("hook payload is not a JSON object")
            errors = post_write_errors(event)
        except Exception as e:  # noqa: BLE001 — our own bug must not block the agent's work
            print(f"memory-boost hook post-write: aviso, no se pudo validar ({e})", file=sys.stderr)
            return
        if errors:
            print("\n".join([SCHEMA_REJECT, *errors]), file=sys.stderr)
            sys.exit(EXIT_USAGE)
        return
    try:
        raw = sys.stdin.read()
        try:
            event = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError as e:
            raise ValueError(f"invalid hook payload (expected the harness event JSON): {e}") from e
        if args.event in ("stop", "pre-compact", "session-end"):
            from memory_boost import autosave
            autosave.autosave(event, args.event)
            return  # Stop/PreCompact/SessionEnd stdout is parsed by the harness: print nothing
        text = session_start_payload(event)
    except Exception as e:  # noqa: BLE001 — logged to stderr, never raised into the harness
        print(f"memory-boost hook: {e}", file=sys.stderr)
        return
    if text:
        print(_hook_envelope(text) if args.format == "claude" else text)


def cmd_init(args):
    home = core.home()
    wiki = core.wiki_dir()
    if args.example:
        if any(wiki.glob("**/*.md")):
            _fail(f"{wiki} is not empty; --example only seeds an empty wiki",
                  fix="memory-boost init   # without --example", code=EXIT_USAGE)
        src = resources.files("memory_boost") / "example_wiki"
        with resources.as_file(src) as p:
            shutil.copytree(p, wiki, dirs_exist_ok=True)
        src = resources.files("memory_boost") / "example_transcripts"
        with resources.as_file(src) as p:
            shutil.copytree(p, home / "example_transcripts", dirs_exist_ok=True)
    for sub in ("projects", "decisions", "concepts", "context"):
        (wiki / sub).mkdir(parents=True, exist_ok=True)
    (wiki / "log.md").touch()
    print(f"memory home: {home}\nwiki:        {wiki}")
    if args.example:
        print(f"next:        memory-boost drift\n"
              f"             memory-boost mine --root {home / 'example_transcripts'}")


PROGRESS_EVERY = 128  # chunks between progress lines when stderr is not a terminal


def _embed_progress(done: int, total: int) -> None:
    """Embedding progress on stderr: one rewritten line on a TTY, a line every PROGRESS_EVERY otherwise."""
    msg = f"embedding {done}/{total} chunks…"
    if sys.stderr.isatty():
        print(f"\r{msg}", end="\n" if done == total else "", file=sys.stderr, flush=True)
    elif done == total or done // PROGRESS_EVERY > (done - semantic.BATCH) // PROGRESS_EVERY:
        print(msg, file=sys.stderr, flush=True)


def cmd_brief(args):
    result = core.brief(args.project or args.cwd or str(Path.cwd()), budget=args.budget)
    _json_out(result) if args.json else print(result["text"])


def cmd_recall(args):
    semantic.on_progress = _embed_progress
    results = core.recall(args.query, project=args.project, limit=args.limit,
                          include_historic=args.include_historic, mode=args.mode)
    if args.json:
        _json_out(results)
        return
    if not results:
        _fail(f"no results for {args.query!r}",
              fix="memory-boost recall <fewer words>   # or --include-historic")
    for r in results:
        print(f"[{r['kind']} | {r['date'] or '?'} | {r['freshness']}] {r['ref']} — {r['extract']}")


def cmd_page(args):
    found = core.page_path(args.name)
    if not found:
        _fail(f"page '{args.name}' not found", fix="memory-boost recall <words from the title>")
    text = core.get_page(args.name, args.section)
    if args.section and text.startswith("(section '"):
        _fail(text.strip("()"), fix=f"memory-boost page {args.name}   # whole page")
    if args.json:
        _json_out({"name": args.name, "kind": found[0], "section": args.section, "text": text})
    else:
        print(text)


SAVE_FIELDS = ("pending", "drops", "decisions", "deadlines", "orgs", "touches", "uses",
               "billable", "money", "stated", "friction")


def _json_arg(value: str | None):
    """A JSON value given inline, or as @path to a file that holds it. None passes through."""
    if value is None:
        return None
    if value.startswith("@"):
        try:
            value = Path(value[1:]).expanduser().read_text(encoding="utf-8")
        except OSError as e:
            raise ValueError(f"cannot read {value[1:]}: {e.strerror}") from e
    try:
        return json.loads(value)
    except json.JSONDecodeError as e:
        raise ValueError(f"invalid JSON: {e}") from e


def _csv(v):
    return [x.strip() for x in v.split(",") if x.strip()] if v else None


def cmd_save(args):
    fields = _json_arg(args.fields_json) or {}
    if not isinstance(fields, dict):
        raise ValueError("--fields-json must be a JSON object")
    unknown = sorted(set(fields) - set(SAVE_FIELDS))
    if unknown:
        raise ValueError(f"--fields-json has unknown keys: {', '.join(unknown)} "
                         f"(allowed: {', '.join(SAVE_FIELDS)})")
    if args.pending is not None and "pending" in fields:
        raise ValueError("pending given twice: use --pending or pending in --fields-json, not both")
    pending = args.pending if args.pending is not None else fields.pop("pending", None)
    out = core.save_full(args.project, args.action, detail=args.detail, result=args.result,
                         agent=args.agent, pending=pending,
                         session=_json_arg(args.session_json), metrics=_json_arg(args.metrics_json),
                         outcome=args.outcome, closes=_csv(args.closes), **fields)
    print(core.save_summary(args.action, out))


def _pending_line(p: dict) -> str:
    tail = [str(p.get("owner") or "")]
    if p.get("waiting_on"):
        tail.append(str(p["waiting_on"]))
    if p.get("due"):
        tail.append(f"due {p['due']}")
    if p.get("done_check"):
        tail.append(f"check: {p['done_check']}")
    text = " ".join(str(p.get("text") or "").split())
    line = f"[{p['id']}|s{p['severity']}|{(p.get('created') or '')[:10]}] {text} ({', '.join(tail)})"
    return line + (" — still open?" if p.get("stale") else "")


def cmd_pending(args):
    items = core.open_pending(args.project)
    if args.json:
        _json_out(items)
        return
    if not items:
        _fail("no open pending items" + (f" for {core.norm_project(args.project)}" if args.project else ""))
    for p in items:
        print(_pending_line(p))


def cmd_shelf(args):
    print(core.shelf(args.text, page=args.to, project=args.project)["line"])


def _split(v):
    return [x.strip() for x in v.split("||") if x.strip()] if v else None


def cmd_checkpoint(args):
    c = core.save_checkpoint(args.project, args.session, args.task, agent=args.agent,
                             done=_split(args.done), next_step=args.next, files=_split(args.files),
                             notes=_split(args.notes), status=args.status,
                             plan_ref=args.plan_ref, replace_done=args.replace_done)
    print(f"checkpoint: {c['project']} | {c['session_id']} | {c['status']} | done={len(c['done'])}")


def cmd_resume(args):
    if args.json:
        own = core.load_checkpoint(args.project, args.session) if args.session else None
        others = [c for c in core.list_checkpoints(args.project) if c["session_id"] != args.session]
        _json_out({"project": args.project, "checkpoint": own, "others": others})
    else:
        print(core.resume_text(args.project, args.session, budget=args.budget))


def cmd_checkpoints(args):
    items = core.list_checkpoints(args.project, include_done=args.all)
    if args.json:
        _json_out(items)
        return
    for c in items:
        print(f"[{c['project']} | {c['agent']} | {c['status']} | {c['updated'][:16]}] "
              f"{c['session_id']}: {c['task']}")


def cmd_index(args):
    semantic.on_progress = _embed_progress
    stats = core.refresh_index(force=args.rebuild)
    for w in stats.pop("warnings"):
        _warn(w)
    _json_out(stats)


def cmd_drift(args):
    from memory_boost import drift
    wiki = core.wiki_dir()
    if not wiki.is_dir():
        _fail(f"wiki directory {wiki} does not exist", fix="memory-boost init --example")
    report = drift.drift_report()
    if args.json:
        _json_out(report)
    elif args.project:
        print("\n".join(drift.for_project(args.project, n=50)) or "(nothing drifted)")
    else:
        print(drift.format_report(report), end="")


def cmd_board(args):
    from memory_boost import board
    if not core.wiki_dir().is_dir():
        _fail(f"wiki directory {core.wiki_dir()} does not exist", fix="memory-boost init --example")
    rows = board.sort_rows(board.compute_board(), args.sort)
    if args.pending and (args.json or args.plain or not sys.stdout.isatty()):
        items = board.rank_pending(rows, limit=args.limit, per_project=args.per_project)
        if args.json:
            _json_out(items)
        else:
            print(board.format_pending(items), end="")
    elif args.json:
        _json_out(rows)
    elif args.line:
        print(board.format_line(rows))
    elif args.plain or not sys.stdout.isatty():
        print(board.format_plain(rows, args.limit), end="")
    elif msg := board.run_tui(rows, args.sort, args.cmd, pending=args.pending, review=args.review,
                              execute=args.execute):
        print(msg)


def _since(window: str | None) -> str | None:
    """'7d' -> the ISO date 7 days before today; None stays None."""
    if not window:
        return None
    days = window.rstrip("d")
    if not days.isdigit():
        raise ValueError(f"window must look like 7d or 30d, not {window!r}")
    return (dt.date.fromisoformat(core._today()) - dt.timedelta(days=int(days))).isoformat()


def cmd_mine(args):
    from memory_boost import mine
    roots = [Path(r).expanduser() for r in args.root] if args.root else mine.transcript_roots()
    missing = [r for r in roots if not r.is_dir()]
    for r in missing:
        _warn(f"transcript root {r} does not exist")
    if len(missing) == len(roots):
        _fail("no transcript directory to read",
              fix="memory-boost mine --root ~/.claude/projects   # or set MEMORY_BOOST_TRANSCRIPTS")
    since = _since(args.since)
    agg = mine.aggregate(mine.scan(roots, since=since, min_turns=args.min_turns))
    if args.json:
        _json_out(agg)
    else:
        print(mine.format_digest(agg, since), end="")


def cmd_lessons(args):
    from memory_boost import lessons
    found = lessons.lessons_for(args.project, limit=args.limit) if args.project else lessons.all_lessons()
    if args.json:
        _json_out(found)
        return
    if args.project:
        print("\n".join(lessons.format_lessons(found)) or f"(no lessons match {args.project})")
    else:
        for lesson in found:
            print(f"{lesson['name']} [{', '.join(sorted(lesson['applies_when']))}] "
                  f"from {lesson['learned_on'] or '?'} — {lesson['summary'][:100]}")


def cmd_lesson(args):
    from memory_boost import lessons
    body = args.body if args.body != "-" else sys.stdin.read()
    p = lessons.save_lesson(args.name, args.title, args.applies_when.split(","), body,
                            learned_on=args.learned_on, cue=args.cue, evidence=args.evidence,
                            confidence=args.confidence, scope=args.scope)
    print(f"lesson saved: {p}")


def cmd_question(args):
    if args.action == "open":
        missing = [f"--{n}" for n in ("project", "title", "decide") if not getattr(args, n)]
        if missing:
            raise ValueError(f"question open needs {', '.join(missing)}")
        body = sys.stdin.read() if args.body == "-" else (args.body or "")
        opciones = [o.strip() for o in (args.opciones or "").split("||") if o.strip()]
        p = core.save_question(args.project, args.title, args.decide, opciones=opciones or None,
                               postura=args.postura, body=body, scope=args.scope)
        print(f"question opened: {p}")
        return
    if not args.slug:
        raise ValueError("question close needs --slug")
    p = core.close_question(args.slug, status=args.status or "respondida", resuelta_por=args.resuelta_por)
    print(f"question closed: {p}")


def cmd_offer(args):
    if args.action == "drafts":
        drafts = core.offer_drafts(apply=args.apply)
        if args.json:
            _json_out({"applied": args.apply, "drafts": drafts})
        else:
            print(core.format_offer_drafts(drafts, args.apply), end="")
        return
    if args.apply:
        raise ValueError("--apply only applies to 'offer drafts'")
    missing = [f"--{n}" for n in ("project", "cliente", "title", "status") if not getattr(args, n)]
    if missing:
        raise ValueError(f"offer needs {', '.join(missing)}")
    body = sys.stdin.read() if args.body == "-" else (args.body or "")
    p = core.save_offer(args.project, args.cliente, args.title, args.status, importe=args.importe,
                        moneda=args.moneda, resultado=args.resultado, evidencia=args.evidencia,
                        aprendizaje=args.aprendizaje, body=body)
    print(f"offer saved: {p}")


def cmd_friction(args):
    from memory_boost import friction
    report = friction.report(since=_since(args.since), project=args.project, top=args.top)
    if args.json:
        _json_out(report)
    else:
        print(friction.format_report(report), end="")


def cmd_reflect(args):
    from memory_boost import reflect
    res = reflect.reflect_candidates(since=_since(args.since), min_sessions=args.min_sessions,
                                     min_projects=args.min_projects)
    if args.apply:
        reflect.apply_candidates(res)
    if args.json:
        _json_out(res)
    else:
        print(reflect.format_reflection(res), end="")


def cmd_staging(args):
    from memory_boost import staging
    if args.action == "merge":
        res = staging.merge(dry_run=args.dry_run)
        if args.json:
            _json_out(res)
        else:
            print(staging.format_merge(res), end="")
        if res["rejected"] or res["conflicts"]:
            sys.exit(EXIT_NOT_FOUND)
        return
    if args.dry_run:
        raise ValueError("--dry-run only applies to 'staging merge'")
    items = staging.list_pending()
    if args.json:
        _json_out(items)
    else:
        print(staging.format_list(items), end="")


def cmd_serve(args):
    from memory_boost.server import main as serve  # imports `mcp` only when serving
    serve(http=args.http, host=args.host, port=args.port)


def _port(value: str) -> int:
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"port must be 1-65535, got {port}")
    return port


def _json_flag(s: argparse.ArgumentParser) -> None:
    s.add_argument("--json", action="store_true", help="machine-readable output (with 'version')")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="memory-boost",
                                description="Memory that reviews itself: a markdown wiki for coding "
                                            "agents, plus drift reports and session digests.",
                                epilog=EXAMPLES, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create the memory home (MEMORY_BOOST_HOME)")
    s.add_argument("--example", action="store_true",
                   help="seed an empty wiki with the example wiki and four synthetic transcripts")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("serve", help="run the MCP server (stdio, or streamable HTTP with --http)")
    s.add_argument("--http", action="store_true",
                   help="serve streamable HTTP (stateless, JSON responses) at http://HOST:PORT/mcp")
    s.add_argument("--host", default="127.0.0.1", help="bind address with --http (default: 127.0.0.1)")
    s.add_argument("--port", type=_port, default=8765, help="port with --http (default: 8765)")
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("hook", help="harness hook entry point (reads the event JSON on stdin)")
    s.add_argument("event", choices=["session-start", "stop", "pre-compact", "session-end", "post-write"],
                   help="stop/pre-compact/session-end write an automatic checkpoint from the transcript (no LLM); "
                        "post-write validates a written wiki page (exit 2 + errors on stderr)")
    s.add_argument("--format", choices=["claude", "text"], default="claude",
                   help="claude = hookSpecificOutput envelope; text = plain context")
    s.set_defaults(func=cmd_hook)

    s = sub.add_parser("check", help="validate wiki pages against wiki/_schema.json (exit 1 on errors)")
    s.add_argument("paths", nargs="*", metavar="PATH", help="page files or directories to validate")
    s.add_argument("--all", action="store_true",
                   help="the whole wiki (skips log.md, index.md, staging/ and _* files)")
    s.add_argument("--json", action="store_true", help='{"errors": [...], "checked": N} (with version)')
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("brief", help="orientation for a project or directory (what the hook injects)")
    s.add_argument("--project", default=None, help="project slug; default: resolve from --cwd")
    s.add_argument("--cwd", default=None, help="directory to resolve the project from (default: .)")
    s.add_argument("--budget", type=int, default=None,
                   help="approximate size in characters (default: wiki/_schema.json \"brief\" or 1200)")
    _json_flag(s)
    s.set_defaults(func=cmd_brief)

    s = sub.add_parser("recall", help="full-text search over the wiki and log")
    s.add_argument("query", help="words to search (FTS5 syntax allowed)")
    s.add_argument("--project", default=None, help="restrict to one project")
    s.add_argument("--limit", type=int, default=8, help="max results")
    s.add_argument("--include-historic", action="store_true",
                   help="also return historic / superseded pages")
    s.add_argument("--mode", choices=core.RECALL_MODES, default=None,
                   help="fts | semantic | hybrid (default: MEMORY_BOOST_RECALL_MODE, else hybrid when on)")
    _json_flag(s)
    s.set_defaults(func=cmd_recall)

    s = sub.add_parser("page", help="print a wiki page or one section (exit 1 if missing)")
    s.add_argument("name", help="page slug, e.g. acme-api or queue-in-postgres")
    s.add_argument("--section", default=None, help="only this section (by title)")
    _json_flag(s)
    s.set_defaults(func=cmd_page)

    s = sub.add_parser("save", help="record a session event + log.md entry")
    s.add_argument("--project", required=True, help="project slug")
    s.add_argument("--action", required=True, help="one line: what was done")
    s.add_argument("--agent", default="cli", help="who did it (default: cli)")
    s.add_argument("--result", default="ok", help="ok | partial | failed")
    s.add_argument("--detail", default=None, help="longer markdown detail")
    s.add_argument("--pending", default=None, help="what is left to do (text, split on ';')")
    s.add_argument("--outcome", default=None, choices=core.OUTCOMES,
                   help="how the session ended: " + " | ".join(core.OUTCOMES))
    s.add_argument("--closes", default=None, help="pending ids this session finished, comma-separated")
    s.add_argument("--session-json", default=None, help="session block as JSON, or @file")
    s.add_argument("--metrics-json", default=None, help="metrics block as JSON, or @file")
    s.add_argument("--fields-json", default=None,
                   help="JSON object with any of: " + ", ".join(SAVE_FIELDS) + " (or @file); "
                        "pending here is a list of objects")
    s.set_defaults(func=cmd_save)

    s = sub.add_parser("pending", help="open pending items (closes and drops applied)")
    s.add_argument("--project", default=None, help="only this project")
    _json_flag(s)
    s.set_defaults(func=cmd_pending)

    s = sub.add_parser("shelf", help="park a dated one-line idea in a wiki page without reading it")
    s.add_argument("text", help="the idea (newlines are flattened)")
    s.add_argument("--to", default="concepts/idea-shelf",
                   help="page as <concepts|projects|decisions>/<name> (default: concepts/idea-shelf)")
    s.add_argument("--project", default=None, help="tag the line with a project")
    s.set_defaults(func=cmd_shelf)

    s = sub.add_parser("checkpoint", help="save/merge a session checkpoint (lists split by '||')")
    s.add_argument("--project", required=True, help="project slug")
    s.add_argument("--session", required=True, help="session id (from the hook)")
    s.add_argument("--task", required=True, help="what this session is doing")
    s.add_argument("--agent", default="cli", help="who is working (default: cli)")
    s.add_argument("--done", default=None, help="steps done, split by '||'")
    s.add_argument("--next", default=None, help="the next step")
    s.add_argument("--files", default=None, help="files touched, split by '||'")
    s.add_argument("--notes", default=None, help="notes, split by '||'")
    s.add_argument("--status", default="active", choices=core.CHECKPOINT_STATUSES)
    s.add_argument("--plan-ref", default=None, help="path or URL of the plan")
    s.add_argument("--replace-done", action="store_true", help="replace the done list instead of merging")
    s.set_defaults(func=cmd_checkpoint)

    s = sub.add_parser("resume", help="print a session checkpoint + other active sessions")
    s.add_argument("--project", required=True, help="project slug")
    s.add_argument("--session", default=None, help="session id; omit for others only")
    s.add_argument("--budget", type=int, default=1200, help="approximate size in characters")
    _json_flag(s)
    s.set_defaults(func=cmd_resume)

    s = sub.add_parser("checkpoints", help="list active checkpoints")
    s.add_argument("--project", default=None, help="restrict to one project")
    s.add_argument("--all", action="store_true", help="include finished ones")
    _json_flag(s)
    s.set_defaults(func=cmd_checkpoints)

    s = sub.add_parser("drift", help="what in the wiki is stale, silent or never written down")
    s.add_argument("--project", default=None, help="only this project's findings, as bullet lines")
    _json_flag(s)
    s.set_defaults(func=cmd_drift)

    s = sub.add_parser("board", help="every project ranked by focus, recency or priority (TUI)")
    s.add_argument("--sort", choices=("focus", "recent", "priority"), default="focus")
    s.add_argument("--plain", action="store_true", help="print a table instead of the TUI")
    s.add_argument("--line", action="store_true", help="one line for a status bar")
    s.add_argument("--limit", type=int, default=15, help="rows in --plain")
    s.add_argument("--cmd", default="claude", help="command Enter runs in the project's repo")
    s.add_argument("--pending", action="store_true",
                   help="open pending items of every project, ranked (TUI opens on that view)")
    s.add_argument("--review", metavar="CMD",
                   help="P in the pending view runs CMD <selection.json> in a new herdr tab")
    s.add_argument("--execute", metavar="CMD",
                   help="E in the pending view runs CMD <selection.json> with the agent-owned items picked")
    s.add_argument("--per-project", type=int, default=3,
                   help="max items per project with --pending (0 = all)")
    _json_flag(s)
    s.set_defaults(func=cmd_board)

    s = sub.add_parser("mine", help="digest of your local agent transcripts (aggregates only)")
    s.add_argument("--root", action="append", default=None,
                   help="transcript directory (repeatable; default MEMORY_BOOST_TRANSCRIPTS "
                        "or ~/.claude/projects)")
    s.add_argument("--since", default=None, help="only sessions newer than e.g. 7d, 30d")
    s.add_argument("--min-turns", type=int, default=20, help="ignore shorter sessions")
    _json_flag(s)
    s.set_defaults(func=cmd_mine)

    s = sub.add_parser("lessons", help="list lessons, or those that apply to a project")
    s.add_argument("--project", default=None, help="lessons from other projects matching its tags")
    s.add_argument("--limit", type=int, default=3, help="max lessons with --project")
    _json_flag(s)
    s.set_defaults(func=cmd_lessons)

    s = sub.add_parser("lesson", help="record a lesson that travels to other projects")
    s.add_argument("--name", required=True, help="slug, e.g. retry-jobs-idempotently")
    s.add_argument("--title", required=True, help="one imperative line")
    s.add_argument("--applies-when", required=True, help="comma-separated tags")
    s.add_argument("--learned-on", default=None, help="project slug it was learned on")
    s.add_argument("--body", required=True, help="markdown body, or - for stdin")
    s.add_argument("--cue", default=None, help="the shape of situation it fires on")
    s.add_argument("--evidence", default=None, help="the observed contrast it rests on")
    s.add_argument("--confidence", default=None, choices=("high", "medium", "low"),
                   help="only with --evidence")
    s.add_argument("--scope", default="transferible",
                   help="transferible | personal | cliente:<slug> (default: transferible)")
    s.set_defaults(func=cmd_lesson)

    s = sub.add_parser("question",
                       help="open or close a question (wiki/preguntas/; type pregunta in _schema.json)")
    s.add_argument("action", choices=("open", "close"))
    s.add_argument("--project", default=None, help="open: project slug")
    s.add_argument("--title", default=None, help="open: the question, one line")
    s.add_argument("--decide", default=None, help="open: who answers (e.g. user | agent | client)")
    s.add_argument("--opciones", default=None, help="open: options split by '||' (optional)")
    s.add_argument("--postura", default=None, help="open: the agent's current leaning (optional)")
    s.add_argument("--body", default=None, help="open: markdown body, or - for stdin")
    s.add_argument("--scope", default=None, help="open: default the project's scope")
    s.add_argument("--slug", default=None, help="close: the question's slug")
    s.add_argument("--status", default=None, choices=core.QUESTION_CLOSE_STATUSES,
                   help="close: respondida (default) | descartada")
    s.add_argument("--resuelta-por", default=None, help="close: decision slug that answers it")
    s.set_defaults(func=cmd_question)

    s = sub.add_parser("offer",
                       help="record an offer (wiki/ofertas/), or 'offer drafts' from money/quote events")
    s.add_argument("action", nargs="?", choices=("save", "drafts"), default="save",
                   help="save (default): write one offer; drafts: propose offers from events (dry-run)")
    s.add_argument("--project", default=None)
    s.add_argument("--cliente", default=None, help="client slug (scope cliente:<slug>)")
    s.add_argument("--title", default=None)
    s.add_argument("--status", default=None, help="e.g. borrador | enviada | aceptada | rechazada | caducada")
    s.add_argument("--importe", type=float, default=None)
    s.add_argument("--moneda", default="EUR")
    s.add_argument("--resultado", default=None)
    s.add_argument("--evidencia", default=None)
    s.add_argument("--aprendizaje", default=None)
    s.add_argument("--body", default=None, help="markdown body, or - for stdin")
    s.add_argument("--apply", action="store_true", help="drafts: write them into wiki/staging/drafts/")
    _json_flag(s)
    s.set_defaults(func=cmd_offer)

    s = sub.add_parser("friction", help="setup friction logged by sessions, grouped by cause")
    s.add_argument("--since", default="7d", help="window, e.g. 7d, 30d (default 7d)")
    s.add_argument("--project", default=None, help="only this project")
    s.add_argument("--top", type=int, default=3, help="max proposals (default 3)")
    _json_flag(s)
    s.set_defaults(func=cmd_friction)

    s = sub.add_parser("reflect",
                       help="distill recurring friction/drops into lesson drafts (dry-run by default)")
    s.add_argument("--since", default=None, help="window, e.g. 14d, 30d")
    s.add_argument("--min-projects", type=int, default=2, help="min affected projects (default 2)")
    s.add_argument("--min-sessions", type=int, default=2, help="min sessions with fix (default 2)")
    s.add_argument("--apply", action="store_true", help="write lesson drafts into wiki/concepts/")
    _json_flag(s)
    s.set_defaults(func=cmd_reflect)

    s = sub.add_parser("staging", help="queue of non-interactive agents' pages (wiki/staging/<agent>/)")
    s.add_argument("action", choices=("list", "merge"),
                   help="list: pending pages; merge: validate and move them into the wiki")
    s.add_argument("--dry-run", action="store_true", help="merge: report only, move/write nothing")
    _json_flag(s)
    s.set_defaults(func=cmd_staging)

    s = sub.add_parser("index", help="refresh the search index (automatic on recall)")
    s.add_argument("--rebuild", action="store_true", help="drop and rebuild from scratch")
    s.add_argument("--json", action="store_true", help="(always JSON; accepted for symmetry)")
    s.set_defaults(func=cmd_index)
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except ValueError as e:
        _fail(str(e), fix="memory-boost <command> --help", code=EXIT_USAGE)


if __name__ == "__main__":
    main()
