import json
import os
import sqlite3
import time
from pathlib import Path

import pytest

from memory_boost import core


def refs(results):
    return [r["ref"] for r in results]


def test_recall_finds_page_section(home):
    res = core.recall("SKIP LOCKED")
    assert any(r["ref"].startswith("projects/acme-api.md#architecture") for r in res)


def test_recall_is_accent_insensitive(home):
    (home / "wiki/projects/acme-api.md").write_text(
        "# acme-api\n\n## Sesión\n\nLa sesión de facturación caduca.\n", encoding="utf-8")
    assert core.recall("sesion facturacion")
    assert core.recall("sesión")


def test_recall_sees_new_writes_without_manual_index(home):
    """Regression: the index used to be rebuilt only by a manual command."""
    assert core.recall("zanzibar") == []
    core.save("acme-api", "Investigated the zanzibar timeout")
    res = core.recall("zanzibar")
    assert res and res[0]["kind"] == "log"


def test_recall_drops_deleted_files(home):
    assert core.recall("offline-first")
    (home / "wiki/projects/pixel-notes.md").unlink()
    assert not any("pixel-notes.md" in r for r in refs(core.recall("offline-first")))


def test_freshness_ordering_and_historic_filter(home):
    fresh = [r["freshness"] for r in core.recall("money float cents", limit=10)]
    # No `current` page matches this query; the superseded page is bm25-best but must rank below the rest.
    assert "superseded" in fresh and fresh[0] != "superseded"
    hist = core.recall("Flask", include_historic=True)
    assert any(r["freshness"] == "historic" for r in hist)
    assert all(r["freshness"] != "historic" for r in core.recall("Flask"))


def test_strong_match_beats_fresher_weak_match(home):
    (home / "wiki/decisions/weak.md").write_text(
        "---\ntitle: weak\n---\n# weak\n\nzanahoria morada, zanahoria morada, zanahoria morada.\n")
    (home / "wiki/decisions/fresh.md").write_text(
        "---\ntitle: fresh\nstatus: current\n---\n# fresh\n\n"
        + "Texto largo sin relación con el tema. " * 20 + "Usamos zanahoria en la receta.\n")
    assert core.recall("zanahoria morada")[0]["path"].endswith("weak.md")


def test_decision_past_review_by_needs_review(home):
    p = home / "wiki/decisions/old.md"
    p.write_text("---\ntitle: old\nreview_by: 2000-01-01\n---\n# old\n\nUse tabs.\n")
    assert core.recall("tabs")[0]["freshness"] == "review"


def test_spanish_status_alias(home):
    p = home / "wiki/decisions/es.md"
    p.write_text("---\ntitle: es\nstatus: vigente\n---\n# es\n\nUsar pnpm.\n")
    assert core.recall("pnpm")[0]["freshness"] == "current"


def test_index_is_idempotent(home):
    core.refresh_index(force=True)

    def dump():
        with sqlite3.connect(core.index_path()) as c:
            return c.execute("SELECT ref, freshness, body FROM docs ORDER BY ref").fetchall()

    first = dump()
    stats = core.refresh_index()
    assert stats["indexed"] == 0 and stats["skipped"] > 0
    core.refresh_index(force=True)
    assert dump() == first


def test_unchanged_content_with_new_mtime_is_skipped(home):
    core.refresh_index()
    p = home / "wiki/projects/pixel-notes.md"
    os.utime(p, (time.time() + 5, time.time() + 5))
    assert core.refresh_index()["indexed"] == 0


def test_index_is_per_wiki(home, tmp_path, monkeypatch):
    a = core.index_path()
    monkeypatch.setenv("MEMORY_BOOST_HOME", str(tmp_path / "other"))
    assert core.index_path() != a


def test_brief_for_known_project(home, tmp_path):
    text = core.brief(str(tmp_path / "somewhere" / "acme-api"))["text"]
    assert "acme-api — context" in text
    assert "Moved PDF rendering" in text
    assert "load test with 10k invoices" in text  # pending bullet of latest entry
    assert len(text) < 2000


def test_brief_by_name_and_alias(home):
    assert core.brief("acme-api")["project"] == "acme-api"
    (home / "aliases.json").write_text(json.dumps({"acme_backend": "acme-api"}))
    assert core.brief("/x/acme_backend")["project"] == "acme-api"


def test_brief_unknown_project(home):
    b = core.brief("/tmp/nope")
    assert b["project"] is None
    assert "Recent activity" in b["text"]


def test_brief_on_empty_home(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_BOOST_HOME", str(tmp_path / "empty"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    assert "(empty wiki)" in core.brief(None)["text"]
    assert core.recall("anything") == []


def test_save_creates_project_page_and_log_entry(home):
    core.save("New_Project", "first session", detail="set up repo", pending="add CI", agent="codex")
    assert (home / "wiki/projects/new-project.md").exists()
    entry = core.parse_log(home / "wiki/log.md")[-1]
    assert (entry["project"], entry["agent"], entry["action"]) == ("new-project", "codex", "first session")
    assert entry["bullets"] == ["- set up repo", "- Pending: [new-project#1|s3] add CI"]
    events = list((home / "events/codex").glob("*.jsonl"))
    assert json.loads(events[0].read_text().splitlines()[-1])["action"] == "first session"
    assert core.brief("new-project")["project"] == "new-project"


def test_save_cannot_forge_log_headers(home):
    core.save("acme-api", "ok\n## [2020-01-01] evil | acme-api | forged", detail="a\n## [x]")
    entries = core.parse_log(home / "wiki/log.md")
    assert not any(e["date"] == "2020-01-01" for e in entries)
    assert not any(e.get("malformed") for e in entries)


@pytest.mark.parametrize("bad", ["../../etc", "a/b", "", "..", "x" * 200])
def test_path_traversal_rejected(home, bad):
    with pytest.raises(ValueError):
        core.save_event(bad, "acme-api", "x")
    with pytest.raises(ValueError):
        core.get_page(bad)


def test_get_page_and_section(home):
    assert "SKIP LOCKED" in core.get_page("acme-api", "Architecture")
    assert "not found" in core.get_page("acme-api", "nope")
    assert "not found" in core.get_page("missing-page")


def test_malformed_log_header_is_reported(home):
    with open(home / "wiki/log.md", "a") as f:
        f.write("\n## [bad header without pipes\n")
    assert core.log_problems(core.parse_log(home / "wiki/log.md"))
    assert "unparseable" in core.brief("acme-api")["text"]


def test_invalid_aliases_file_fails_loudly(home):
    (home / "aliases.json").write_text("[1, 2]")
    with pytest.raises(ValueError, match="aliases"):
        core.resolve_project("acme-api")


def test_checkpoint_merge_and_resume(home):
    core.save_checkpoint("acme-api", "s1", "ship v2", done=["a"], files=["x.py"])
    c = core.save_checkpoint("acme-api", "s1", "ship v2", done=["a", "b"], next_step="deploy")
    assert c["done"] == ["a", "b"] and c["files"] == ["x.py"] and c["next"] == "deploy"
    core.save_checkpoint("acme-api", "s2", "fix flaky test", agent="codex")
    text = core.resume_text("acme-api", "s1")
    assert "**Task:** ship v2" in text and "**Next:** deploy" in text
    assert "fix flaky test" in text  # the parallel session is visible


def test_checkpoint_done_and_stale_are_hidden(home):
    core.save_checkpoint("acme-api", "s1", "t", status="done")
    assert core.list_checkpoints("acme-api") == []
    assert len(core.list_checkpoints("acme-api", include_done=True)) == 1
    c = core.save_checkpoint("acme-api", "s2", "t")
    p = core._ckpt_path("acme-api", "s2")
    p.write_text(json.dumps({**c, "updated": "2000-01-01T00:00:00Z"}))
    assert core.list_checkpoints("acme-api") == []


def test_checkpoint_validation(home):
    with pytest.raises(ValueError):
        core.save_checkpoint("acme-api", "s", "t", status="weird")
    with pytest.raises(ValueError):
        core.save_checkpoint("acme-api", "s", "   ")
    with pytest.raises(ValueError):
        core.save_checkpoint("acme-api", "///", "t")
    core._ckpt_path("acme-api", "s").parent.mkdir(parents=True)
    core._ckpt_path("acme-api", "s").write_text("{broken")
    with pytest.raises(ValueError, match="corrupt"):
        core.save_checkpoint("acme-api", "s", "t")


def test_shelf_creates_page_then_appends_in_order(home):
    core.shelf("first idea")
    res = core.shelf("second idea", project="acme_api")
    assert res == {"page": "concepts/idea-shelf.md", "line": "- [2026-09-24] (acme-api) second idea"}
    text = (home / "wiki/concepts/idea-shelf.md").read_text(encoding="utf-8")
    assert text.startswith("---\ntitle: idea-shelf\ncreated: 2026-09-24\nupdated: 2026-09-24\n"
                           "type: concept\nscope: personal\n---\n")
    assert "# Idea shelf" in text
    assert text.endswith("- [2026-09-24] first idea\n- [2026-09-24] (acme-api) second idea\n")


def test_shelf_appends_to_existing_page_without_touching_the_rest(home):
    page = home / "wiki/projects/acme-api.md"
    before = page.read_text(encoding="utf-8")
    core.shelf("sqlite is enough", page="projects/acme-api")
    after = page.read_text(encoding="utf-8")
    assert "updated: 2026-09-24" in after.split("---\n", 2)[1]
    assert after.split("---\n", 2)[2].startswith(before.split("---\n", 2)[2])
    assert after.endswith("- [2026-09-24] sqlite is enough\n")


@pytest.mark.parametrize("page", ["../x", "concepts/../../x", "log", "context/foo", "concepts/a/b",
                                  "concepts/", "/etc/passwd"])
def test_shelf_rejects_pages_outside_the_wiki_dirs(home, page):
    with pytest.raises(ValueError):
        core.shelf("x", page=page)
    assert not (home / "etc").exists()
    assert not (home / "wiki/concepts/idea-shelf.md").exists()


def test_shelf_flattens_multiline_and_caps_length(home):
    res = core.shelf("line one\nline two\n" + "x" * 900)
    assert "\n" not in res["line"]
    assert res["line"].startswith("- [2026-09-24] line one line two xxx")
    assert len(res["line"]) == len("- [2026-09-24] ") + 500


def test_shelved_idea_is_recallable_right_away(home):
    core.shelf("quantize the embedding cache to int8")
    assert any(r["path"].endswith("idea-shelf.md") for r in core.recall("quantize embedding cache"))


def test_slug_folds_accents_instead_of_eating_the_letter():
    assert core.norm_project("Validar código") == "validar-codigo"
    assert core.norm_project("Ánimo_Año") == "animo-ano"
    assert core.norm_project("ジ") == ""          # nothing foldable left: still no crash


def test_status_aliases_cover_common_adr_values():
    for raw, want in [("accepted", "current"), ("Active", "current"), ("proposed", "review"),
                      ("vigente", "current"), ("superseded", "superseded"), ("weird", None)]:
        assert core._status({"status": raw}) == want


def _decision(home, slug, status, created="2026-09-01", review_by="2027-01-01", project="acme-api"):
    (home / "wiki/decisions" / f"{slug}.md").write_text(
        f"---\ntitle: {slug} title\ncreated: {created}\ntype: decision\nscope: personal\n"
        f"status: {status}\nreview_by: {review_by}\nproject: {project}\n---\n# {slug}\n\nBody.\n")


def _pregunta(home, slug, status="abierta", project="acme-api"):
    d = home / "wiki/preguntas"
    d.mkdir(exist_ok=True)
    (d / f"{slug}.md").write_text(
        f"---\ntitle: ¿{slug}?\ncreated: 2026-09-02\ntype: pregunta\nscope: personal\n"
        f"project: {project}\nstatus: {status}\ndecide: user\nopciones: [a, b, c]\n---\n# {slug}\n")


INSTRUCTION = "Antes de proponer o ejecutar algo, contrástalo con estas decisiones y preguntas"


def test_brief_shows_accepted_decisions_only(home):
    _decision(home, "use-uv", "accepted")
    _decision(home, "use-pip", "rejected")
    text = core.brief("acme-api")["text"]
    assert "### acme-api — decisiones vigentes" in text
    assert '- [2026-09-01] use-uv title (review_by 2027-01-01) → memory_page("use-uv")' in text
    assert "use-pip title" not in text


def test_brief_decision_via_aplica_a_and_order(home):
    _decision(home, "older", "accepted", created="2026-01-01")
    _decision(home, "newer", "accepted", created="2026-05-01", project="otro")
    p = home / "wiki/decisions/newer.md"
    p.write_text(p.read_text().replace("project: otro", "project: otro\naplica_a: [otro, acme-api]"))
    text = core.brief("acme-api")["text"]
    assert text.index("newer title") < text.index("older title")


def test_brief_marks_overdue_review_by(home):
    _decision(home, "stale", "accepted", review_by="2026-01-01")  # today pinned to 2026-09-24
    assert "(review_by 2026-01-01; ⚠ vencida)" in core.brief("acme-api")["text"]


def test_brief_shows_open_questions_with_instruction(home):
    _pregunta(home, "monorepo")
    _pregunta(home, "cerrada", status="respondida")
    text = core.brief("acme-api")["text"]
    assert "### acme-api — preguntas abiertas" in text
    assert '- ¿monorepo? (decide: user; opciones: 3) → memory_page("monorepo")' in text
    assert "¿cerrada?" not in text
    assert INSTRUCTION in text and "propón cerrarla." in text


def test_brief_without_decisions_or_questions_has_no_blocks(home):
    _decision(home, "other-proj", "accepted", project="pixel-notes")
    text = core.brief("acme-api")["text"]
    assert "decisiones vigentes" not in text
    assert "preguntas abiertas" not in text
    assert INSTRUCTION not in text


def test_brief_decisions_are_deterministic(home):
    for i in range(10):
        _decision(home, f"d{i}", "accepted", created="2026-09-01")
    _pregunta(home, "q1")
    a, b = core.brief("acme-api")["text"], core.brief("acme-api")["text"]
    assert a == b
    assert sum(1 for line in a.splitlines() if "→ memory_page(\"d" in line) <= core.BRIEF_DECISIONS


# --- brief config from _schema.json: per-project budget and cross-project results ----------

def _schema_with_brief(home, brief_cfg):
    s = {"version": 1, "scope": {"required": False},
         "types": {"project": {"dir": "projects", "required": ["title"]},
                   "decision": {"dir": "decisions", "required": ["title"]},
                   "concept": {"dir": "concepts", "required": ["title"]},
                   "context": {"dir": "context", "required": ["title"]},
                   "oferta": {"dir": "ofertas", "required": ["title"]}},
         "relations": {}, "rules": [], "brief": brief_cfg}
    (home / "wiki/_schema.json").write_text(json.dumps(s), encoding="utf-8")


def _result_page(home, sub, slug, *, project="pixel-notes", scope="transferible", resultado="erronea",
                 created="2026-09-01", extra=""):
    d = home / "wiki" / sub
    d.mkdir(exist_ok=True)
    proj = f"project: {project}\n" if project else ""
    (d / f"{slug}.md").write_text(
        f"---\ntitle: {slug} title\ncreated: {created}\nscope: {scope}\nstatus: accepted\n{proj}"
        f"resultado: {resultado}\naprendizaje: aprendido {slug}\nevidencia: algo\n{extra}---\n# {slug}\n")


CROSS = "### De otros proyectos — decisiones y ofertas con resultado"


def test_brief_uses_project_budget_unless_explicit(home):
    for i in range(40):
        _decision(home, f"decision-con-nombre-largo-{i:02d}", "accepted")
    small = core.brief("acme-api")["text"]
    _schema_with_brief(home, {"acme-api": {"budget": 6000}})
    big = core.brief("acme-api")["text"]
    assert len(big) > len(small)
    assert core.brief("acme-api", budget=1200)["text"] == small
    assert core.brief("pixel-notes")["text"] == core.brief("pixel-notes", budget=1200)["text"]


def test_brief_cross_block_toggles(home):
    _result_page(home, "decisions", "mal-cache", created="2026-08-01")
    _result_page(home, "decisions", "bien-cola", resultado="acertada", created="2026-09-01")
    _result_page(home, "decisions", "propia", project="acme-api", resultado="sin_verificar")
    _schema_with_brief(home, {"acme-api": {"cross": False}})
    text = core.brief("acme-api")["text"]
    assert CROSS not in text
    assert "### Sin verificar\n- [2026-09-01] propia title" in text  # does not depend on cross
    _schema_with_brief(home, {"acme-api": {"cross": True}})
    text = core.brief("acme-api")["text"]
    assert CROSS in text
    assert ('- [pixel-notes] mal-cache title — erronea: aprendido mal-cache → memory_page("mal-cache")'
            in text)
    assert text.index("bien-cola title") < text.index("mal-cache title")
    assert "### Sin verificar\n- [2026-09-01] propia title" in text
    assert "Esto se probó pero no se verificó: no lo trates como hecho" in text
    assert "propia title — " not in text  # own pages are not "from other projects"


def test_brief_cross_shows_own_results_apart(home):
    _schema_with_brief(home, {"acme-api": {"cross": True}})
    _result_page(home, "decisions", "propia-mal", project="acme-api", scope="personal", created="2026-08-01")
    _result_page(home, "decisions", "propia-bien", project="acme-api", resultado="acertada",
                 created="2026-09-01")
    text = core.brief("acme-api")["text"]
    own = text.split("### acme-api — lo que ya salió bien o mal\n")[1].split("\n\n")[0]
    assert own.splitlines()[:2] == [
        '- [2026-09-01] propia-bien title — acertada: aprendido propia-bien → memory_page("propia-bien")',
        '- [2026-08-01] propia-mal title — erronea: aprendido propia-mal → memory_page("propia-mal")']
    assert CROSS not in text  # nothing from other projects
    _schema_with_brief(home, {"acme-api": {"cross": False}})
    assert "lo que ya salió bien o mal" in core.brief("acme-api")["text"]  # does not depend on cross


def _set_scope(home, project, scope):
    p = home / "wiki" / "projects" / f"{project}.md"
    text = "".join(ln for ln in p.read_text().splitlines(keepends=True) if not ln.startswith("scope:"))
    p.write_text(text.replace("---\ntitle:", f"---\nscope: {scope}\ntitle:", 1))


def test_brief_cross_skips_other_clients_and_unlinked_pages(home):
    _schema_with_brief(home, {"acme-api": {"cross": True}})
    _set_scope(home, "acme-api", "cliente:acme")
    _result_page(home, "ofertas", "oferta-otro", project=None, scope="cliente:otro",
                 extra="cliente: otro\naplica_a: [acme-api]\n")
    _result_page(home, "decisions", "personal-sin-enlace", scope="personal")
    _result_page(home, "decisions", "personal-enlazada", scope="personal", extra="aplica_a: [acme-api]\n")
    _result_page(home, "decisions", "pendiente", resultado="pendiente")
    text = core.brief("acme-api")["text"]
    assert "oferta-otro title" not in text
    assert "personal-sin-enlace title" not in text
    assert "pendiente title" not in text
    assert "- [pixel-notes] personal-enlazada title — erronea" in text


def test_brief_cross_is_deterministic_and_capped(home):
    _schema_with_brief(home, {"acme-api": {"cross": True, "budget": 20000}})
    for i in range(15):
        _result_page(home, "decisions", f"r{i:02d}", created="2026-09-01")
    a, b = core.brief("acme-api")["text"], core.brief("acme-api")["text"]
    assert a == b
    block = a.split(CROSS)[1].split("\n\n")[0]
    assert sum(1 for line in block.splitlines() if line.startswith("- [")) == core.BRIEF_CROSS
    assert f"- (+{15 - core.BRIEF_CROSS} más → memory_recall)" in block


# --- balanced brief: blocks without cross, caps, global decisions, resultado suffix ---------

def test_brief_own_results_and_unverified_without_schema(home):
    _result_page(home, "decisions", "propia-bien", project="acme-api", scope="personal", resultado="acertada")
    _result_page(home, "decisions", "propia-sv", project="acme-api", scope="personal",
                 resultado="sin_verificar")
    _result_page(home, "decisions", "ajena", created="2026-08-01")
    text = core.brief("acme-api")["text"]
    assert "### acme-api — lo que ya salió bien o mal\n- [2026-09-01] propia-bien title" in text
    assert "### Sin verificar\n- [2026-09-01] propia-sv title" in text
    assert CROSS not in text and "ajena title" not in text


def test_brief_decisions_cap_from_schema_with_more_line(home):
    for i in range(6):
        _decision(home, f"d{i}", "accepted", created=f"2026-09-0{i + 1}")
    _schema_with_brief(home, {"acme-api": {"decisions": 2, "budget": 20000}})
    block = core.brief("acme-api")["text"].split("decisiones vigentes\n")[1].split("\n\n")[0]
    lines = [ln for ln in block.splitlines() if ln.startswith("- ")]
    assert lines[:2] == ['- [2026-09-06] d5 title (review_by 2027-01-01) → memory_page("d5")',
                         '- [2026-09-05] d4 title (review_by 2027-01-01) → memory_page("d4")']
    assert lines[2] == "- (+4 más → memory_recall)"
    _schema_with_brief(home, {"acme-api": {"budget": 20000}})
    block = core.brief("acme-api")["text"].split("decisiones vigentes\n")[1].split("\n\n")[0]
    assert "(+" not in block  # 6 <= BRIEF_DECISIONS


def test_brief_cross_scopes_from_schema(home):
    _result_page(home, "decisions", "personal-ajena", scope="personal")
    _result_page(home, "decisions", "cliente-ajena", scope="cliente:otro")
    _set_scope(home, "acme-api", "personal")
    _schema_with_brief(home, {"acme-api": {"cross": True}})
    assert "personal-ajena title" not in core.brief("acme-api")["text"]
    _schema_with_brief(home, {"acme-api": {"cross": True,
                                           "cross_scopes": ["transferible", "personal", "cliente:otro"]}})
    text = core.brief("acme-api")["text"]
    assert "- [pixel-notes] personal-ajena title — erronea" in text
    assert "cliente-ajena title" not in text  # a client scope never travels to another project
    _set_scope(home, "acme-api", "transferible")
    _result_page(home, "decisions", "cliente-enlazada", scope="cliente:otro", extra="aplica_a: [acme-api]\n")
    assert "cliente-enlazada title" not in core.brief("acme-api")["text"]


def test_brief_index_slice_is_smaller_with_project(home):
    for i in range(60):
        _decision(home, f"decision-de-indice-largo-{i:02d}", "rejected")
    def idx(text):
        return text.split("### Index\n")[1].split("\n\n")[0]

    with_project = idx(core.brief("acme-api")["text"])
    without = idx(core.brief(None)["text"])
    assert len(with_project) <= 1200 * 3 // 12 + 60 < len(without)


def test_brief_global_decisions_block(home):
    for i in range(7):
        _decision(home, f"g{i}", "accepted", created=f"2026-08-0{i + 1}", project="global")
    _decision(home, "g-rechazada", "rejected", project="global")
    _decision(home, "local", "accepted")
    (home / "wiki/decisions/g-cliente.md").write_text(
        "---\ntitle: g-cliente title\ncreated: 2026-08-09\nscope: cliente:otro\nstatus: accepted\n"
        "project: global\n---\n# g\n")
    _set_scope(home, "acme-api", "cliente:acme")
    _schema_with_brief(home, {"acme-api": {"budget": 20000}})
    text = core.brief("acme-api")["text"]
    assert text.index("decisiones vigentes") < text.index("### Decisiones globales")
    block = text.split("### Decisiones globales\n")[1].split("\n\n")[0]
    lines = [ln for ln in block.splitlines() if ln.startswith("- ")]
    assert [ln.split("]")[1].split(" title")[0].strip() for ln in lines[:5]] == ["g6", "g5", "g4", "g3", "g2"]
    assert lines[5] == "- (+2 más → memory_recall)"
    assert "g-rechazada" not in block and "g-cliente" not in text  # catalog hides it too
    assert core.brief("acme-api")["text"] == text


def test_brief_current_decision_marks_unverified_result(home):
    for slug, res in (("dv-ok", "acertada"), ("dv-sv", "sin_verificar"), ("dv-pe", "pendiente"),
                      ("dv-er", "erronea")):
        _decision(home, slug, "accepted")
        p = home / "wiki/decisions" / f"{slug}.md"
        p.write_text(p.read_text().replace("project: acme-api", f"project: acme-api\nresultado: {res}"))
    text = core.brief("acme-api")["text"]
    block = text.split("decisiones vigentes\n")[1].split("\n\n")[0]
    assert "- [2026-09-01] dv-ok title (review_by" in block
    assert "- [2026-09-01] dv-sv title [sin_verificar] (review_by" in block
    assert "- [2026-09-01] dv-pe title [pendiente] (review_by" in block
    assert "- [2026-09-01] dv-er title [erronea] (review_by" in block


# --- client isolation (scope_visible) -----------------------------------------

@pytest.mark.parametrize("caller_scope,visible", [
    ("cliente:acme", False), ("transferible", False), ("personal", True), (None, True),
    ("cliente:otro", True)])
def test_scope_visible_rule(home, caller_scope, visible):
    if caller_scope:
        _set_scope(home, "acme-api", caller_scope)
    assert core.scope_visible("cliente:otro", "acme-api") is visible
    assert core.scope_visible("transferible", "acme-api") and core.scope_visible("personal", "acme-api")
    assert core.scope_visible(None, "acme-api")
    assert core.scope_visible("cliente:otro", None) and core.scope_visible("cliente:otro", "nope")


def _client_decision(home, slug, scope="cliente:otro", extra=""):
    (home / "wiki/decisions" / f"{slug}.md").write_text(
        f"---\ntitle: {slug} title\ncreated: 2026-09-01\nscope: {scope}\nstatus: accepted\n"
        f"review_by: 2027-01-01\n{extra}---\n# {slug}\n\nzanahoriasecreta del cliente\n")


def test_recall_hides_other_clients_pages(home):
    _client_decision(home, "secreto-otro")
    assert core.recall("zanahoriasecreta")  # no caller: visible
    _set_scope(home, "acme-api", "cliente:acme")
    assert core.recall("zanahoriasecreta", caller="acme-api") == []
    _set_scope(home, "pixel-notes", "personal")
    assert [h["path"] for h in core.recall("zanahoriasecreta", caller="pixel-notes")] == \
        ["decisions/secreto-otro.md"]


def test_old_index_without_scope_is_rebuilt(home):
    core.refresh_index()
    conn = sqlite3.connect(core.index_path())
    conn.executescript("DROP TABLE docs_fts; DROP TABLE docs; DROP TABLE files; "
                       "CREATE TABLE docs(id INTEGER PRIMARY KEY, ref TEXT UNIQUE, path TEXT, kind TEXT, "
                       "project TEXT, title TEXT, date TEXT, freshness TEXT, body TEXT); "
                       "PRAGMA user_version = 1;")
    conn.close()
    _client_decision(home, "secreto-otro")
    _set_scope(home, "acme-api", "transferible")
    assert core.recall("zanahoriasecreta", caller="acme-api") == []
    assert core.recall("zanahoriasecreta")


def test_catalog_omits_invisible_slugs(home):
    _client_decision(home, "secreto-otro")
    _set_scope(home, "legacy-dashboard", "cliente:otro")
    _set_scope(home, "acme-api", "cliente:acme")
    text = core.brief("acme-api")["text"]
    assert "secreto-otro" not in text and "legacy-dashboard" not in text
    assert "secreto-otro" in core.brief("pixel-notes")["text"]


def test_current_decisions_via_aplica_a_respect_client_scope(home):
    _client_decision(home, "decision-otro", extra="aplica_a: [acme-api]\n")
    assert "decision-otro title" in core.brief("acme-api")["text"]  # acme-api without scope
    _set_scope(home, "acme-api", "cliente:acme")
    assert "decision-otro title" not in core.brief("acme-api")["text"]
    _set_scope(home, "acme-api", "cliente:otro")
    assert "decision-otro title" in core.brief("acme-api")["text"]


def test_unverified_and_own_results_respect_client_scope(home):
    _schema_with_brief(home, {"acme-api": {"cross": True}})
    _result_page(home, "decisions", "sinver-otro", scope="cliente:otro", resultado="sin_verificar",
                 extra="aplica_a: [acme-api]\n")
    _result_page(home, "decisions", "propia-otro", project="acme-api", scope="cliente:otro")
    _set_scope(home, "acme-api", "cliente:acme")
    text = core.brief("acme-api")["text"]
    assert "sinver-otro title" not in text and "propia-otro title" not in text
    _set_scope(home, "acme-api", "personal")
    text = core.brief("acme-api")["text"]
    assert "sinver-otro title" in text and "propia-otro title" in text


def test_cross_hides_client_pages_from_transferible_project(home):
    _schema_with_brief(home, {"acme-api": {"cross": True}})
    _result_page(home, "ofertas", "oferta-otro", project=None, scope="cliente:otro",
                 extra="cliente: otro\naplica_a: [acme-api]\n")
    _set_scope(home, "acme-api", "transferible")
    assert "oferta-otro title" not in core.brief("acme-api")["text"]
    _set_scope(home, "acme-api", "cliente:otro")
    assert "oferta-otro title" in core.brief("acme-api")["text"]


def test_recall_by_project_returns_its_decision(home):
    (home / "wiki/decisions/tarifa-hora.md").write_text(
        "---\ntitle: tarifa hora\nstatus: accepted\nreview_by: 2027-01-01\n"
        "project: [Autonomo, acme-api]\n---\n# tarifa\n\nCobrar zanahoriatarifa por hora.\n")
    hits = core.recall("zanahoriatarifa", project="autonomo")
    assert [h["path"] for h in hits] == ["decisions/tarifa-hora.md"]
    assert hits[0]["project"] == "autonomo"


def test_historic_with_resultado_is_recalled_without_it_is_not(home):
    for slug, extra in (("con-resultado", "resultado: erronea\n"), ("sin-resultado", "")):
        (home / "wiki/decisions" / f"{slug}.md").write_text(
            f"---\ntitle: {slug}\nstatus: rejected\n{extra}---\n# {slug}\n\nzanahoriahistorica.\n")
    hits = core.recall("zanahoriahistorica")
    assert [h["path"] for h in hits] == ["decisions/con-resultado.md"]
    assert hits[0]["freshness"] == "historic"
    assert len(core.recall("zanahoriahistorica", include_historic=True)) == 2


def test_block_list_reads_like_inline_list():
    inline, _ = core.parse_frontmatter("---\ntitle: x\nproject: [a, b]\ntags: []\n---\nbody\n")
    block, _ = core.parse_frontmatter(
        "---\ntitle: x\nproject:\n  - a\n  - \"b\"\ntags: []\n---\nbody\n")
    assert block == inline
    assert core._fm_list(block["project"]) == ["a", "b"]
    empty, _ = core.parse_frontmatter("---\ntitle: x\nproject:\n---\n")
    assert empty == {"title": "x", "project": ""}


# --- writers produce pages valid under a schema with scope required -----------------------

def _scope_required_schema(home):
    s = {"version": 1,
         "scope": {"required": True, "pattern": "^(transferible|personal|cliente:[a-z0-9][a-z0-9-]*)$"},
         "types": {"project": {"dir": "projects", "required": ["title", "created", "type", "scope"]},
                   "decision": {"dir": "decisions", "required": ["title", "created", "type", "scope"]},
                   "concept": {"dir": "concepts", "required": ["title", "created", "type", "scope"]},
                   "context": {"dir": "context", "required": ["title", "type", "scope"]}},
         "relations": {}, "rules": []}
    (home / "wiki/_schema.json").write_text(json.dumps(s), encoding="utf-8")


def test_save_and_shelf_write_pages_valid_with_required_scope(home):
    from memory_boost import schema
    _scope_required_schema(home)
    wiki = home / "wiki"
    sch = schema.load_schema(wiki)
    core.save("brand-new-proj", "first session")
    page = wiki / "projects/brand-new-proj.md"
    assert schema.check_page(page, sch, wiki) == []
    assert "scope: personal" in page.read_text(encoding="utf-8")
    for target in ("concepts/fresh-shelf", "projects/shelf-proj", "decisions/shelf-dec"):
        out = core.shelf("an idea: with colon", page=target)
        assert schema.check_page(wiki / out["page"], sch, wiki) == [], target
    # an existing page without type/scope gets them added, keeping what it had
    (wiki / "concepts/old-shelf.md").write_text("---\ntitle: old-shelf\ncreated: 2026-01-01\n---\n# x\n",
                                                encoding="utf-8")
    out = core.shelf("otra idea", page="concepts/old-shelf")
    text = (wiki / out["page"]).read_text(encoding="utf-8")
    assert schema.check_page(wiki / out["page"], sch, wiki) == []
    assert "type: concept" in text and "scope: personal" in text and "created: 2026-01-01" in text


# --- preguntas y ofertas nacen por tool/CLI (save_question, close_question, save_offer) ---------

ONTO_QO = {
    "version": 1, "scope": {"required": False},
    "types": {
        "project": {"dir": "projects", "required": ["title"]},
        "decision": {"dir": "decisions", "required": ["title"]},
        "concept": {"dir": "concepts", "required": ["title"]},
        "context": {"dir": "context", "required": ["title"]},
        "pregunta": {"dir": "preguntas",
                     "required": ["title", "created", "type", "scope", "project", "status", "decide"],
                     "enums": {"status": ["abierta", "respondida", "descartada"],
                               "decide": ["user", "agent", "client"]}},
        "oferta": {"dir": "ofertas",
                   "required": ["title", "created", "type", "scope", "cliente", "status", "project"],
                   "enums": {"status": ["borrador", "enviada", "aceptada", "rechazada", "caducada"]}},
    },
    "relations": {"resuelta_por": {"to": ["decision"]}}, "rules": [],
}


def _onto(home):
    (home / "wiki/_schema.json").write_text(json.dumps(ONTO_QO), encoding="utf-8")
    _set_scope(home, "acme-api", "personal")


def test_save_question_opens_valid_page_and_reaches_brief(home):
    from memory_boost import schema
    _onto(home)
    p = core.save_question("acme-api", "¿Monorepo: sí o no?", "user", postura="sí, por CI # simple")
    assert p == home / "wiki/preguntas/monorepo-si-o-no.md"
    meta, _ = core.parse_frontmatter(p.read_text())
    assert (meta["status"], meta["scope"], meta["project"], meta["decide"]) == \
        ("abierta", "personal", "acme-api", "user")
    assert schema.check_page(p, schema.load_schema(home / "wiki"), home / "wiki") == []
    text = core.brief("acme-api")["text"]
    assert '¿Monorepo: sí o no? (decide: user; opciones: 0) → memory_page("monorepo-si-o-no")' in text
    with pytest.raises(ValueError, match="already exists"):
        core.save_question("acme-api", "¿Monorepo: sí o no?", "user")


def test_save_question_invalid_is_not_written(home):
    _onto(home)
    with pytest.raises(ValueError, match="decide"):
        core.save_question("acme-api", "¿Quién?", "nadie")
    assert not (home / "wiki/preguntas/quien.md").exists()


def test_close_question_and_it_leaves_the_brief(home):
    _onto(home)
    _decision(home, "usar-monorepo", "accepted")
    core.save_question("acme-api", "¿Monorepo?", "user", opciones=["sí", "no, dos repos"])
    p = core.close_question("monorepo", resuelta_por="usar-monorepo")
    meta, _ = core.parse_frontmatter(p.read_text())
    assert (meta["status"], meta["resuelta_por"], meta["updated"]) == \
        ("respondida", "usar-monorepo", "2026-09-24")
    assert "¿Monorepo?" not in core.brief("acme-api")["text"]
    with pytest.raises(ValueError, match="no existe"):
        core.close_question("monorepo", status="descartada", resuelta_por="no-hay")
    assert core.parse_frontmatter(p.read_text())[0]["status"] == "respondida"  # undone
    with pytest.raises(ValueError, match="invalid status"):
        core.close_question("monorepo", status="abierta")


def test_question_without_type_in_schema_fails_clearly(home):
    with pytest.raises(ValueError, match="no declara el tipo 'pregunta'"):
        core.save_question("acme-api", "¿X?", "user")


def test_question_goes_to_staging_with_agent(home, monkeypatch):
    _onto(home)
    monkeypatch.setenv("MEMORY_BOOST_STAGING_AGENT", "bot")
    p = core.save_question("acme-api", "¿Staging?", "agent")
    assert p == home / "wiki/staging/bot/staging.md"
    assert not (home / "wiki/preguntas").exists()


def test_save_offer_valid_and_update_keeps_created(home):
    from memory_boost import schema
    _onto(home)
    p = core.save_offer("acme-api", "mr-inmo", "Web MR: fase 1", "enviada", importe=1250.5,
                        body="Alcance: landing.")
    meta, body = core.parse_frontmatter(p.read_text())
    assert p == home / "wiki/ofertas/web-mr-fase-1.md"
    assert (meta["scope"], meta["cliente"], meta["importe"], meta["moneda"]) == \
        ("cliente:mr-inmo", "mr-inmo", "1250.5", "EUR")
    assert 'title: "Web MR: fase 1"' in p.read_text()
    assert schema.check_page(p, schema.load_schema(home / "wiki"), home / "wiki") == []
    p2 = core.save_offer("acme-api", "mr-inmo", "Web MR: fase 1", "aceptada", importe=1250.5)
    meta2, body2 = core.parse_frontmatter(p2.read_text())
    assert (meta2["status"], meta2["created"]) == ("aceptada", meta["created"])
    assert "Alcance: landing." in body2 and body2.count("# Web MR") == 1
    with pytest.raises(ValueError, match="status"):
        core.save_offer("acme-api", "mr-inmo", "Web MR: fase 1", "ganada")
    assert core.parse_frontmatter(p.read_text())[0]["status"] == "aceptada"


def _quote_event(project, amount, ref="docs/presupuesto-web.pdf", status="sent", orgs=None):
    core.save_full(project, "presupuesto enviado", agent="test", orgs=orgs,
                   money=[{"kind": "quote", "status": status, "ref": ref, "amount": amount,
                           "currency": "EUR"},
                          {"kind": "invoice", "status": "sent", "ref": "f.pdf", "amount": 9}])


def test_offer_drafts_dry_run_apply_and_idempotent(home):
    from memory_boost import staging
    _onto(home)
    _set_scope(home, "acme-api", "cliente:acme")
    _quote_event("acme-api", 1200)
    _quote_event("acme-api", 1200, status="accepted")   # same key: one draft, latest status
    _quote_event("pixel-notes", 300, orgs=["org:Nova Labs"])
    core.save_offer("acme-api", "acme", "Ya existe", "enviada", importe=999)
    _quote_event("acme-api", 999)                        # an offer already has it
    drafts = core.offer_drafts()
    assert sorted((d["project"], d["cliente"], d["importe"], d["status"]) for d in drafts) == [
        ("acme-api", "acme", "1200", "aceptada"), ("pixel-notes", "nova-labs", "300", "enviada")]
    assert not (home / "wiki/staging/drafts").exists()   # dry-run writes nothing
    written = core.offer_drafts(apply=True)
    files = sorted((home / "wiki/staging/drafts").glob("*.md"))
    assert [f.name for f in files] == sorted(Path(d["path"]).name for d in written) and len(files) == 2
    assert core.offer_drafts() == [] and core.offer_drafts(apply=True) == []
    assert sorted((home / "wiki/staging/drafts").glob("*.md")) == files
    res = staging.merge(dry_run=True)
    assert len(res["moved"]) == 2 and not res["rejected"]
