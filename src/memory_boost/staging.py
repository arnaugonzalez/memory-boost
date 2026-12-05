"""Cola de staging: escrituras de agentes no interactivos (`wiki/staging/<agent>/<slug>.md`).

Nada entra al wiki sin pasar por `merge`: cada página se valida con `schema.check_page`
como si ya estuviera en `wiki/<dir del type>/<slug>.md`. Válida y destino libre → se mueve;
destino ocupado → `<slug>.md.conflict` (no sobrescribe); inválida → `<slug>.md.errors`."""
from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path

from memory_boost import core, schema

STAGING_DIR = "staging"
AGENT_ENV = "MEMORY_BOOST_STAGING_AGENT"


def staging_root(wiki: Path | None = None) -> Path:
    return Path(wiki or core.wiki_dir()) / STAGING_DIR


def staging_agent() -> str | None:
    """Nombre de agente de `MEMORY_BOOST_STAGING_AGENT` (slug), o None si no está definida."""
    raw = (os.environ.get(AGENT_ENV) or "").strip()
    return core.safe_slug(raw, AGENT_ENV) if raw else None


def pending_files(wiki: Path | None = None) -> list[Path]:
    """`staging/<agent>/*.md` pendientes, ordenados (ignora `_*` y ficheros sueltos en staging/)."""
    root = staging_root(wiki)
    if not root.is_dir():
        return []
    return sorted(f for d in root.iterdir() if d.is_dir() and not d.name.startswith("_")
                  for f in d.glob("*.md") if f.is_file() and not f.name.startswith("_"))


def destination(path: Path, sch: dict, wiki: Path) -> Path | None:
    """`wiki/<dir del type>/<slug>.md` según el `type` del frontmatter; None si no hay type válido."""
    try:
        meta, _ = core.parse_frontmatter(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None
    tdef = sch.get("types", {}).get((meta.get("type") or "").strip())
    if not tdef or not tdef.get("dir"):
        return None
    return Path(wiki) / tdef["dir"] / Path(path).name


def check_staged(path: Path, sch: dict, wiki: Path) -> list[str]:
    """Errores de `path` validada como si estuviera en su destino (`<dir>/<slug>.md`)."""
    path, wiki = Path(path), Path(wiki)
    dest = destination(path, sch, wiki)
    if dest is None:
        return schema.check_page(path, sch, wiki)  # sin type válido: el validador dice qué falta
    with tempfile.TemporaryDirectory(prefix="memory-boost-staging-") as tmp:
        fake = Path(tmp) / dest.parent.name / dest.name  # fuera del wiki: rel = <dir>/<slug>.md
        fake.parent.mkdir()
        shutil.copyfile(path, fake)
        return schema.check_page(fake, sch, wiki)


def _clear_markers(path: Path) -> None:
    for suffix in (".errors", ".conflict"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)


def merge(wiki: Path | None = None, dry_run: bool = False) -> dict:
    """Valida y mueve la cola. Devuelve {moved, rejected, conflicts, dry_run} con rutas y motivos."""
    wiki = Path(wiki or core.wiki_dir())
    sch = schema.load_schema(wiki)
    res: dict = {"moved": [], "rejected": [], "conflicts": [], "dry_run": dry_run}
    for f in pending_files(wiki):
        errors = check_staged(f, sch, wiki)
        if errors:
            res["rejected"].append({"path": str(f), "errors": errors})
            if not dry_run:
                f.with_name(f.name + ".conflict").unlink(missing_ok=True)
                f.with_name(f.name + ".errors").write_text("\n".join(errors) + "\n", encoding="utf-8")
            continue
        dest = destination(f, sch, wiki)
        if dest.exists():
            res["conflicts"].append({"path": str(f), "dest": str(dest)})
            if not dry_run:
                f.with_name(f.name + ".errors").unlink(missing_ok=True)
                f.with_name(f.name + ".conflict").write_text(f"{dest}\n", encoding="utf-8")
            continue
        res["moved"].append({"path": str(f), "dest": str(dest)})
        if not dry_run:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(f), str(dest))
            _clear_markers(f)
    return res


def format_merge(res: dict) -> str:
    verb = "se moverían" if res["dry_run"] else "movida"
    lines = [f"{verb}: {r['path']} -> {r['dest']}" for r in res["moved"]]
    lines += [f"conflicto: {r['path']} (ya existe {r['dest']})" for r in res["conflicts"]]
    for r in res["rejected"]:
        lines.append(f"rechazada: {r['path']}")
        lines += [f"  {e}" for e in r["errors"]]
    prefix = "(dry-run) " if res["dry_run"] else ""
    lines.append(f"{prefix}movidas {len(res['moved'])}, rechazadas {len(res['rejected'])}, "
                 f"conflictos {len(res['conflicts'])}")
    return "\n".join(lines) + "\n"


def _age(mtime: float, now: float | None = None) -> str:
    secs = max(0, (now or time.time()) - mtime)
    if secs < 3600:
        return f"{int(secs // 60)}m"
    if secs < 86400:
        return f"{int(secs // 3600)}h"
    return f"{int(secs // 86400)}d"


def list_pending(wiki: Path | None = None) -> list[dict]:
    """Pendientes: agente, slug, ruta, edad y si tienen `.errors` / `.conflict`."""
    out = []
    for f in pending_files(wiki):
        out.append({"agent": f.parent.name, "name": f.stem, "path": str(f),
                    "age": _age(f.stat().st_mtime),
                    "errors": f.with_name(f.name + ".errors").exists(),
                    "conflict": f.with_name(f.name + ".conflict").exists()})
    return out


def format_list(items: list[dict]) -> str:
    if not items:
        return "(staging vacío)\n"
    lines = []
    for it in items:
        flags = [m for m, on in ((".errors", it["errors"]), (".conflict", it["conflict"])) if on]
        mark = f"  [{', '.join(flags)}]" if flags else ""
        lines.append(f"{it['agent']}/{it['name']}.md  {it['age']}{mark}")
    return "\n".join(lines) + "\n"
