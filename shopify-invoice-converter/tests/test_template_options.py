"""Options facultatives d'un modèle fournisseur (lot 2) : un test par option sur des pages synthétiques, plus le schéma
(validation, conservation à l'enregistrement, aller-retour Google Sheet). Sans option, la lecture est inchangée."""
from converter.formats import (
    formats_from_doc, keep_hidden_fields, reference_from_text, reference_to_text, template_options, upsert_template,
    validate_options,
)
from converter.quality import PrintedTotal, quality_report, total_for_label, units_for_label
from converter.table_parser import ParseOptions, parse_amount, parse_pages
from test_table_parser import L


def _read(pages, mapping, **options):
    return parse_pages(pages, mapping, ParseOptions(**options))


# ----------------------------- Tailles -----------------------------
PAIRS_MAP = {"sku": "Ref", "description": "Designation", "qty": "Qty", "sizes": "Sizes", "unit_price_net": "Price", "total": "Total"}
PAIRS_PAGE = [
    L(1, 10, ("Ref", 20), ("Designation", 80), ("Qty", 250), ("Sizes", 300), ("Price", 400), ("Total", 460)),
    L(1, 30, ("AB-100", 20), ("Tee", 80), ("3", 252), ("M / 1 L / 2", 300), ("10,00", 400), ("30,00", 460)),
]


def test_size_layout_pairs_column_and_none():
    auto, _ = parse_pages([PAIRS_PAGE], PAIRS_MAP)
    assert [(i.size, i.qty) for i in auto] == [("M", 1), ("L", 2)]
    assert [(i.size, i.qty) for i in _read([PAIRS_PAGE], PAIRS_MAP, size_layout="pairs")[0]] == [("M", 1), ("L", 2)]
    none, _ = _read([PAIRS_PAGE], PAIRS_MAP, size_layout="none")
    assert [(i.size, i.qty) for i in none] == [("", 3)]
    column, _ = _read([PAIRS_PAGE], PAIRS_MAP, size_layout="column")
    assert len(column) == 1 and column[0].size.startswith("M") and column[0].qty == 3


GRID_MAP = {"sku": "Style-Code", "description": "Produit", "unit_price_gross": "Prix HA ht"}
GRID_PAGE = [
    L(1, 10, ("Style-Code", 20), ("Produit", 120), ("Prix HA ht", 300)),
    L(1, 30, ("DVF-100", 20), ("Comanche", 120), ("45,00", 305)),
    L(1, 40, ("Taille:", 120), ("5", 160), ("6", 180)),
    L(1, 50, ("Quantité:", 120), ("2", 160), ("1", 180)),
]


def test_size_layout_grid_is_used_only_when_allowed():
    auto, _ = parse_pages([GRID_PAGE], GRID_MAP)
    assert [(i.size, i.qty) for i in auto] == [("5", 2), ("6", 1)]
    assert [(i.size, i.qty) for i in _read([GRID_PAGE], GRID_MAP, size_layout="grid")[0]] == [("5", 2), ("6", 1)]
    pairs_only, _ = _read([GRID_PAGE], GRID_MAP, size_layout="pairs")
    assert len(pairs_only) == 1 and pairs_only[0].qty == 0 and "Quantité absente ou nulle" in pairs_only[0].warnings


# ----------------------------- Lignes ignorées et report de page -----------------------------
SIMPLE_MAP = {"sku": "Ref", "description": "Designation", "qty": "Qty", "total": "Total"}
HEADER = L(1, 10, ("Ref", 20), ("Designation", 80), ("Qty", 250), ("Total", 320))


def test_ignore_lines_removes_a_line_that_looks_like_an_article():
    page = [HEADER, L(1, 30, ("AB-100", 20), ("Tee", 80), ("2", 252), ("20,00", 320)),
            L(1, 40, ("PAL-99", 20), ("Palette Europe", 80), ("1", 252), ("5,00", 320))]
    assert [i.sku for i in parse_pages([page], SIMPLE_MAP)[0]] == ["AB-100", "PAL-99"]
    items, trace = _read([page], SIMPLE_MAP, ignore_lines=("palette",))
    assert [i.sku for i in items] == ["AB-100"]
    assert any(lt.detail == "ignorée par le modèle (« palette »)" for lt in trace.lines)


def test_ignore_lines_matches_whole_words_only():
    page = [HEADER, L(1, 30, ("AB-100", 20), ("Portefeuille", 80), ("2", 252), ("20,00", 320))]
    assert len(_read([page], SIMPLE_MAP, ignore_lines=("port",))[0]) == 1  # « port » n'est pas « Portefeuille »


def test_page_break_label_keeps_the_table_open_on_next_page():
    p1 = [HEADER, L(1, 30, ("AB-100", 20), ("Tee", 80), ("2", 252), ("20,00", 320)), L(1, 60, ("A reporter", 20), ("20,00", 320))]
    p2 = [L(2, 30, ("AB-200", 20), ("Hoodie", 80), ("1", 252), ("50,00", 320))]
    assert [i.sku for i in parse_pages([p1, p2], SIMPLE_MAP)[0]] == ["AB-100"]  # sans option : la page 2 est perdue
    items, trace = _read([p1, p2], SIMPLE_MAP, page_break_labels=("A reporter",))
    assert [i.sku for i in items] == ["AB-100", "AB-200"]
    assert any(lt.detail.startswith("report de page") for lt in trace.lines)


# ----------------------------- Référence -----------------------------
def test_sku_prefix_single_and_multi_word():
    mapping = {"description": "Bezeichnung", "qty": "Menge", "total": "Betrag"}
    header = L(1, 10, ("Bezeichnung", 20), ("Menge", 250), ("Betrag", 320))
    page = [header, L(1, 30, ("Art.-Nr. 12345 Hoodie", 20), ("1", 252), ("50,00", 320))]
    assert parse_pages([page], mapping)[0] == []  # libellé inconnu : pas de référence, pas d'article inventé
    items, _ = _read([page], mapping, sku_prefix="Art.-Nr.")
    assert [(i.sku, i.description) for i in items] == [("12345", "Hoodie")]
    page = [header, L(1, 30, ("Code article AB123 Tee", 20), ("1", 252), ("50,00", 320))]
    assert parse_pages([page], mapping)[0][0].description == "Code Tee"  # automatique : « Code » reste dans la désignation
    assert _read([page], mapping, sku_prefix="Code article")[0][0].description == "Tee"


def test_sku_from_two_columns_is_joined_with_a_dash():
    mapping = {"sku": "No. Article + Couleur", "description": "Désignation", "qty": "Quantité", "total": "Total"}
    header = L(1, 10, ("No. Article", 20), ("Couleur", 90), ("Désignation", 160), ("Quantité", 300), ("Total", 360))
    page = [header, L(1, 30, ("I0283", 20), ("BLK", 90), ("Tee", 160), ("2", 305), ("40,00", 360)),
            L(1, 40, ("I0284", 20), ("Hoodie", 160), ("1", 305), ("80,00", 360))]
    items, _ = parse_pages([page], mapping)
    assert [(i.sku, i.description) for i in items] == [("I0283-BLK", "Tee"), ("I0284", "Hoodie")]
    assert items[0].warnings == [] and items[1].warnings == ["Référence incomplète : 1 morceau(x) sur 2 colonnes"]


def test_barcode_column():
    mapping = {"sku": "Ref", "description": "Designation", "barcode": "EAN", "qty": "Qty", "total": "Total"}
    header = L(1, 10, ("Ref", 20), ("Designation", 80), ("EAN", 180), ("Qty", 270), ("Total", 320))
    page = [header, L(1, 30, ("AB-100", 20), ("Tee", 80), ("3760123456789", 180), ("2", 272), ("20,00", 320))]
    item = parse_pages([page], mapping)[0][0]
    assert (item.barcode, item.description, item.qty, item.total) == ("3760123456789", "Tee", 2, 20.0)


# ----------------------------- Nombres et en-tête -----------------------------
def test_decimal_separator_option():
    assert parse_amount("1,234") == 1.234 and parse_amount("1,234", ".") == 1234.0
    assert parse_amount("1.234") == 1.234 and parse_amount("1.234", ",") == 1234.0
    assert parse_amount("1.050,30", ",") == 1050.3 and parse_amount("2,838.00", ".") == 2838.0
    page = [HEADER, L(1, 30, ("AB-100", 20), ("Board", 80), ("2", 252), ("1,234", 320))]
    assert parse_pages([page], SIMPLE_MAP)[0][0].total == 1.234
    assert _read([page], SIMPLE_MAP, decimal=".")[0][0].total == 1234.0


def test_header_with_digits_only_when_the_model_names_it():
    page = [L(1, 10, ("Ref", 20), ("Qté", 200), ("PU 2025", 260), ("Total", 330)),
            L(1, 30, ("AB-100", 20), ("2", 202), ("10,00", 262), ("20,00", 330))]
    mapping = {"sku": "Ref", "qty": "Qté", "unit_price_net": "PU 2025", "total": "Total"}
    items, trace = parse_pages([page], mapping)
    assert [(i.sku, i.qty, i.unit_price_net) for i in items] == [("AB-100", 2, 10.0)]
    assert parse_pages([page])[0] == []  # automatique : une ligne avec des chiffres n'est jamais un en-tête


# ----------------------------- Schéma du modèle -----------------------------
FULL = {
    "name": "Test", "table": {"sku": "Ref", "qty": "Qty"}, "match": "FR1",
    "size_layout": "Grid", "sku_prefix": "Art.-Nr.", "decimal": ",", "total_label": "Montant total HT",
    "units_label": "Nombre de paires", "ignore_lines": ["Palette", " "], "page_break_labels": "A reporter ; Report",
    "reference": {"lines": 6, "units": 7, "total": 322.34}, "notes": "",
}


def test_template_options_are_cleaned_and_only_present_when_set():
    opts = template_options(FULL)
    assert opts == {"size_layout": "grid", "sku_prefix": "Art.-Nr.", "decimal": ",", "total_label": "Montant total HT",
                    "units_label": "Nombre de paires", "ignore_lines": ["Palette"], "page_break_labels": ["A reporter", "Report"],
                    "reference": {"lines": 6, "units": 7, "total": 322.34}}
    assert template_options({"name": "X", "table": {}}) == {}
    _, templates, problems = formats_from_doc({"formats": [FULL]})
    assert not problems and templates["Test"]["ignore_lines"] == ["Palette"]
    assert ParseOptions.from_template(templates["Test"]) == ParseOptions("grid", "Art.-Nr.", ",", ("Palette",), ("A reporter", "Report"))


def test_validate_options():
    assert validate_options(FULL) == []
    assert "disposition des tailles" in validate_options({**FULL, "size_layout": "zigzag"})[0]
    assert "séparateur décimal" in validate_options({**FULL, "decimal": ";"})[0]
    assert "Tailles / Quantités" in validate_options({**FULL, "size_layout": "pairs"})[0]
    _, templates, problems = formats_from_doc({"formats": [{**FULL, "decimal": ";"}]})
    assert templates == {} and "séparateur décimal" in problems[0]


def test_reference_text_roundtrip():
    text = reference_to_text({"lines": 6, "units": 7, "total": 322.34})
    assert text == "lignes = 6 ; unités = 7 ; total = 322.34"
    assert reference_from_text(text) == {"lines": 6, "units": 7, "total": 322.34}
    assert reference_from_text("Lignes=6 ; total = 1,5 ; unités = ?") == {"lines": 6, "total": 1.5}


def test_hidden_fields_survive_settings_editors_but_upsert_replaces_options():
    old = [FULL]
    rebuilt = [{"name": "test", "table": {"sku": "Ref", "qty": "Qty"}, "match": "FR1", "notes": "x"}]  # éditeur de Paramètres
    kept = keep_hidden_fields(old, rebuilt)[0]
    assert kept["ignore_lines"] == ["Palette", " "] and kept["reference"]["lines"] == 6 and kept["notes"] == "x"
    new = upsert_template({"formats": [{**FULL, "logo": "test.png"}]}, "Test", {"sku": "Ref", "qty": "Qty"}, "FR1",
                          options={"size_layout": "none"})
    entry = new["formats"][0]
    assert entry["size_layout"] == "none" and entry["logo"] == "test.png" and "ignore_lines" not in entry


def test_sheets_roundtrip_with_all_options():
    from converter.storage import doc_to_sheets, sheets_to_doc
    entry = {**FULL, "size_layout": "grid", "ignore_lines": ["Palette", "Port"], "page_break_labels": ["A reporter"],
             "table": {"sku": "Article + Couleur", "qty": "Qty", "barcode": "EAN"}}
    doc = {"formats": [entry, {"name": "Fin", "columns": ["qty"], "notes": ""}]}
    back = sheets_to_doc("supplier_formats.json", doc_to_sheets("supplier_formats.json", doc))
    assert back == doc
    sheet = doc_to_sheets("supplier_formats.json", doc)["supplier_formats"]
    header = sheet[0]
    assert sheet[1][header.index("ignore_lines")] == "Palette ; Port"
    assert sheet[1][header.index("reference")] == "lignes = 6 ; unités = 7 ; total = 322.34"


# ----------------------------- Libellés du total et des unités -----------------------------
def test_total_and_units_by_label():
    totals = [PrintedTotal("Sous-total après remise", 322.34, "HT", ""), PrintedTotal("Montant total HT", 322.34, "HT", "")]
    assert total_for_label(totals, "montant total ht").label == "Montant total HT"
    assert total_for_label(totals, "Sous-total").label == "Sous-total après remise"
    assert total_for_label(totals, "Inconnu") is None and total_for_label(totals, "") is None
    text = "Nombre de paires : 12\nTotal units: 50"
    assert units_for_label(text, "Nombre de paires") == 12 and units_for_label(text, "Paires livrées") is None


def test_quality_uses_units_label():
    from test_quality import _analysis, _item

    a = _analysis([_item("AB-1", 2, 10.0)], text="FR58085480069\nNombre de paires : 2\nTotal units: 9")
    assert quality_report(a, name="N").get("units").status == "blocking"  # libellé courant : 9 annoncées
    assert quality_report(a, name="N", units_label="Nombre de paires").get("units").status == "ok"
