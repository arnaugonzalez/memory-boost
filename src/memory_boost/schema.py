"""Esquema del wiki (`wiki/_schema.json`) y validador puro de páginas.

Sin LLM ni red: solo stdlib y `core.parse_frontmatter`. Cada error es una línea
`<rel_path>: <campo>: <qué falla> (esperado: <qué>)`."""
from __future__ import annotations

import copy
import datetime as _dt
import json
import re
from pathlib import Path

from memory_boost import core

SCHEMA_FILE = "_schema.json"

# Sin `_schema.json`: los 4 tipos de siempre, sin scope obligatorio, sin relaciones ni reglas.
DEFAULT_SCHEMA: dict = {
    "version": 1,
    "scope": {"required": False},
    "types": {
        "project": {"dir": "projects", "required": ["title"]},
        "decision": {"dir": "decisions", "required": ["title"]},
        "concept": {"dir": "concepts", "required": ["title"]},
        "context": {"dir": "context", "required": ["title"]},
    },
    "relations": {},
    "rules": [],
}

DATE_FIELDS = ("created", "updated", "review_by")
COMMON_KEYS = {"title", "created", "updated", "type", "scope", "status", "review_by", "tags",
               "project", "cliente", "superseded_by", "applies_when", "learned_on",
               "resultado", "aprendizaje", "evidencia", "importe", "moneda", "source"}

_KEY_LINE = re.compile(r"^([A-Za-z_][\w-]*):(?:\s|$)")
_GLUED = re.compile(r"(?<=\S)([A-Za-z_][\w-]*):(?=\s|$)")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_NUMBER = re.compile(r"^-?\d+(?:\.\d+)?$")


def load_schema(wiki: Path) -> dict:
    """Lee `wiki/_schema.json`; si no existe, el esquema mínimo por defecto."""
    p = Path(wiki) / SCHEMA_FILE
    if not p.exists():
        return copy.deepcopy(DEFAULT_SCHEMA)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ValueError(f"{p}: JSON inválido ({e})") from e
    if not isinstance(data, dict) or not isinstance(data.get("types", {}), dict):
        raise ValueError(f"{p}: se esperaba un objeto con 'types' como objeto")
    return _with_results(data)


RESULTS = ["acertada", "erronea", "sin_verificar", "pendiente"]
RESULT_RULE = {"if": {"resultado": ["acertada", "erronea"]}, "require": ["evidencia"],
               "msg": "resultado sin evidencia: cita qué lo demuestra"}


def _with_results(data: dict) -> dict:
    """Campos opcionales de resultado en `decision`/`oferta` (solo con `_schema.json`):
    `resultado` (enum), `aprendizaje`, `evidencia`; en `oferta` además `importe` y `moneda`.
    Lo que declare el propio fichero manda; la regla de evidencia no se duplica."""
    types = data.get("types", {})
    for name in ("decision", "oferta"):
        tdef = types.get(name)
        if not isinstance(tdef, dict):
            continue
        opt = tdef.setdefault("optional_enums", {})
        opt.setdefault("resultado", list(RESULTS))
        if name == "oferta":
            opt.setdefault("moneda", ["EUR", "USD"])
            nums = tdef.setdefault("numbers", [])
            if "importe" not in nums:
                nums.append("importe")
    if any(isinstance(types.get(n), dict) for n in ("decision", "oferta")):
        rules = data.setdefault("rules", [])
        if not any(r.get("if") == RESULT_RULE["if"] and r.get("require") == RESULT_RULE["require"]
                   for r in rules if isinstance(r, dict)):
            rules.append(copy.deepcopy(RESULT_RULE))
    return data


def _list_values(raw: str) -> list[str]:
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    return [v.strip().strip("\"'") for v in raw.split(",") if v.strip().strip("\"'")]


def _known_keys(schema: dict) -> set[str]:
    keys = set(COMMON_KEYS) | set(schema.get("relations", {}))
    for tdef in schema.get("types", {}).values():
        keys |= set(tdef.get("required", []))
        keys |= set(tdef.get("enums", {})) | set(tdef.get("optional_enums", {}))
        keys |= set(tdef.get("numbers", []))
    for rule in schema.get("rules", []):
        keys |= set(rule.get("if", {})) | set(rule.get("forbid", [])) | set(rule.get("require", []))
    return keys


def _dir_types(schema: dict) -> dict[str, str]:
    return {tdef["dir"]: name for name, tdef in schema.get("types", {}).items() if "dir" in tdef}


def _find_page(slug: str, allowed: list[str], schema: dict, wiki: Path) -> str | None:
    """Tipo (según su carpeta) de la página `slug`; prioriza los tipos permitidos. None si no existe."""
    types = schema.get("types", {})
    order = [t for t in allowed if t in types] + [t for t in types if t not in allowed]
    for t in order:
        d = types[t].get("dir")
        if d and (wiki / d / f"{slug}.md").is_file():
            return t
    return None


def _breaks_yaml(value: str) -> bool:
    """A plain YAML scalar can't hold ': ' or ' #'; quoted values and flow lists are fine."""
    if not value or value[0] in "\"'[{":
        return False
    return ": " in value or value.endswith(":") or " #" in value


def client_index(schema: dict, wiki: Path) -> dict:
    """Clientes del wiki según las páginas de proyecto: `scopes` = {proyecto: scope} y
    `names` = slugs que nombran a un cliente (el <slug> de cada `scope: cliente:<slug>` y el
    slug del proyecto que lo lleva). Se calcula una vez por `check --all` y se pasa a check_page."""
    pdir = (schema.get("types", {}).get("project") or {}).get("dir") or "projects"
    scopes: dict[str, str] = {}
    names: set[str] = set()
    for p in sorted((Path(wiki) / pdir).glob("*.md")):
        try:
            meta, _ = core.parse_frontmatter(p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        scope = (meta.get("scope") or "").strip()
        scopes[p.stem] = scope
        if scope.startswith("cliente:") and scope[len("cliente:"):]:
            names |= {scope[len("cliente:"):], p.stem}
    return {"scopes": scopes, "names": names}


def check_page(path: Path, schema: dict, wiki: Path, clients: dict | None = None) -> list[str]:
    """Errores de la página `path` según `schema`; lista vacía si es válida.
    `clients`: client_index() ya calculado (si falta, se calcula para esta página)."""
    path, wiki = Path(path), Path(wiki)
    try:
        rel_parts = path.relative_to(wiki).parts
    except ValueError:
        rel_parts = (path.parent.name, path.name)
    rel = "/".join(rel_parts)

    def err(field: str, what: str, expected: str) -> str:
        return f"{rel}: {field}: {what} (esperado: {expected})"

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return [err("fichero", f"no se puede leer ({e})", "texto UTF-8 legible")]

    lines = text.replace("\r\n", "\n").split("\n")
    if lines[0].strip() != "---":
        return [err("frontmatter", "falta el bloque inicial ---", "'---' en la primera línea")]
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return [err("frontmatter", "sin cierre", "línea --- que cierre el bloque")]
    fm = lines[1:end]
    if not any(line.strip() for line in fm):
        return [err("frontmatter", "vacío", "al menos el campo title")]

    errors: list[str] = []
    known = _known_keys(schema)
    lists: dict[str, list[str]] = {}
    current = None
    for n, line in enumerate(fm, start=2):
        if not line.strip():
            continue
        if line[0].isspace() or line.startswith("-"):
            if current is not None and line.strip().startswith("-"):
                item = line.strip()[1:].strip().strip("\"'")
                if item:
                    lists.setdefault(current, []).append(item)
            continue
        m = _KEY_LINE.match(line)
        if not m:
            errors.append(err("frontmatter", f"la línea {n} {line!r} no es 'clave: valor'",
                              "clave: valor, elemento de lista o línea vacía"))
            current = None
            continue
        current = m.group(1)
        value = line[m.end():]
        for g in _GLUED.finditer(value):
            if g.group(1) in known:
                errors.append(err(current, f"el valor lleva pegada la clave '{g.group(1)}:'",
                                  f"una clave por línea: salto de línea antes de '{g.group(1)}:'"))
                break
        if _breaks_yaml(value.strip()):
            errors.append(err(current,
                              "valor sin comillas con ': ' o ' #' "
                              "(rompe a los lectores YAML: jarnaul, bridge)",
                              'el valor entre comillas dobles: clave: "…"'))

    meta, _ = core.parse_frontmatter("---\n" + "\n".join(fm) + "\n---\n")
    meta = {k: v for k, v in meta.items() if _KEY_LINE.match(f"{k}: ")}
    meta.update({k: "" for k in lists})  # block lists are read from `lists`, not twice

    def present(field: str) -> bool:
        v = (meta.get(field) or "").strip()
        return bool(v and v != "[]") or bool(lists.get(field))

    types = schema.get("types", {})
    folder_type = _dir_types(schema).get(rel_parts[0]) if len(rel_parts) == 2 else None
    declared = (meta.get("type") or "").strip()
    if declared and declared not in types:
        errors.append(err("type", f"'{declared}' no existe", "uno de " + ", ".join(types)))
    elif declared and folder_type and declared != folder_type:
        errors.append(err("type", f"'{declared}' no coincide con la carpeta '{rel_parts[0]}/'",
                          f"type: {folder_type}"))
    ttype = folder_type or (declared if declared in types else None)
    if ttype is None and not declared:
        errors.append(err("type", "falta", "uno de " + ", ".join(types)))
    tdef = types.get(ttype, {}) if ttype else {}

    scope_def = schema.get("scope", {}) or {}
    required = list(tdef.get("required", []))
    if scope_def.get("required") and "scope" not in required:
        required.append("scope")
    for field in required:
        if not present(field):
            errors.append(err(field, "falta", f"campo obligatorio para type {ttype}"))

    scope = (meta.get("scope") or "").strip()
    if scope and scope_def.get("pattern") and not re.fullmatch(scope_def["pattern"], scope):
        errors.append(err("scope", f"'{scope}' no es válido", scope_def["pattern"]))

    if scope.startswith("cliente:") or scope == "transferible":
        errors += _client_leaks(scope, meta, lists, clients if clients is not None
                                else client_index(schema, wiki), err)

    for field in DATE_FIELDS:
        v = (meta.get(field) or "").strip()
        if not v:
            continue
        ok = bool(_DATE.match(v))
        if ok:
            try:
                _dt.date.fromisoformat(v)
            except ValueError:
                ok = False
        if not ok:
            errors.append(err(field, f"'{v}' no es una fecha", "YYYY-MM-DD"))

    for key in ("enums", "optional_enums"):
        for field, allowed in tdef.get(key, {}).items():
            v = (meta.get(field) or "").strip()
            if v and v not in allowed:
                errors.append(err(field, f"'{v}' no es válido", ", ".join(allowed)))

    for field in tdef.get("numbers", []):
        v = (meta.get(field) or "").strip()
        if v and not _NUMBER.match(v):
            errors.append(err(field, f"'{v}' no es un número", "número, p. ej. 1250.50"))

    for field, rdef in schema.get("relations", {}).items():
        if field not in meta:
            continue
        allowed = list(rdef.get("to", []))
        expected = "página de tipo " + ", ".join(allowed)
        for slug in _list_values(meta.get(field, "")) + lists.get(field, []):
            found = _find_page(slug, allowed, schema, wiki)
            if found is None:
                errors.append(err(field, f"'{slug}' no existe como página", expected))
            elif found not in allowed:
                errors.append(err(field, f"'{slug}' es de tipo '{found}'", expected))

    for rule in schema.get("rules", []):
        cond = rule.get("if", {})
        if not all(_matches((meta.get(k) or "").strip(), want) for k, want in cond.items()):
            continue
        msg = rule.get("msg", "regla incumplida")
        for field in rule.get("forbid", []):
            if present(field):
                errors.append(err(field, msg, "campo ausente"))
        for field in rule.get("require", []):
            if not present(field):
                errors.append(err(field, msg, "campo presente y no vacío"))

    return errors


def _client_leaks(scope: str, meta: dict, lists: dict, clients: dict, err) -> list[str]:
    """(a) una página `cliente:X` con `aplica_a` a un proyecto de otro cliente;
    (b) una página `transferible` cuyo title o tags nombran a un cliente."""
    errors = []
    if scope.startswith("cliente:"):
        for slug in _list_values(meta.get("aplica_a", "")) + lists.get("aplica_a", []):
            other = clients["scopes"].get(core.norm_project(slug), "")
            if other.startswith("cliente:") and other != scope:
                errors.append(err("aplica_a", f"'{slug}' es del {other} y esta página es de {scope}",
                                  f"proyectos de {scope}, personales o sin cliente"))
        return errors
    tags = {core.norm_project(t) for t in _list_values(meta.get("tags", "")) + lists.get("tags", [])}
    title = f"-{core.slugify(meta.get('title') or '')}-"
    for name in sorted(clients["names"]):
        field = "tags" if name in tags else "title" if f"-{name}-" in title else None
        if field:
            errors.append(err(field, f"una página transferible nombra al cliente {name}",
                              "scope cliente:<slug> o quitar el nombre del cliente"))
    return errors


def _matches(value: str, want) -> bool:
    if isinstance(want, list):
        return value in want
    return value == want
