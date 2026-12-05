"""Board: every project ranked by where your attention actually is.

focus    = (10 + 3*streak) * e^(-days/5) + 2*prod   — recent, sustained work
urgency  = 4*blocked + 2*sev1 + sev2 + stale_open + 0.5*pending — what is on fire
board    = focus * (1 + urgency/10)                  — urgency amplifies focus, never replaces it
pending  = sev_weight * (0.5 + focus/10), x0.3 if waiting — one cross-project to-do list
urgency reads v2 `outcome`/`severity` when events carry `schema: memory-boost/session@2`.

A critical bug in a project you have not touched in two months scores below a minor
one in the project you have worked on four days running. Pure stdlib; the TUI in
run_tui() imports textual lazily (pip install 'memory-boost[board]')."""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import textwrap
from pathlib import Path

from memory_boost import core, drift

SORTS = ("focus", "recent", "priority")
SPARK_DAYS = 14
SPARK = " ▁▂▃▄▅▆▇█"
REPO_RE = re.compile(r"^\*\*Repo[^*]*:\*\*\s*`((?:~|/)[^`]+)`", re.MULTILINE)
PENDING_PREFIX = "- pending:"
SCHEMA_V2 = "memory-boost/session@2"
BLOCKING_OUTCOMES = frozenset({"blocked", "waiting"})
ITEM_KEYS = ("id", "text", "severity", "owner", "waiting_on")
ORIGIN_KEYS = ("created", "origin", "origin_agent")
SEV_WEIGHT = {1: 9, 2: 3, 3: 1}
WAITING_OWNERS = ("client", "third_party")
BUCKETS = {"user": "Te toca a ti", "agent": "Lo puede hacer un agente", "waiting": "Esperando a otros"}
BUCKET_LIMITS = {"user": 12, "agent": 8, "waiting": 0}
DORMANT_DAYS = 30
WAITING_FACTOR = 0.3


def _date(s: str) -> dt.date:
    return dt.date.fromisoformat(s[:10])


def _streak(dates: set[str]) -> int:
    """Consecutive calendar days ending at the most recent active day."""
    if not dates:
        return 0
    d, n = _date(max(dates)), 0
    while d.isoformat() in dates:
        n, d = n + 1, d - dt.timedelta(days=1)
    return n


def _sparkline(counts: list[int]) -> str:
    top = max(counts) or 1
    return "".join(SPARK[0] if c == 0 else SPARK[max(1, round(c / top * 8))] for c in counts)


def _repo(slug: str, page_text: str, aliases: dict) -> str | None:
    if m := REPO_RE.search(page_text):
        p = Path(m.group(1)).expanduser()
        if p.is_dir():
            return str(p)
    root = Path(os.environ.get("MEMORY_BOOST_CODE_ROOT", "~/code")).expanduser()
    names = [slug, slug.replace("-", "_")] + [k for k, v in aliases.items() if v == slug]
    return next((str(root / n) for n in names if (root / n).is_dir()), None)


def _v2_events() -> list[dict]:
    """Schema v2 session events from events/ and sessions/, deduplicated, oldest first."""
    paths = list(core.events_dir().glob("*/*.jsonl")) + list((core.home() / "sessions").glob("*/*.jsonl"))
    seen: set[tuple] = set()
    out: list[dict] = []
    for p in paths:
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(ev, dict) or ev.get("schema") != SCHEMA_V2:
                continue
            key = (ev.get("ts"), ev.get("agent"), ev.get("project"), ev.get("action"))
            if key in seen:
                continue
            seen.add(key)
            out.append(ev)
    return sorted(out, key=lambda ev: str(ev.get("ts") or ""))


def _open_pending(events: list[dict]) -> dict[str, list[dict]]:
    """Per project, the pending items no later event closed or dropped (closes/drops span projects)."""
    created: dict[str, tuple[str, dict]] = {}
    gone: set[str] = set()
    for ev in events:
        slug = core.norm_project(ev.get("project") or "")
        origin = {"created": str(ev.get("date_local") or ev.get("ts") or "")[:10],
                  "origin": ev.get("action") or "", "origin_agent": ev.get("agent") or ""}
        for it in ev.get("pending") or []:
            if isinstance(it, dict) and it.get("id"):
                created[it["id"]] = (slug, {**it, **origin})
        gone.update(ev.get("closes") or [])
        gone.update(d["id"] for d in ev.get("drops") or [] if isinstance(d, dict) and d.get("id"))
    out: dict[str, list[dict]] = {}
    for iid, (slug, it) in created.items():
        if iid not in gone:
            out.setdefault(slug, []).append({k: it.get(k) for k in (*ITEM_KEYS, *ORIGIN_KEYS)})
    return out


def compute_board(today: str | None = None) -> list[dict]:
    today = today or core._today()
    w = core.wiki_dir()
    t = _date(today)
    aliases = core.load_aliases()

    pages: dict[str, tuple[dict, str]] = {}
    for p in sorted((w / "projects").glob("*.md")):
        if not core._is_history(p.stem):
            text = p.read_text(encoding="utf-8")
            pages[core.norm_project(p.stem)] = (core.parse_frontmatter(text)[0], text)

    entries = [e for e in core.parse_log(w / "log.md") if not e.get("malformed") and e["date"] <= today]
    ckpts = [c for c in core.list_checkpoints(include_done=True) if c.get("status") != "done"]
    findings = [f for f in drift.drift_report(today=today)["findings"]
                if f.get("project") and f["kind"] not in ("project-silent", "checkpoint-open")]
    # silence is dormancy, not a fire; open checkpoints are scored from the checkpoints themselves
    v2 = [ev for ev in _v2_events() if str(ev.get("date_local") or ev.get("ts") or "")[:10] <= today]
    v2_open = _open_pending(v2)
    v2_last: dict[str, dict] = {}
    for ev in v2:
        v2_last[core.norm_project(ev.get("project") or "")] = ev

    slugs = set(pages) | {e["project"] for e in entries} | {c["project"] for c in ckpts}
    rows = []
    for slug in sorted(slugs):
        mine = [e for e in entries if e["project"] == slug]
        my_ck = [c for c in ckpts if c["project"] == slug]
        my_f = [f for f in findings if f["project"] == slug]
        dates = {e["date"] for e in mine} | {c["updated"][:10] for c in my_ck if c["updated"][:10] <= today}
        if not dates and slug not in pages:
            continue
        last = max(dates) if dates else None
        days = (t - _date(last)).days if last else None
        streak = _streak(dates) if last else 0
        meta, text = pages.get(slug, ({}, ""))
        tags = drift.parse_tags(meta)
        prod = "prod" in tags
        fresh = math.exp(-days / 5) if days is not None else 0.0
        focus = (10 + 3 * streak) * fresh + 2 * prod

        pending = []
        for e in reversed(mine):
            pending = [b[len(PENDING_PREFIX):].strip() for b in e["bullets"]
                       if b.lower().startswith(PENDING_PREFIX)]
            if pending:
                pending = [x.strip() for x in pending[0].split(";") if x.strip()]
                break
        pending_items = v2_open.get(slug, [])
        # a blocked checkpoint is a fire only while recent; weeks later it is an abandoned run
        is_stale = [(t - _date(c["updated"])).days > drift.OPEN_CHECKPOINT_DAYS for c in my_ck]
        blocked = sum(c["status"] == "blocked" and not old for c, old in zip(my_ck, is_stale, strict=True))
        stale = sum(is_stale)
        sev1 = sum(f["severity"] == 1 for f in my_f)
        sev2 = sum(f["severity"] == 2 for f in my_f)
        if slug in v2_last:
            pending = [it["text"] for it in pending_items]
            sev1 += sum(it["severity"] == 1 for it in pending_items)
            sev2 += sum(it["severity"] == 2 for it in pending_items)
            waiting = any(it["waiting_on"] for it in pending_items)
            if v2_last[slug].get("outcome") in BLOCKING_OUTCOMES or waiting:
                blocked += 1
        urgency = 4 * blocked + 2 * sev1 + sev2 + min(stale, 6) * 0.5 + 0.5 * len(pending)

        spark = [sum(e["date"] == (t - dt.timedelta(days=i)).isoformat() for e in mine)
                 for i in range(SPARK_DAYS - 1, -1, -1)]
        rows.append({
            "project": slug, "title": meta.get("title") or slug, "tags": sorted(tags),
            "last": last, "days": days, "streak": streak, "sessions": len(mine),
            "spark": _sparkline(spark), "focus": round(focus, 2), "urgency": urgency,
            "score": round(focus * (1 + urgency / 10), 2),
            "blocked": blocked, "stale_checkpoints": stale, "open_checkpoints": len(my_ck),
            "pending": pending, "pending_items": pending_items,
            "checkpoints": [{k: c.get(k) for k in ("status", "updated", "task", "next", "session_id")}
                            for c in sorted(my_ck, key=lambda c: c["updated"], reverse=True)],
            "findings": [{k: f[k] for k in ("kind", "severity", "title", "detail")} for f in my_f],
            "recent": [{"date": e["date"], "agent": e["agent"], "action": e["action"]}
                       for e in mine[-5:][::-1]],
            "repo": _repo(slug, text, aliases),
        })
    return rows


def sort_rows(rows: list[dict], by: str = "focus") -> list[dict]:
    if by == "recent":
        return sorted(rows, key=lambda r: (r["days"] is None, r["days"] or 0, -r["score"]))
    if by == "priority":
        return sorted(rows, key=lambda r: (-r["urgency"], -r["score"]))
    return sorted(rows, key=lambda r: (-r["score"], r["project"]))


def bucket(it: dict) -> str:
    """Who moves it next: waiting (someone else), agent, or user (the default)."""
    if it.get("waiting_on") or it.get("owner") in WAITING_OWNERS:
        return "waiting"
    return "agent" if it.get("owner") == "agent" else "user"


def rank_pending(rows: list[dict], limit: int = 20, per_project: int = 3, only: str | None = None,
                 today: str | None = None) -> list[dict]:
    """Open pending items of every project in one list, highest priority first.
    A minor item in the project you are on outranks a minor one in a dormant project;
    an item waiting on someone else sinks (you cannot start it). per_project keeps one
    busy project from filling the list; 0 disables the cap. `only` keeps one bucket()."""
    t = _date(today or core._today())
    items = []
    for r in rows:
        src = r["pending_items"] or [dict.fromkeys(ITEM_KEYS) | {"text": t, "severity": 3}
                                     for t in r["pending"]]
        for it in src:
            sev = it.get("severity") if it.get("severity") in SEV_WEIGHT else 3
            prio = SEV_WEIGHT[sev] * (0.5 + r["focus"] / 10) * (WAITING_FACTOR if it.get("waiting_on") else 1)
            b = bucket(it)
            if only and b != only:
                continue
            created = it.get("created")
            items.append({**it, "severity": sev, "project": r["project"], "repo": r["repo"],
                          "days": r["days"], "priority": round(prio, 2), "bucket": b,
                          "age": (t - _date(created)).days if created else None})
    items.sort(key=lambda it: (-it["priority"], it["severity"], it["project"], it["id"] or ""))
    out, seen = [], {}
    for it in items:
        if per_project and seen.get(it["project"], 0) >= per_project:
            continue
        seen[it["project"]] = seen.get(it["project"], 0) + 1
        out.append(it)
        if limit and len(out) >= limit:
            break
    return out


def group_pending(rows: list[dict], capped: bool = True, today: str | None = None) -> dict[str, list[dict]]:
    """The pending view in three blocks. Waiting items go oldest first: they are for chasing."""
    out = {}
    for b in BUCKETS:
        its = rank_pending(rows, limit=BUCKET_LIMITS[b] if capped else 0,
                           per_project=3 if capped and b != "waiting" else 0, only=b, today=today)
        if b == "waiting":
            its.sort(key=lambda it: (-(it["age"] or 0), it["project"]))
        out[b] = its
    return out


def pending_flow(today: str | None = None) -> dict[str, int]:
    """Pending items created, closed and dropped today: is the list growing faster than it empties?"""
    today = today or core._today()
    flow = {"created": 0, "closed": 0, "dropped": 0}
    for ev in _v2_events():
        if str(ev.get("date_local") or ev.get("ts") or "")[:10] != today:
            continue
        flow["created"] += sum(1 for it in ev.get("pending") or [] if isinstance(it, dict) and it.get("id"))
        flow["closed"] += len(ev.get("closes") or [])
        flow["dropped"] += sum(1 for d in ev.get("drops") or [] if isinstance(d, dict))
    flow["net"] = flow["created"] - flow["closed"] - flow["dropped"]
    return flow


def stale_checkpoints(today: str | None = None) -> list[dict]:
    """Open checkpoints nobody touched in OPEN_CHECKPOINT_DAYS: abandoned runs, not work in progress."""
    t = _date(today or core._today())
    return [c for c in core.list_checkpoints(include_done=True)
            if c.get("status") != "done" and (t - _date(c["updated"][:10])).days > drift.OPEN_CHECKPOINT_DAYS]


def close_checkpoints(cks: list[dict]) -> int:
    for c in cks:
        core.save_checkpoint(c["project"], c["session_id"], c.get("task") or "(sin tarea)",
                             agent=c.get("agent") or "agent", status="done",
                             notes=[*(c.get("notes") or []), "cerrado en bloque desde el board: abandonado"])
    return len(cks)


def herdr_sessions() -> list[dict]:
    """Open herdr panes ({cwd, tab_id, agent, status}); empty outside herdr or if herdr does not answer."""
    herdr = shutil.which("herdr")
    if not (os.environ.get("HERDR_ENV") and herdr):
        return []
    res = subprocess.run([herdr, "pane", "list"], capture_output=True, text=True)
    if res.returncode:
        return []
    panes = json.loads(res.stdout)["result"]["panes"]
    return [{"cwd": pn["cwd"], "tab_id": pn["tab_id"], "agent": pn.get("agent"),
             "status": pn.get("agent_status")} for pn in panes if pn.get("cwd")]


def session_for(repo: str | None, sessions: list[dict]) -> dict | None:
    """The open pane working in `repo` (or below it); one running an agent wins."""
    if not repo:
        return None
    hits = [x for x in sessions if x["cwd"] == repo or x["cwd"].startswith(repo.rstrip("/") + "/")]
    return next((x for x in hits if x["agent"]), hits[0] if hits else None)


def format_pending(items: list[dict]) -> str:
    out = [f"{'#':>2} {'prio':>5} {'proyecto':<16} sev {'quién':<7} pendiente"]
    for n, it in enumerate(items, 1):
        who = ("⏳" + str(it["waiting_on"]))[:7] if it["waiting_on"] else (it["owner"] or "—")[:7]
        out.append(f"{n:>2} {it['priority']:>5.1f} {it['project'][:16]:<16} "
                   f"s{it['severity']}  {who:<7} {it['text']}")
    return "\n".join(out) + "\n"


def _age(days: int | None) -> str:
    return "—" if days is None else ("hoy" if days == 0 else f"{days}d")


def _flags(r: dict) -> str:
    return " ".join(x for x in (
        f"⛔{r['blocked']}" if r["blocked"] else "",
        f"⚠{len(r['findings'])}" if r["findings"] else "",
        f"☐{len(r['pending'])}" if r["pending"] else "",
        f"💤{r['stale_checkpoints']}" if r["stale_checkpoints"] else "") if x)


def format_plain(rows: list[dict], limit: int = 15) -> str:
    out = [f"{'project':<24} {'score':>6} {'last':>5} {'streak':>6}  {'14d':<14}  flags"]
    for r in rows[:limit]:
        out.append(f"{r['project'][:24]:<24} {r['score']:>6.1f} {_age(r['days']):>5} "
                   f"{r['streak']:>5}d  {r['spark']:<14}  {_flags(r)}")
    return "\n".join(out) + "\n"


def format_line(rows: list[dict]) -> str:
    """One line for a status bar: the top project and what is burning anywhere."""
    if not rows:
        return ""
    top = rows[0]
    blocked = sum(r["blocked"] for r in rows)
    s = f"🔥 {top['project']} {top['streak']}d"
    return s + (f" · ⛔{blocked}" if blocked else "")


def detail_markdown(r: dict) -> str:
    md = [f"# {r['title']}",
          f"`{r['project']}` · {', '.join(r['tags']) or 'sin tags'} · última: {r['last'] or '—'} "
          f"({_age(r['days'])}) · racha {r['streak']}d · {r['sessions']} sesiones",
          f"\nfoco **{r['focus']}** · urgencia **{r['urgency']}** · score **{r['score']}**"
          + (f"\n\nrepo: `{r['repo']}`" if r["repo"] else "")]
    if r["checkpoints"]:
        md.append("\n## Checkpoints abiertos")
        md += [f"- **{c['status']}** {c['updated'][:10]} — {c['task']}"
               + (f"\n  → {c['next']}" if c.get("next") else "") for c in r["checkpoints"][:6]]
        if len(r["checkpoints"]) > 6:
            md.append(f"- … y {len(r['checkpoints']) - 6} más (💤 {r['stale_checkpoints']} abandonados >7d)")
    if r["pending"]:
        md.append("\n## Pendientes (última sesión)")
        md += ([f"- [{it['id']}|s{it['severity']}] {it['text']}" for it in r["pending_items"]]
               if r["pending_items"] else [f"- {p}" for p in r["pending"]])
    if r["findings"]:
        md.append("\n## Drift")
        md += [f"- {'🔴' if f['severity'] == 1 else '🟡'} {f['title']}: {f['detail']}" for f in r["findings"]]
    if r["recent"]:
        md.append("\n## Últimas sesiones")
        md += [f"- {e['date']} · {e['agent']} · {e['action']}" for e in r["recent"]]
    return "\n".join(md)


def launch(r: dict, cmd: str = "claude", prompt: str | None = None,
           sessions: list[dict] | None = None) -> str:
    """Open the project's repo in a new herdr tab running `cmd` (with `prompt` as its
    first message, if given); outside herdr, return the shell line to run instead.
    Without a prompt, a tab already working in the repo is focused instead of duplicated."""
    cwd = r["repo"] or str(Path.home())
    if not prompt and (open_ := session_for(r.get("repo"), sessions or [])):
        subprocess.run(["herdr", "tab", "focus", open_["tab_id"]], capture_output=True, text=True, check=True)
        return f"herdr: {r['project']} ya estaba abierto → pestaña {open_['tab_id']}"
    if prompt:
        cmd = f"{cmd} {shlex.quote(prompt)}"
    herdr = shutil.which("herdr")
    if not (os.environ.get("HERDR_ENV") and herdr):
        return f"cd {cwd} && {cmd}"
    res = subprocess.run([herdr, "tab", "create", "--cwd", cwd, "--label", r["project"], "--focus"],
                         capture_output=True, text=True, check=True)
    pane = json.loads(res.stdout)["result"]["root_pane"]["pane_id"]
    subprocess.run([herdr, "pane", "run", pane, cmd], capture_output=True, text=True, check=True)
    return f"herdr: {r['project']} → {cwd}"


def pending_prompt(it: dict) -> str:
    ref = f" ({it['id']})" if it["id"] else ""
    return f"Arrancamos con este pendiente{ref}: {it['text']}"


def wrap_cell(text: str, width: int, lines: int = 3) -> str:
    """Wrap to at most `lines` lines of `width`; the last one ends in … if text was cut."""
    out = textwrap.wrap(text, max(width, 20)) or [""]
    if len(out) > lines:
        out = out[:lines]
        out[-1] = out[-1][: max(width, 20) - 1].rstrip() + "…"
    return "\n".join(out)


def review_markdown(selected: list[dict], current: dict | None) -> str:
    """Right pane of the review picker: the highlighted item in full, then what is marked, by project."""
    md = []
    if current:
        c = current
        md += [f"### {c['id']} · s{c['severity']} · prio {c['priority']}", "", c["text"], ""]
        who = f"espera a **{c['waiting_on']}**" if c.get("waiting_on") else f"de **{c.get('owner') or '—'}**"
        md.append(f"{who} · apuntado {current.get('created') or '—'}"
                  + (f" por {current['origin_agent']}" if current.get("origin_agent") else ""))
        if current.get("origin"):
            md += ["", f"> sesión de origen: {current['origin']}"]
        md.append("")
    groups: dict[str, list[dict]] = {}
    for it in selected:
        groups.setdefault(it["project"], []).append(it)
    md.append(f"## Marcados: {len(selected)} en {len(groups)} proyectos" if selected else "## Nada marcado")
    for proj, its in groups.items():
        md += ["", f"**{proj}** → 1 triador · {len(its)} pendiente{'s' if len(its) > 1 else ''}"]
        md += [f"- s{it['severity']} {it['text'][:110]}{'…' if len(it['text']) > 110 else ''}" for it in its]
    return "\n".join(md)


def write_selection(items: list[dict], folder: Path | None = None) -> Path:
    """The pending items picked for review, as the JSON `--review CMD` receives."""
    folder = folder or Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "memory-board"
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / f"review-{dt.datetime.now():%Y%m%d-%H%M%S}.json"
    f.write_text(json.dumps([{k: it.get(k) for k in ("id", "project", "repo", "severity", "text")}
                             for it in items], ensure_ascii=False, indent=1), encoding="utf-8")
    return f


def run_tui(rows: list[dict], sort: str = "focus", cmd: str = "claude", pending: bool = False,
            review: str | None = None, execute: str | None = None) -> str | None:
    try:
        from textual.app import App
        from textual.binding import Binding
        from textual.containers import Horizontal, Vertical, VerticalScroll
        from textual.screen import ModalScreen
        from textual.widgets import DataTable, Footer, Header, Markdown, SelectionList, Static
    except ImportError as e:
        raise SystemExit("the board TUI needs textual: pip install 'memory-boost[board]' "
                         "(or use --plain / --json)") from e

    class Pending(ModalScreen):
        """Subventana: pendientes en tres bloques (tuyos, de agente, esperando a otros)."""
        CSS = ("Pending { align: center middle; } #box { width: 98%; height: 96%; border: thick $accent;"
               " background: $surface; padding: 0 1; } #ptitle { text-style: bold; padding: 0 1; }"
               " #ptable { height: 1fr; }")
        BINDINGS = [Binding("enter", "app.launch", "arrancar aquí"),
                    Binding("a", "toggle_all", "todos/recortado"),
                    Binding("p,P", "review", "revisar (triaje)"),
                    Binding("e,E", "execute", "ejecutar los de agente"),
                    Binding("m,M,escape", "dismiss", "volver"), Binding("q", "app.quit", "salir")]

        def __init__(self):
            super().__init__()
            self.capped = True
            self.row_items: list[dict | None] = []

        def compose(self):
            with Vertical(id="box"):
                yield Static(id="ptitle")
                yield DataTable(id="ptable", cursor_type="row", zebra_stripes=True)
            yield Footer()

        def on_mount(self):
            self.query_one(DataTable).add_columns("prio", "proyecto", "sev", "quién", "pendiente")
            self.flow = pending_flow()
            self.call_after_refresh(self._fill)

        def on_resize(self):
            self._fill()

        def _fill(self):
            self.groups = group_pending(self.app.all_rows, capped=self.capped)
            t = self.query_one(DataTable)
            t.clear()
            self.row_items = []
            for b, label in BUCKETS.items():
                its = self.groups[b]
                t.add_row("", f"[b reverse] {label} [/]", "", f"[dim]{len(its)}[/]", "")
                self.row_items.append(None)
                for it in its:
                    sev = {1: "[b red]s1[/]", 2: "[yellow]s2[/]"}.get(it["severity"], "[dim]s3[/]")
                    who = (f"⏳ {it['waiting_on'] or it['owner']} · {it['age']}d" if b == "waiting"
                           else (it["owner"] or "—"))
                    t.add_row(f"{it['priority']:.1f}", f"[b]{it['project'][:18]}[/]", sev, who[:22],
                              wrap_cell(it["text"], self.size.width - 66), height=None)
                    self.row_items.append(it)
            f = self.flow
            scope = "recortado: máx. 3 por proyecto" if self.capped else "todos"
            self.query_one("#ptitle", Static).update(
                f"Pendientes ({scope}) · hoy [green]+{f['created']}[/] creados, "
                f"[b]−{f['closed'] + f['dropped']}[/]"
                f" cerrados · neto {'[red]' if f['net'] > 0 else '[green]'}{f['net']:+d}[/]"
                f" · Enter abre {cmd} con el pendiente")
            if t.row_count > 1:
                t.move_cursor(row=1)

        def current(self) -> dict | None:
            row = self.query_one(DataTable).cursor_row
            return self.row_items[row] if 0 <= row < len(self.row_items) else None

        def action_toggle_all(self):
            self.capped = not self.capped
            self._fill()

        def action_start(self):
            if it := self.current():
                self.app.exit(launch(it, cmd, pending_prompt(it)))

        def _pick(self, items: list[dict], command: str | None, mode: str):
            if not command:
                self.notify(f"sin comando: arranca el panel con --{mode} CMD", severity="warning")
                return
            self.app.push_screen(Review([it for it in items if it["id"]], command, mode))

        def action_review(self):
            self._pick([it for its in self.groups.values() for it in its], review, "review")

        def action_execute(self):
            self._pick(self.groups["agent"], execute, "execute")

    class Review(ModalScreen):
        """Elige pendientes; Enter pasa la selección a un comando (triaje o ejecución) en otra pestaña."""
        CSS = ("Review { align: center middle; } #rbox { width: 98%; height: 96%; border: thick $warning;"
               " background: $surface; padding: 0 1; } #rtitle { text-style: bold; padding: 0 1; }"
               " #rlist { width: 55%; height: 1fr; } #rside { width: 45%; height: 1fr;"
               " border-left: thick $primary; padding: 0 2; }")
        BINDINGS = [Binding("enter", "app.launch", "lanzar los marcados"),
                    Binding("t", "toggle_every", "marcar/desmarcar todos"),
                    Binding("escape", "dismiss", "volver"), Binding("q", "app.quit", "salir")]
        VERB = {"review": "abre la sesión que lanza un triador por proyecto",
                "execute": "lanza delega pendientes --ejecuta (voto de 3 → ejecutor → juez)"}

        def __init__(self, items: list[dict], command: str, mode: str):
            super().__init__()
            self.items, self.command, self.mode = items, command, mode

        def compose(self):
            with Vertical(id="rbox"):
                yield Static(id="rtitle")
                with Horizontal():
                    yield SelectionList(*[
                        (f"[b]{it['project']}[/] · s{it['severity']} · {it['id']}\n{it['text']}", n, n < 5)
                        for n, it in enumerate(self.items)], id="rlist")
                    with VerticalScroll(id="rside"):
                        yield Markdown(id="rmd")
            yield Footer()

        def on_mount(self):
            self._title()

        def on_selection_list_selected_changed(self, _ev):
            self._title()

        def on_selection_list_selection_highlighted(self, _ev):
            self._title()

        def _title(self):
            sel = self.picked()
            projs = sorted({it["project"] for it in sel})
            what = "Revisar" if self.mode == "review" else "Ejecutar con agentes"
            self.query_one("#rtitle", Static).update(
                f"{what}: {len(sel)} pendientes en {len(projs)} proyectos · [b]espacio[/] marca/desmarca · "
                f"[b]t[/] todos · [b]Enter[/] {self.VERB[self.mode]}")
            hl = self.query_one(SelectionList).highlighted
            self.query_one("#rmd", Markdown).update(review_markdown(
                sel, self.items[hl] if hl is not None and self.items else None))

        def picked(self) -> list[dict]:
            return [self.items[i] for i in self.query_one(SelectionList).selected]

        def action_toggle_every(self):
            self.query_one(SelectionList).toggle_all()

        def action_start(self):
            sel = self.picked()
            if not sel:
                self.notify("marca al menos uno (espacio)", severity="warning")
                return
            f = write_selection(sel)
            msg = launch({"project": self.mode, "repo": None}, f"{self.command} {shlex.quote(str(f))}")
            self.app.exit(f"{msg} · {len(sel)} pendientes → {f}")

    class ConfirmStale(ModalScreen):
        """Confirma el cierre en bloque de los checkpoints abandonados."""
        CSS = ("ConfirmStale { align: center middle; } #sbox { width: 90%; height: 85%; border: thick $error;"
               " background: $surface; padding: 0 2; }")
        BINDINGS = [Binding("y,s", "confirm", "sí, cerrarlos"), Binding("n,escape", "dismiss", "no")]

        def __init__(self, cks: list[dict]):
            super().__init__()
            self.cks = cks

        def compose(self):
            groups: dict[str, list[dict]] = {}
            for c in self.cks:
                groups.setdefault(c["project"], []).append(c)
            md = [f"## Cerrar {len(self.cks)} checkpoints sin moverse en más de "
                  f"{drift.OPEN_CHECKPOINT_DAYS} días", "",
                  "Quedan como `done` con una nota. **y** cierra · **n** no.", ""]
            for proj, cs in sorted(groups.items()):
                md.append(f"**{proj}** ({len(cs)})")
                md += [f"- {c['updated'][:10]} · {c['status']} · {(c.get('task') or '')[:100]}" for c in cs]
                md.append("")
            with VerticalScroll(id="sbox"):
                yield Markdown("\n".join(md))
            yield Footer()

        def action_confirm(self):
            n = close_checkpoints(self.cks)
            self.dismiss(n)

    class Board(App):
        TITLE = "memory-boost board"
        CSS = ("#list { width: 42%; } #detail { width: 58%; border-left: thick $primary; padding: 1 3; }"
               " DataTable { height: 1fr; } DataTable > .datatable--header { text-style: bold; }")
        BINDINGS = [Binding("f", "sort('focus')", "foco"), Binding("r", "sort('recent')", "recencia"),
                    Binding("p", "sort('priority')", "prioridad"),
                    Binding("m,M", "pending", "pendientes"),
                    Binding("d", "toggle_dormant", "dormidos"),
                    Binding("c", "stale", "cerrar checkpoints viejos"),
                    Binding("enter", "launch", "abrir con " + cmd, priority=True),
                    Binding("q,escape", "quit", "salir")]

        def __init__(self):
            super().__init__()
            self.sort_by, self.all_rows, self.show_dormant = sort, rows, False
            self.sessions = herdr_sessions()

        def compose(self):
            yield Header()
            with Horizontal():
                yield DataTable(id="list", cursor_type="row", zebra_stripes=True, cell_padding=2)
                with VerticalScroll(id="detail"):
                    yield Markdown(id="md")
            yield Footer()

        def on_mount(self):
            t = self.query_one(DataTable)
            t.add_columns("proyecto", "última", f"actividad {SPARK_DAYS}d", "alertas")
            self.stale = stale_checkpoints()
            self._fill()
            if pending:
                self.action_pending()

        def action_pending(self):
            self.push_screen(Pending())

        def _fill(self):
            def dormant(r):
                return r["days"] is None or r["days"] > DORMANT_DAYS
            hidden = sum(map(dormant, self.all_rows))
            shown = [r for r in self.all_rows if self.show_dormant or not dormant(r)]
            self.rows = sort_rows(shown, self.sort_by)
            t = self.query_one(DataTable)
            t.clear()
            for r in self.rows:
                dim = dormant(r)
                live = session_for(r["repo"], self.sessions)
                mark = ("▶ " if live and live["agent"] else "▷ ") if live else ""
                name = f"[dim]{r['project'][:22]}[/]" if dim else f"[b]{mark}{r['project'][:22]}[/]"
                when = _age(r["days"]) + (f" · {r['streak']}d🔥" if r["streak"] > 1 and not dim else "")
                t.add_row(name, when, r["spark"], _flags(r), height=2, key=r["project"])
            parts = [f"orden: {self.sort_by}",
                     f"{hidden} dormidos {'visibles' if self.show_dormant else 'ocultos'} (d)",
                     "▶ sesión abierta: Enter va a ella"]
            if self.stale:
                parts.append(f"c: cerrar {len(self.stale)} checkpoints abandonados")
            self.sub_title = " · ".join(parts)
            self._show(0)

        def _show(self, i: int):
            if self.rows:
                self.query_one("#md", Markdown).update(detail_markdown(self.rows[i]))

        def on_data_table_row_highlighted(self, ev):
            if ev.data_table.id == "list":
                self._show(ev.cursor_row)

        def action_sort(self, by: str):
            self.sort_by = by
            self._fill()

        def action_toggle_dormant(self):
            self.show_dormant = not self.show_dormant
            self._fill()

        def action_stale(self):
            if not self.stale:
                self.notify("no hay checkpoints abandonados")
                return

            def done(n):
                if n:
                    self.all_rows, self.stale = compute_board(), []
                    self._fill()
                    self.notify(f"{n} checkpoints cerrados")
            self.push_screen(ConfirmStale(self.stale), done)

        def action_launch(self):
            if isinstance(self.screen, Pending | Review):  # app-level priority Enter fires before the modal's
                self.screen.action_start()
            elif self.rows and not isinstance(self.screen, ConfirmStale):
                r = self.rows[self.query_one(DataTable).cursor_row]
                self.exit(launch(r, cmd, sessions=self.sessions))

    return Board().run()
