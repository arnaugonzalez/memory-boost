"""Board: every project ranked by where your attention actually is.

focus    = (10 + 3*streak) * e^(-days/5) + 2*prod   — recent, sustained work
urgency  = 4*blocked + 2*sev1 + sev2 + stale_open + 0.5*pending — what is on fire
board    = focus * (1 + urgency/10)                  — urgency amplifies focus, never replaces it

A critical bug in a project you have not touched in two months scores below a minor
one in the project you have worked on four days running. Pure stdlib; the TUI in
run_tui() imports textual lazily (pip install 'memory-boost[board]')."""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import shutil
import subprocess
from pathlib import Path

from memory_boost import core, drift

SORTS = ("focus", "recent", "priority")
SPARK_DAYS = 14
SPARK = " ▁▂▃▄▅▆▇█"
REPO_RE = re.compile(r"^\*\*Repo[^*]*:\*\*\s*`((?:~|/)[^`]+)`", re.MULTILINE)
PENDING_PREFIX = "- pending:"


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
        # a blocked checkpoint is a fire only while recent; weeks later it is an abandoned run
        is_stale = [(t - _date(c["updated"])).days > drift.OPEN_CHECKPOINT_DAYS for c in my_ck]
        blocked = sum(c["status"] == "blocked" and not old for c, old in zip(my_ck, is_stale, strict=True))
        stale = sum(is_stale)
        sev1 = sum(f["severity"] == 1 for f in my_f)
        sev2 = sum(f["severity"] == 2 for f in my_f)
        urgency = 4 * blocked + 2 * sev1 + sev2 + min(stale, 6) * 0.5 + 0.5 * len(pending)

        spark = [sum(e["date"] == (t - dt.timedelta(days=i)).isoformat() for e in mine)
                 for i in range(SPARK_DAYS - 1, -1, -1)]
        rows.append({
            "project": slug, "title": meta.get("title") or slug, "tags": sorted(tags),
            "last": last, "days": days, "streak": streak, "sessions": len(mine),
            "spark": _sparkline(spark), "focus": round(focus, 2), "urgency": urgency,
            "score": round(focus * (1 + urgency / 10), 2),
            "blocked": blocked, "stale_checkpoints": stale, "open_checkpoints": len(my_ck),
            "pending": pending,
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


def _age(days: int | None) -> str:
    return "—" if days is None else ("hoy" if days == 0 else f"{days}d")


def format_plain(rows: list[dict], limit: int = 15) -> str:
    out = [f"{'project':<24} {'score':>6} {'last':>5} {'streak':>6}  {'14d':<14}  flags"]
    for r in rows[:limit]:
        flags = " ".join(x for x in (
            f"⛔{r['blocked']}" if r["blocked"] else "",
            f"⚠{len(r['findings'])}" if r["findings"] else "",
            f"💤{r['stale_checkpoints']}" if r["stale_checkpoints"] else "",
            f"☐{len(r['pending'])}" if r["pending"] else "") if x)
        out.append(f"{r['project'][:24]:<24} {r['score']:>6.1f} {_age(r['days']):>5} "
                   f"{r['streak']:>5}d  {r['spark']:<14}  {flags}")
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
        md += [f"- {p}" for p in r["pending"]]
    if r["findings"]:
        md.append("\n## Drift")
        md += [f"- {'🔴' if f['severity'] == 1 else '🟡'} {f['title']}: {f['detail']}" for f in r["findings"]]
    if r["recent"]:
        md.append("\n## Últimas sesiones")
        md += [f"- {e['date']} · {e['agent']} · {e['action']}" for e in r["recent"]]
    return "\n".join(md)


def launch(r: dict, cmd: str = "claude") -> str:
    """Open the project's repo in a new herdr tab running `cmd`; outside herdr,
    return the shell line to run instead."""
    cwd = r["repo"] or str(Path.home())
    herdr = shutil.which("herdr")
    if not (os.environ.get("HERDR_ENV") and herdr):
        return f"cd {cwd} && {cmd}"
    res = subprocess.run([herdr, "tab", "create", "--cwd", cwd, "--label", r["project"], "--focus"],
                         capture_output=True, text=True, check=True)
    pane = json.loads(res.stdout)["result"]["root_pane"]["pane_id"]
    subprocess.run([herdr, "pane", "run", pane, cmd], capture_output=True, text=True, check=True)
    return f"herdr: {r['project']} → {cwd}"


def run_tui(rows: list[dict], sort: str = "focus", cmd: str = "claude") -> str | None:
    try:
        from textual.app import App
        from textual.binding import Binding
        from textual.containers import Horizontal, VerticalScroll
        from textual.widgets import DataTable, Footer, Header, Markdown
    except ImportError as e:
        raise SystemExit("the board TUI needs textual: pip install 'memory-boost[board]' "
                         "(or use --plain / --json)") from e

    class Board(App):
        TITLE = "memory-boost board"
        CSS = ("#list { width: 62%; } #detail { width: 38%; border-left: solid $primary; padding: 0 1; }"
               " DataTable { height: 1fr; }")
        BINDINGS = [Binding("f", "sort('focus')", "foco"), Binding("r", "sort('recent')", "recencia"),
                    Binding("p", "sort('priority')", "prioridad"),
                    Binding("enter", "launch", "abrir con " + cmd, priority=True),
                    Binding("q,escape", "quit", "salir")]

        def __init__(self):
            super().__init__()
            self.sort_by, self.rows, self.result = sort, sort_rows(rows, sort), None

        def compose(self):
            yield Header()
            with Horizontal():
                yield DataTable(id="list", cursor_type="row", zebra_stripes=True)
                with VerticalScroll(id="detail"):
                    yield Markdown(id="md")
            yield Footer()

        def on_mount(self):
            t = self.query_one(DataTable)
            t.add_columns("proyecto", "score", "última", "racha", f"{SPARK_DAYS}d", "⛔", "⚠", "☐", "💤")
            self._fill()

        def _fill(self):
            t = self.query_one(DataTable)
            t.clear()
            for r in self.rows:
                dim = r["days"] is None or r["days"] > 30
                name = f"[dim]{r['project']}[/]" if dim else r["project"]
                t.add_row(name, f"{r['score']:.1f}", _age(r["days"]), f"{r['streak']}d", r["spark"],
                          str(r["blocked"] or ""), str(len(r["findings"]) or ""),
                          str(len(r["pending"]) or ""), str(r["stale_checkpoints"] or ""),
                          key=r["project"])
            self.sub_title = f"orden: {self.sort_by}"
            self._show(0)

        def _show(self, i: int):
            if self.rows:
                self.query_one("#md", Markdown).update(detail_markdown(self.rows[i]))

        def on_data_table_row_highlighted(self, ev):
            self._show(ev.cursor_row)

        def action_sort(self, by: str):
            self.sort_by, self.rows = by, sort_rows(self.rows, by)
            self._fill()

        def action_launch(self):
            if self.rows:
                self.exit(launch(self.rows[self.query_one(DataTable).cursor_row], cmd))

    return Board().run()
