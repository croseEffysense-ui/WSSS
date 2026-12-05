"""Versions d'un modèle de facture : un fournisseur qui change la présentation de ses factures garde l'ancienne version
(pour ses anciennes factures) à côté de la nouvelle. Une ligne par version dans supplier_formats, même nom."""
from converter.analysis import METHOD_AUTO_TABLE, METHOD_TEMPLATE, Analysis, Candidate, best_candidate, best_version
from converter.formats import (
    archive_version, current_version, entry_version, formats_from_doc, is_archived, keep_hidden_fields, next_version,
    supplier_versions, upsert_template, version_caption, version_key,
)
from converter.logos import model_cards
from converter.model_check import LEVEL_SUCCESS, LEVEL_WARNING, check_model
from converter.models import LineItem
from converter.quality import quality_report

V1 = {"name": "Carhartt WIP", "table": {"sku": "No. Article", "qty": "Quantité"}, "match": "DE160705175", "logo": "carhartt-wip.webp",
      "notes": "ancienne présentation"}
V2 = {"name": "Carhartt WIP", "version": 2, "version_label": "factures depuis mars 2026", "created": "2026-03-02",
      "table": {"sku": "Article", "qty": "Qté"}, "match": "DE160705175", "size_layout": "grid", "notes": "nouvelle"}
OTHER = {"name": "Adidas", "table": {"sku": "Article", "qty": "Quantité"}, "match": "FR58085480069"}


def test_entry_version_and_archived():
    assert [entry_version({"version": v}) for v in (None, "", 1, "2", "v3", " V4 ", 5.0, "deux", 0, "-1", True)] == \
           [1, 1, 1, 2, 3, 4, 5, 0, 0, 0, 0]
    assert is_archived({"archived": True}) and is_archived({"archived": "Oui"}) and is_archived({"archived": "x"})
    assert not is_archived({}) and not is_archived({"archived": ""}) and not is_archived({"archived": "non"})


def test_versions_are_loaded_current_first_with_keys():
    profiles, templates, problems = formats_from_doc({"formats": [V1, OTHER, V2]})
    assert not problems and not profiles
    # version actuelle = nom seul, anciennes = « Nom · vN » ; versions d'un fournisseur regroupées, actuelle d'abord
    assert list(templates) == ["Carhartt WIP", version_key("Carhartt WIP", 1), "Adidas"]
    assert templates["Carhartt WIP"]["table"] == V2["table"] and templates["Carhartt WIP"]["version"] == 2
    assert templates["Carhartt WIP · v1"]["table"] == V1["table"] and templates["Carhartt WIP · v1"]["supplier"] == "Carhartt WIP"
    assert templates["Carhartt WIP"]["version_label"] == "factures depuis mars 2026" and "version_label" not in templates["Carhartt WIP · v1"]
    assert supplier_versions(templates) == {"Carhartt WIP": ["Carhartt WIP", "Carhartt WIP · v1"], "Adidas": ["Adidas"]}
    assert version_caption(templates["Carhartt WIP"], current=True) == "v2 — factures depuis mars 2026 · créée le 2026-03-02 (actuelle)"
    assert version_caption(templates["Carhartt WIP · v1"]) == "v1"


def test_archived_version_is_hidden_and_previous_becomes_current():
    _, templates, problems = formats_from_doc({"formats": [V1, {**V2, "archived": "oui"}]})
    assert not problems and list(templates) == ["Carhartt WIP"] and templates["Carhartt WIP"]["version"] == 1
    _, templates, _ = formats_from_doc({"formats": [{**V1, "archived": True}, {**V2, "archived": True}]})
    assert templates == {}  # tout archivé : plus de carte, rien de supprimé


def test_duplicate_or_unreadable_versions_are_reported():
    _, templates, problems = formats_from_doc({"formats": [V1, V2, {**V2, "table": {"sku": "X", "qty": "Y"}}]})
    assert len(problems) == 1 and "version 2 en double" in problems[0] and templates["Carhartt WIP"]["table"] == V2["table"]
    _, _, problems = formats_from_doc({"formats": [V1, {**V1}]})
    assert len(problems) == 1 and "nom en double" in problems[0]
    _, templates, problems = formats_from_doc({"formats": [V1, {**V2, "version": "deux"}]})
    assert len(problems) == 1 and "illisible" in problems[0] and list(templates) == ["Carhartt WIP"]


def test_existing_single_version_models_are_unchanged():
    _, before, _ = formats_from_doc({"formats": [V1, OTHER]})
    assert set(before) == {"Carhartt WIP", "Adidas"} and before["Adidas"]["version"] == 1


def test_new_version_is_added_and_older_ones_untouched():
    doc = {"formats": [V1, OTHER]}
    assert current_version(doc, "carhartt wip") == 1 and next_version(doc, "Carhartt WIP") == 2
    new = upsert_template(doc, "Carhartt WIP", {"sku": "Article"}, "DE160705175", version=2, version_label="2026", created="2026-11-30")
    assert new["formats"][0] == V1 and new["formats"][1] == OTHER  # rien d'autre ne bouge
    added = new["formats"][2]
    assert added["version"] == 2 and added["version_label"] == "2026" and added["created"] == "2026-11-30"
    assert added["logo"] == "carhartt-wip.webp"  # logo commun au fournisseur
    # sans n° : la version actuelle est remplacée, à sa place, avec son libellé et sa date
    fixed = upsert_template(new, "Carhartt WIP", {"sku": "Article", "qty": "Q"}, "DE160705175")
    assert len(fixed["formats"]) == 3 and fixed["formats"][0] == V1
    assert fixed["formats"][2]["table"]["qty"] == "Q" and fixed["formats"][2]["version_label"] == "2026"
    # nouveau fournisseur : version 1, sans champ « version »
    created = upsert_template(doc, "Obey", {"sku": "STYLE"}, "NL850812203B01", created="2026-11-30")
    assert "version" not in created["formats"][-1] and created["formats"][-1]["created"] == "2026-11-30"


def test_archive_counts_for_next_number_and_is_never_a_deletion():
    doc = archive_version({"formats": [V1, V2]}, "carhartt wip", 2)
    assert len(doc["formats"]) == 2 and doc["formats"][1]["archived"] is True and "archived" not in doc["formats"][0]
    assert current_version(doc, "Carhartt WIP") == 1 and next_version(doc, "Carhartt WIP") == 3
    try:
        archive_version(doc, "Carhartt WIP", 7)
        raise AssertionError("version inexistante acceptée")
    except ValueError:
        pass


def test_hidden_fields_are_kept_per_version():
    """Paramètres reconstruit les lignes sans les options : chaque version retrouve les siennes, pas celles d'une autre."""
    edited = [{k: v for k, v in f.items() if k not in ("logo", "size_layout", "created")} for f in (V1, V2)]
    kept = keep_hidden_fields([V1, V2], edited)
    assert "size_layout" not in kept[0] and kept[1]["size_layout"] == "grid" and kept[1]["created"] == "2026-03-02"
    assert kept[0]["logo"] == kept[1]["logo"] == "carhartt-wip.webp"


def test_sheet_round_trip_with_versions():
    from stockage.sources import doc_to_sheets, sheets_to_doc
    doc = {"formats": [V1, {**V2, "archived": True}, OTHER]}
    sheet = doc_to_sheets("supplier_formats.json", doc)["Modèles de facture"]
    header = sheet[0]
    # les versions, puis les colonnes des modèles tableur (ajoutées en fin d'onglet)
    assert header[-9:] == ["Version", "Libellé de version", "Créée le", "Archivée", "Type de fichier", "Feuille",
                           "Ligne d'en-tête", "Séparateur CSV", "Colonnes du fichier"]
    row2 = dict(zip(header, sheet[2]))
    assert (row2["Version"], row2["Libellé de version"], row2["Créée le"], row2["Archivée"]) == ("2", "factures depuis mars 2026", "2026-03-02", "oui")
    assert dict(zip(header, sheet[1])).get("Version", "") == ""  # version 1 : cellule vide, comme les modèles existants
    back = sheets_to_doc("supplier_formats.json", doc_to_sheets("supplier_formats.json", doc))
    assert formats_from_doc(back)[1] == formats_from_doc(doc)[1]
    v2 = back["formats"][1]
    assert v2["version"] == 2 and v2["archived"] is True and v2["created"] == "2026-03-02"


def test_one_home_card_per_supplier():
    doc = {"formats": [V1, OTHER, V2]}
    profiles, templates, _ = formats_from_doc(doc)
    cards = model_cards(doc, profiles, templates)
    assert [(c.name, c.versions, c.logo) for c in cards] == [("Carhartt WIP", 2, "carhartt-wip.webp"), ("Adidas", 1, "")]


def _items(ok: int, warn: int = 0) -> list[LineItem]:
    return [LineItem(f"A{i}", qty=1) for i in range(ok)] + [LineItem(f"W{i}", qty=1, warnings=["?"]) for i in range(warn)]


def test_automatic_version_picks_best_reading_and_newest_on_tie():
    v2 = Candidate("Carhartt WIP", METHOD_TEMPLATE, _items(3, 5), supplier_match=True)
    v1 = Candidate("Carhartt WIP · v1", METHOD_TEMPLATE, _items(8), supplier_match=True)
    auto = Candidate("Lecture automatique", METHOD_AUTO_TABLE, _items(8))
    keys = ("Carhartt WIP", "Carhartt WIP · v1")
    assert best_version([v2, v1, auto], keys).name == "Carhartt WIP · v1"  # ancienne facture : ancienne version
    same = Candidate("Carhartt WIP", METHOD_TEMPLATE, _items(8), supplier_match=True)
    assert best_version([same, v1], keys).name == "Carhartt WIP"  # égalité : la version actuelle
    assert best_candidate([same, v1]).name == "Carhartt WIP"  # détection automatique : idem
    assert best_version([Candidate("Carhartt WIP", METHOD_TEMPLATE, [])], keys) is None


def test_forced_version_warns_when_another_version_reads_better():
    _, templates, _ = formats_from_doc({"formats": [V1, V2]})
    a = Analysis()
    a.candidates = [Candidate("Carhartt WIP", METHOD_TEMPLATE, _items(2, 4), supplier_match=True),
                    Candidate("Carhartt WIP · v1", METHOD_TEMPLATE, _items(6), supplier_match=True)]
    check = check_model("Carhartt WIP", templates, a)
    assert check.level == LEVEL_WARNING and check.suggestion == "Carhartt WIP · v1" and "v1" in check.message
    assert check_model("Carhartt WIP · v1", templates, a).level == LEVEL_SUCCESS  # la meilleure : rien à signaler


def test_new_version_does_not_clash_with_its_own_supplier():
    _, templates, _ = formats_from_doc({"formats": [V1, OTHER]})
    a = Analysis()
    a.text = "Carhartt WIP DE160705175"
    r = quality_report(a, match="DE160705175", name="Carhartt WIP", templates=templates, replacing=True)
    assert r.get("vat").status == "ok" and r.get("name").status == "ok"
    r = quality_report(a, match="DE160705175", name="Carhartt WIP", templates=templates)
    assert r.get("vat").status == "serious" and r.get("name").status == "serious"  # sans choix : jamais en silence
    assert not r.can_save  # nom d'un fournisseur existant sans nouvelle version / correction : prérequis manquant


def test_sheet_round_trip_with_tabular_model():
    # modèle CSV/XLSX : type, feuille, ligne d'en-tête, séparateur et signature reviennent à l'identique du Sheet
    from stockage.sources import doc_to_sheets, sheets_to_doc
    tab = {"name": "Carhartt WIP", "table": {"sku": "Code", "qty": "Qté livrée"}, "match": "", "source": "tableur",
           "sheet": "Feuil1", "header_row": "3", "csv_sep": ";", "headers": ["Code", "Qté livrée", "Remise"], "version": 3,
           "notes": ""}
    doc = {"formats": [V1, tab]}
    sheet = doc_to_sheets("supplier_formats.json", doc)["Modèles de facture"]
    assert dict(zip(sheet[0], sheet[1])).get("Type de fichier", "") == ""  # modèle PDF : colonnes vides
    assert dict(zip(sheet[0], sheet[2]))["Colonnes du fichier"] == "Code ; Qté livrée ; Remise"
    back = sheets_to_doc("supplier_formats.json", doc_to_sheets("supplier_formats.json", doc))
    assert formats_from_doc(back)[1] == formats_from_doc(doc)[1]
