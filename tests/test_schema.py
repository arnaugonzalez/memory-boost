import copy
import json

import pytest

from memory_boost import core, schema

ONTOLOGY = {
    "version": 1,
    "scope": {"required": True, "pattern": "^(transferible|personal|cliente:[a-z0-9][a-z0-9-]*)$"},
    "types": {
        "project": {"dir": "projects", "required": ["title", "created", "type", "scope"]},
        "decision": {
            "dir": "decisions",
            "required": ["title", "created", "type", "scope", "status", "review_by", "project"],
            "enums": {"status": ["proposed", "accepted", "rejected", "superseded"]},
        },
        "concept": {"dir": "concepts", "required": ["title", "created", "scope"]},
        "context": {"dir": "context", "required": ["title", "type", "scope"]},
        "pregunta": {
            "dir": "preguntas",
            "required": ["title", "created", "type", "scope", "project", "status", "decide", "opciones"],
            "enums": {"status": ["abierta", "respondida", "descartada"],
                      "decide": ["user", "agent", "client"]},
        },
        "cliente": {"dir": "clientes", "required": ["title", "created", "type", "scope"]},
        "oferta": {
            "dir": "ofertas",
            "required": ["title", "created", "type", "scope", "cliente", "status"],
            "enums": {"status": ["borrador", "enviada", "aceptada", "rechazada", "caducada"]},
        },
        "patron": {"dir": "patrones", "required": ["title", "created", "type", "scope"]},
        "invariante": {"dir": "invariantes", "required": ["title", "created", "type", "scope"]},
    },
    "relations": {
        "aplica_a": {"to": ["project", "cliente"]},
        "transferido_de": {"to": ["project", "cliente", "decision", "concept", "patron"]},
        "bloqueado_por": {"to": ["decision", "pregunta", "project"]},
        "reemplaza_a": {"to": ["decision", "patron", "invariante", "oferta"]},
    },
    "rules": [
        {"if": {"scope": "transferible"}, "forbid": ["cliente"],
         "msg": "una página transferible no puede nombrar un cliente: "
                "usa scope cliente:<slug> o quita el campo"},
    ],
}


@pytest.fixture
def wiki(tmp_path):
    w = tmp_path / "wiki"
    w.mkdir()
    (w / "_schema.json").write_text(json.dumps(ONTOLOGY), encoding="utf-8")
    write(w, "projects/acme.md", "title: acme\ncreated: 2026-01-10\ntype: project\nscope: transferible\n")
    return w


def write(wiki, rel, text):
    p = wiki / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def errors_of(wiki, rel, text):
    p = write(wiki, rel, text)
    return schema.check_page(p, schema.load_schema(wiki), wiki)


VALID = {
    "projects/acme-api.md": "title: acme-api\ncreated: 2026-01-10\ntype: project\nscope: transferible\n",
    "decisions/usar-postgres.md": ("title: Usar Postgres\ncreated: 2026-01-10\ntype: decision\n"
                                   "scope: transferible\nstatus: accepted\n"
                                   "review_by: 2027-01-01\nproject: acme\n"),
    "concepts/dinero-en-centimos.md": "title: Dinero en céntimos\ncreated: 2026-01-12\nscope: personal\n",
    "context/preferencias.md": "title: Preferencias\ntype: context\nscope: personal\n",
    "preguntas/precio.md": ("title: ¿Precio final?\ncreated: 2026-11-01\ntype: pregunta\nscope: personal\n"
                            "project: acme\nstatus: abierta\ndecide: user\nopciones: [sí, no]\n"),
    "clientes/mrimmobiliaria.md": ("title: MR Inmobiliaria\ncreated: 2026-02-01\ntype: cliente\n"
                                   "scope: cliente:mrimmobiliaria\n"),
    "ofertas/oferta-1.md": ("title: Oferta 1\ncreated: 2026-03-01\ntype: oferta\n"
                            "scope: cliente:mrimmobiliaria\ncliente: mrimmobiliaria\nstatus: borrador\n"),
    "patrones/reintentos.md": "title: Reintentos\ncreated: 2026-04-01\ntype: patron\nscope: transferible\n",
    "invariantes/sin-float.md": ("title: Sin float\ncreated: 2026-04-02\ntype: invariante\n"
                                 "scope: transferible\n"),
}


@pytest.mark.parametrize("rel", sorted(VALID))
def test_valid_page_of_each_type_passes(wiki, rel):
    assert errors_of(wiki, rel, "---\n" + VALID[rel] + "---\n# cuerpo\n") == []


def test_valid_relation_to_existing_page_passes(wiki):
    text = "---\ntitle: Idea\ncreated: 2026-01-12\nscope: transferible\naplica_a: [acme]\n---\n"
    assert errors_of(wiki, "concepts/idea.md", text) == []


def test_relation_as_block_list_is_checked(wiki):
    text = "---\ntitle: Idea\ncreated: 2026-01-12\nscope: personal\naplica_a:\n  - acme\n  - nadie\n---\n"
    assert errors_of(wiki, "concepts/idea.md", text) == [
        "concepts/idea.md: aplica_a: 'nadie' no existe como página (esperado: página de tipo project, cliente)"]


def test_frontmatter_glued_to_value_is_reported(wiki):
    text = ("---\ntitle: Decisión\ncreated: 2026-01-10\nupdated: 2026-11-17type: project\n"
            "scope: transferible\n---\n")
    errs = errors_of(wiki, "projects/pegado.md", text)
    assert any(e.startswith("projects/pegado.md: updated:") and "'type:'" in e for e in errs)
    assert any(e.startswith("projects/pegado.md: updated:") and "no es una fecha" in e for e in errs)


def test_line_that_is_not_key_value_is_reported(wiki):
    text = "---\ntitle: X\ncreated: 2026-01-10\nscope: personal\nesto no es una clave\n---\n"
    errs = errors_of(wiki, "concepts/x.md", text)
    assert len(errs) == 1
    assert errs[0].startswith("concepts/x.md: frontmatter: la línea 5 'esto no es una clave'")


def test_type_in_wrong_folder_is_reported(wiki):
    text = "---\ntitle: Uno\ncreated: 2026-01-10\ntype: project\nscope: transferible\nstatus: accepted\n" \
           "review_by: 2027-01-01\nproject: acme\n---\n"
    errs = errors_of(wiki, "decisions/uno.md", text)
    assert errs == ["decisions/uno.md: type: 'project' no coincide con la carpeta 'decisions/' "
                    "(esperado: type: decision)"]


def test_unknown_type_is_reported(wiki):
    errs = errors_of(wiki, "concepts/x.md", "---\ntitle: X\ncreated: 2026-01-10\nscope: personal\n"
                     "type: nota\n---\n")
    assert len(errs) == 1
    assert errs[0].startswith("concepts/x.md: type: 'nota' no existe (esperado: uno de project, decision")


def test_invalid_scope_is_reported(wiki):
    errs = errors_of(wiki, "concepts/x.md", "---\ntitle: X\ncreated: 2026-01-10\nscope: Acme Corp\n---\n")
    assert len(errs) == 1
    assert errs[0].startswith("concepts/x.md: scope: 'Acme Corp' no es válido (esperado: ")


def test_transferible_page_naming_a_cliente_is_reported(wiki):
    text = "---\ntitle: X\ncreated: 2026-01-10\nscope: transferible\ncliente: mrimmobiliaria\n---\n"
    errs = errors_of(wiki, "concepts/x.md", text)
    assert len(errs) == 1
    assert "no puede nombrar un cliente" in errs[0]
    assert errs[0].startswith("concepts/x.md: cliente:")


def test_relation_to_missing_page_is_reported(wiki):
    text = "---\ntitle: X\ncreated: 2026-01-10\nscope: personal\naplica_a: [no-existe]\n---\n"
    errs = errors_of(wiki, "concepts/x.md", text)
    assert errs == ["concepts/x.md: aplica_a: 'no-existe' no existe como página "
                    "(esperado: página de tipo project, cliente)"]


def test_relation_to_disallowed_type_is_reported(wiki):
    write(wiki, "decisions/d1.md", "---\ntitle: D1\ncreated: 2026-01-10\ntype: decision\nscope: personal\n"
          "status: accepted\nreview_by: 2027-01-01\nproject: acme\n---\n")
    text = ("---\ntitle: X\ncreated: 2026-01-10\nscope: personal\n"
            "aplica_a: [d1]\n---\n")
    errs = errors_of(wiki, "concepts/x.md", text)
    assert errs == ["concepts/x.md: aplica_a: 'd1' es de tipo 'decision' "
                    "(esperado: página de tipo project, cliente)"]


def test_missing_schema_uses_default_and_accepts_current_pages(home):
    wiki = home / "wiki"
    assert not (wiki / "_schema.json").exists()
    sch = schema.load_schema(wiki)
    pages = [p for sub in ("projects", "decisions", "concepts", "context")
             for p in sorted((wiki / sub).glob("*.md"))]
    assert pages
    for p in pages:
        assert schema.check_page(p, sch, wiki) == [], p


def test_unicode_title_passes(wiki):
    text = "---\ntitle: Canción de año — ñandú “citas”\ncreated: 2026-01-10\nscope: personal\n---\n"
    assert errors_of(wiki, "concepts/unicode.md", text) == []


def test_empty_frontmatter_is_reported(wiki):
    errs = errors_of(wiki, "concepts/vacio.md", "---\n---\n# Cuerpo\n")
    assert errs == ["concepts/vacio.md: frontmatter: vacío (esperado: al menos el campo title)"]


def test_empty_file_is_reported(wiki):
    errs = errors_of(wiki, "concepts/nada.md", "")
    assert len(errs) == 1
    assert errs[0].startswith("concepts/nada.md: frontmatter: falta el bloque inicial ---")


def test_missing_required_fields_are_reported(wiki):
    errs = errors_of(wiki, "decisions/sin-campos.md", "---\ntitle: Sin campos\n---\n")
    fields = {e.split(": ")[1] for e in errs}
    assert {"created", "type", "scope", "status", "review_by", "project"} <= fields


def test_enum_and_date_format_are_reported(wiki):
    text = ("---\ntitle: D\ncreated: 10/01/2026\ntype: decision\nscope: personal\nstatus: quizas\n"
            "review_by: 2027-01-01\nproject: acme\n---\n")
    errs = errors_of(wiki, "decisions/d.md", text)
    assert "decisions/d.md: created: '10/01/2026' no es una fecha (esperado: YYYY-MM-DD)" in errs
    assert any(e.startswith("decisions/d.md: status: 'quizas' no es válido") for e in errs)


def test_impossible_date_is_reported(wiki):
    errs = errors_of(wiki, "concepts/x.md", "---\ntitle: X\ncreated: 2026-02-30\nscope: personal\n---\n")
    assert errs == ["concepts/x.md: created: '2026-02-30' no es una fecha (esperado: YYYY-MM-DD)"]


def test_unclosed_frontmatter_is_reported(wiki):
    errs = errors_of(wiki, "concepts/abierto.md", "---\ntitle: Abierto\ncreated: 2026-01-10\n# cuerpo\n")
    assert errs == ["concepts/abierto.md: frontmatter: sin cierre (esperado: línea --- que cierre el bloque)"]


def test_invalid_schema_json_raises_with_path(tmp_path):
    (tmp_path / "_schema.json").write_text("{no es json", encoding="utf-8")
    with pytest.raises(ValueError, match="_schema.json: JSON inválido"):
        schema.load_schema(tmp_path)


def test_core_page_dirs_follows_schema(wiki):
    dirs = dict(core.page_dirs(wiki))
    assert dirs["pregunta"] == "preguntas"
    assert len(dirs) == 9


def test_core_page_dirs_falls_back_without_schema(tmp_path):
    assert core.page_dirs(tmp_path) == core.PAGE_DIRS


def test_core_page_path_finds_pages_in_schema_dirs(wiki, monkeypatch):
    monkeypatch.setenv("MEMORY_BOOST_WIKI", str(wiki))
    write(wiki, "preguntas/precio.md", "---\n" + VALID["preguntas/precio.md"] + "---\n")
    kind, path = core.page_path("precio")
    assert kind == "pregunta" and path == wiki / "preguntas" / "precio.md"


# Generic schema features beyond the shared ontology: optional enums, numbers, `require` rules.
def results_wiki(wiki):
    s = copy.deepcopy(ONTOLOGY)
    results = ["acertada", "erronea", "sin_verificar", "pendiente"]
    s["types"]["decision"]["optional_enums"] = {"resultado": results}
    s["types"]["oferta"]["optional_enums"] = {"resultado": results, "moneda": ["EUR", "USD"]}
    s["types"]["oferta"]["numbers"] = ["importe"]
    s["rules"].append({"if": {"resultado": ["acertada", "erronea"]}, "require": ["evidencia"],
                       "msg": "resultado sin evidencia: cita qué lo demuestra"})
    (wiki / "_schema.json").write_text(json.dumps(s), encoding="utf-8")
    return wiki


DECISION = ("title: Usar Postgres\ncreated: 2026-01-10\ntype: decision\nscope: transferible\n"
            "status: accepted\nreview_by: 2027-01-01\nproject: acme\n")
OFERTA = ("title: Oferta 1\ncreated: 2026-03-01\ntype: oferta\nscope: cliente:mrimmobiliaria\n"
          "cliente: mrimmobiliaria\nstatus: aceptada\n")


def test_require_rule_reports_missing_field(wiki):
    results_wiki(wiki)
    errs = errors_of(wiki, "decisions/x.md", "---\n" + DECISION + "resultado: erronea\n---\n# x\n")
    assert errs == ["decisions/x.md: evidencia: resultado sin evidencia: cita qué lo demuestra "
                    "(esperado: campo presente y no vacío)"]
    text = "---\n" + DECISION + "resultado: acertada\nevidencia: 3 meses sin incidencias\n---\n# x\n"
    assert errors_of(wiki, "decisions/x.md", text) == []
    assert errors_of(wiki, "decisions/x.md", "---\n" + DECISION + "resultado: pendiente\n---\n# x\n") == []


def test_optional_enum_and_number(wiki):
    results_wiki(wiki)
    assert errors_of(wiki, "ofertas/o.md", "---\n" + OFERTA + "---\n# x\n") == []
    assert errors_of(wiki, "ofertas/o.md", "---\n" + OFERTA + "importe: 1250.50\nmoneda: EUR\n---\n# x\n") == []
    errs = errors_of(wiki, "ofertas/o.md", "---\n" + OFERTA + "importe: mil\nmoneda: GBP\n---\n# x\n")
    assert errs == [
        "ofertas/o.md: moneda: 'GBP' no es válido (esperado: EUR, USD)",
        "ofertas/o.md: importe: 'mil' no es un número (esperado: número, p. ej. 1250.50)",
    ]


def test_schema_file_adds_result_fields_and_evidence_rule(wiki):
    errs = errors_of(wiki, "decisions/x.md", "---\n" + DECISION + "resultado: erronea\n---\n# x\n")
    assert errs == ["decisions/x.md: evidencia: resultado sin evidencia: cita qué lo demuestra "
                    "(esperado: campo presente y no vacío)"]
    ok = "---\n" + DECISION + "resultado: erronea\naprendizaje: medir antes\nevidencia: incidente 12\n---\n# x\n"
    assert errors_of(wiki, "decisions/x.md", ok) == []
    errs = errors_of(wiki, "ofertas/o.md", "---\n" + OFERTA + "resultado: quizá\nimporte: mil\n---\n# x\n")
    assert errs == ["ofertas/o.md: resultado: 'quizá' no es válido "
                    "(esperado: acertada, erronea, sin_verificar, pendiente)",
                    "ofertas/o.md: importe: 'mil' no es un número (esperado: número, p. ej. 1250.50)"]


def test_default_schema_has_no_result_rule(tmp_path):
    s = schema.load_schema(tmp_path)
    assert s["rules"] == [] and "optional_enums" not in s["types"]["decision"]


def test_result_rule_is_not_duplicated(wiki):
    results_wiki(wiki)
    rules = schema.load_schema(wiki)["rules"]
    assert sum(1 for r in rules if r.get("require") == ["evidencia"]) == 1


def test_unquoted_colon_value_breaks_yaml(tmp_path):
    wiki = tmp_path / "wiki"
    (wiki / "decisions").mkdir(parents=True)
    page = wiki / "decisions" / "x.md"
    page.write_text("---\ntitle: Precio: 990 €\ncreated: 2026-12-05\n---\n# x\n", encoding="utf-8")
    errors = schema.check_page(page, schema.load_schema(wiki), wiki)
    assert any("rompe a los lectores YAML" in e and "title" in e for e in errors)
    page.write_text('---\ntitle: "Precio: 990 €"\ncreated: 2026-12-05\ntags: [a, b]\n---\n# x\n', encoding="utf-8")
    assert not any("YAML" in e for e in schema.check_page(page, schema.load_schema(wiki), wiki))
