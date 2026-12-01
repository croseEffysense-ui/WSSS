"""Colonnes « Taille (une par ligne) » et « Couleur » d'un modèle par en-têtes : lecture, titre, variantes, CSV,
contrôles, assistant et aller-retour Google Sheet. Factures synthétiques (mots positionnés), sans vrai PDF."""
from converter.formats import table_from_text, table_to_text, validate_table
from converter.models import LineItem, df_to_items, items_to_df
from converter.normalizer import column_color, normalize_item, unknown_colors
from converter.shopify_builder import build_dataframe
from converter.sizes import charts_from_doc
from converter.table_parser import parse_pages
from stockage.config import template_columns

from aides import L

# règles minimales et figées (indépendantes de config/, que l'utilisateur modifie)
RULES = {
    "brands": ["Obey"],
    "colors": ["Black", "Navy", "White", "Black Dirty Wash"],
    "product_types": [
        {"keywords": ["hoodie"], "type_key": "hoodie", "kind": "other", "label": "Hoodie"},
        {"keywords": ["sneaker"], "type_key": "shoes", "kind": "other", "label": "Sneaker", "size_chart": "Chaussures"},
    ],
    "title_ignore": [],
}
MAPPING = {"hoodie": "Sweats", "shoes": "Chaussures"}
COLL = {"allowed": [], "by_type_key": {}, "by_brand": {}}
CHARTS = charts_from_doc({"charts": [{"chart": "Chaussures", "system": "US", "from": "9", "to": "42"},
                                     {"chart": "Chaussures", "system": "US", "from": "9,5", "to": "42,5"}]})
HEADER = (("Ref", 20), ("Designation", 100), ("Couleur", 250), ("Taille", 330), ("Qte", 400), ("Prix", 450), ("Montant", 520))
TABLE = {"sku": "Ref", "description": "Designation", "color": "Couleur", "size": "Taille", "qty": "Qte",
         "unit_price_net": "Prix", "total": "Montant"}


def _page(rows, header=HEADER):
    """En-tête + une ligne par article (mêmes positions que l'en-tête, décalées pour les nombres)."""
    lines = [L(1, 10, ("FACTURE Obey Clothing FR58085480069", 300)), L(1, 40, *header)]
    xs = [x + (5 if i >= 3 else 0) for i, (_, x) in enumerate(header)]
    for k, row in enumerate(rows):
        lines.append(L(1, 60 + 12 * k, *[(v, x) for v, x in zip(row, xs) if v]))
    lines.append(L(1, 60 + 12 * len(rows) + 20, ("Total HT", 400), ("999,00", 520)))
    return lines


def _products(items, system="", chart=""):
    return [normalize_item(i, RULES, MAPPING, COLL, 2.4, 20, system, chart, CHARTS) for i in items]


def test_color_column_ends_title_without_duplicate():
    items, _ = parse_pages([_page([("OB-100", "Obey Hoodie Bold Navy", "NAVY", "M", "2", "30,00", "60,00")])], TABLE)
    assert (items[0].color, items[0].size, items[0].qty, items[0].description) == ("NAVY", "M", 2, "Obey Hoodie Bold Navy")
    p = _products(items)[0]
    # écrite comme dans la liste (« NAVY » -> « Navy »), en fin de titre, une seule fois
    assert p.title == "Obey - Hoodie - Bold - Navy" and p.title.count("Navy") == 1
    assert (p.option1_name, p.option1_value) == ("Taille", "M") and not any("Couleur" in w for w in p.warnings)


def test_column_color_wins_over_description_and_multiword():
    # la colonne prime : « Black » de la désignation reste dans le nom, la couleur du titre est celle de la colonne
    p = _products([LineItem(sku="A", description="Obey Hoodie Black Logo", qty=1, unit_price_net=10, color="Navy")])[0]
    assert p.title == "Obey - Hoodie - Black Logo - Navy"
    # couleur de plusieurs mots, retirée de la désignation en entier
    p = _products([LineItem(sku="A", description="Obey Hoodie Bold Black Dirty Wash", qty=1, unit_price_net=10,
                            color="black dirty wash")])[0]
    assert p.title == "Obey - Hoodie - Bold - Black Dirty Wash"


def test_unknown_color_is_kept_with_light_warning():
    color, rest, problem = column_color("BLEU PÉTROLE", "Obey Hoodie Bold Bleu Pétrole", RULES["colors"])
    assert (color, rest) == ("Bleu Pétrole", "Obey Hoodie Bold") and "absente de la liste des couleurs" in problem
    p = _products([LineItem(sku="A", description="Obey Hoodie Bold", qty=1, unit_price_net=10, color="Bleu Pétrole")])[0]
    assert p.title.endswith("- Bold - Bleu Pétrole") and sum("absente de la liste des couleurs" in w for w in p.warnings) == 1
    assert unknown_colors(["navy", "Bleu Pétrole", "Bleu Pétrole", " "], RULES["colors"]) == ["Bleu Pétrole"]


def test_two_colors_give_two_products_and_sizes_are_variants():
    rows = [("OB-100", "Obey Hoodie Bold", "Navy", "M", "2", "30,00", "60,00"),
            ("OB-100", "Obey Hoodie Bold", "Navy", "L", "1", "30,00", "30,00"),
            ("OB-100", "Obey Hoodie Bold", "Black", "M", "1", "30,00", "30,00")]
    items, _ = parse_pages([_page(rows)], TABLE)
    df = build_dataframe(_products(items), template_columns())
    handles = list(dict.fromkeys(df["URL handle"]))
    assert handles == ["obey-hoodie-bold-navy", "obey-hoodie-bold-black"]  # une autre couleur = un autre produit
    navy = df[df["URL handle"] == handles[0]]
    assert list(navy["Option1 value"]) == ["M", "L"] and navy["Title"].iloc[0] == "Obey - Hoodie - Bold - Navy"
    assert df[df["URL handle"] == handles[1]]["Title"].iloc[0] == "Obey - Hoodie - Bold - Black"


def test_us_size_column_is_converted_to_fr():
    header = (("Ref", 20), ("Designation", 100), ("Size", 330), ("Qte", 400), ("Prix", 450), ("Montant", 520))
    table = {"sku": "Ref", "description": "Designation", "size": "Size", "qty": "Qte", "unit_price_net": "Prix", "total": "Montant"}
    items, _ = parse_pages([_page([("SN-1", "Obey Sneaker Low", "9.5", "2", "40,00", "80,00")], header)], table)
    # la pointure n'est ni une quantité, ni un prix, ni dans la désignation
    assert (items[0].size, items[0].qty, items[0].unit_price_net, items[0].description) == ("9.5", 2, 40.0, "Obey Sneaker Low")
    p = _products(items, system="US")[0]
    assert (p.option1_name, p.option1_value) == ("Taille", "42,5") and not any("Taille" in w for w in p.warnings)


def test_single_size_column_never_reads_size_quantity_pairs():
    header = (("Ref", 20), ("Designation", 100), ("Taille", 330), ("Qte", 400), ("Prix", 450), ("Montant", 520))
    row = ("KD-1", "Obey Tee Kids", "10/12", "3", "10,00", "30,00")
    single, _ = parse_pages([_page([row], header)], {"sku": "Ref", "description": "Designation", "size": "Taille",
                                                       "qty": "Qte", "unit_price_net": "Prix", "total": "Montant"})
    assert [(i.size, i.qty) for i in single] == [("10/12", 3)]  # taille enfant, pas « taille 10, quantité 12 »


def test_empty_size_and_color_columns_keep_current_behaviour():
    row = ("OB-1", "Obey Hoodie Bold Black 2M", "", "", "2", "30,00", "60,00")
    with_cols, _ = parse_pages([_page([row])], TABLE)
    without = {k: v for k, v in TABLE.items() if k not in ("size", "color")}
    old, _ = parse_pages([_page([row])], without)
    assert (with_cols[0].size, with_cols[0].color) == ("", "")
    assert _products(with_cols) == _products(old)  # même titre, même taille devinée (2M -> M), mêmes alertes
    p = _products(with_cols)[0]
    assert p.title == "Obey - Hoodie - Bold - Black" and p.option1_value == "M"


def test_product_plus_colour_description_unchanged():
    table = {"sku": "Ref", "description": "Designation + Couleur", "qty": "Qte", "unit_price_net": "Prix", "total": "Montant"}
    header = (("Ref", 20), ("Designation", 100), ("Couleur", 250), ("Qte", 400), ("Prix", 450), ("Montant", 520))
    items, _ = parse_pages([_page([("OB-1", "Obey Hoodie Bold", "Black", "2", "30,00", "60,00")], header)], table)
    assert (items[0].description, items[0].color) == ("Obey Hoodie Bold Black", "")
    assert _products(items)[0].title == "Obey - Hoodie - Bold - Black"


def test_validation_aliases_and_text_roundtrip():
    assert validate_table("X", TABLE) == []
    errors = validate_table("X", {**TABLE, "sizes": "Taille / Qte"})
    assert any("ne vont pas ensemble" in e for e in errors)
    # forme texte du Sheet : « Taille (une par ligne) » et « Couleur » relus tels quels ; « Taille » seul reste l'ancien champ
    assert table_from_text(table_to_text(TABLE)) == TABLE
    assert table_from_text("Taille = T ; Coloris = C") == {"sizes": "T", "color": "C"}


def test_sheet_roundtrip_with_new_fields_and_old_data():
    from stockage.sources import SheetsStore
    from aides import FakeGateway, _local
    store = SheetsStore(FakeGateway(), seed=_local())
    doc = store.load("supplier_formats.json")
    doc["formats"].append({"name": "Obey test", "match": "FR58085480069", "table": dict(TABLE), "notes": ""})
    store.save("supplier_formats.json", doc)
    store.refresh()
    saved = next(f for f in store.load("supplier_formats.json")["formats"] if f["name"] == "Obey test")
    assert saved["table"] == TABLE


def test_model_editor_columns_old_rows_load_without_migration():
    import pandas as pd
    from converter.formats import TABLE_FIELDS
    from stockage.tables_config import validate_templates
    base = {"name": "Obey", "match": "FR58085480069", "SKU / Référence": "Ref", "Description": "Designation", "Qté": "Qte"}
    new, errs = validate_templates(pd.DataFrame([{**base, TABLE_FIELDS["size"]: "Taille", TABLE_FIELDS["color"]: "Couleur"}]))
    assert not errs and new[0]["table"]["size"] == "Taille" and new[0]["table"]["color"] == "Couleur"
    old, errs = validate_templates(pd.DataFrame([base]))  # tableau sans les nouvelles colonnes
    assert not errs and "size" not in old[0]["table"] and "color" not in old[0]["table"]


def test_step2_editor_keeps_color():
    items = [LineItem(sku="A", description="Hoodie", qty=1, size="M", color="Navy")]
    df = items_to_df(items)
    assert "Couleur" in df.columns and df_to_items(df)[0].color == "Navy"
    df.loc[0, "Couleur"] = "Black"  # corrigée à la main à l'étape 2
    assert df_to_items(df)[0].color == "Black"


def test_quality_checks_for_new_columns():
    from converter.quality import quality_report
    from aides import _analysis
    a = _analysis([LineItem(sku="A", description="Hoodie", qty=1, unit_price_net=1.0, total=1.0, size="M", color="Navy"),
                     LineItem(sku="B", description="Hoodie", qty=1, unit_price_net=1.0, total=1.0, size="", color="Bleu Pétrole")])
    plain = quality_report(a, name="N")
    assert not any(c.key.endswith("_column") or c.key == "color_unknown" for c in plain.checks)  # rapports existants inchangés
    r = quality_report(a, name="N", mapping=TABLE, colors=RULES["colors"])
    assert r.get("color_column").status == "ok" and r.get("size_column").status == "warning"
    assert "Bleu Pétrole" in r.get("color_unknown").detail and r.get("color_unknown").status == "warning"


def test_wizard_proposes_single_size_column():
    from converter.template_builder import propose_template
    rows = [("OB-100", "Obey Hoodie Bold", "Navy", "M", "2", "30,00", "60,00"),
            ("OB-100", "Obey Hoodie Bold", "Navy", "L", "1", "30,00", "30,00"),
            ("OB-200", "Obey Tee Icon", "White", "XL", "3", "10,00", "30,00")]
    page = _page(rows)
    p = propose_template([page], "\n".join(ln.text for ln in page))
    assert p.mapping.get("size") == "Taille" and "sizes" not in p.mapping
    assert [i.size for i in p.items] == ["M", "L", "XL"]
    assert next(c for c in p.columns if c.label == "Taille").field == "size"
