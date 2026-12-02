"""Étape 2 : modifications de l'éditeur appliquées au tableau, alertes (extraction + normalisation) rattachées aux lignes."""
from converter.line_alerts import (
    ALERT_MARK, ALERTS, STATUS, alerts_changed, apply_editor_edits, editor_frame, group_alerts, line_alerts, with_alerts,
)
from converter.models import EXTRACTION_ALERTS, LineItem, df_to_items
from converter.normalizer import normalize_item
from converter.shopify_builder import build_dataframe

from stockage.config import load_json, template_columns

RULES = load_json("product_rules.json")
MAPPING = {**load_json("product_type_mapping.json"), "tee": "T-Shirt"}
COLL = {"allowed": ["Textile", "Skate"], "by_type_key": {}, "by_brand": {}}
NO_COST = "Coût absent"


def _items():
    return [
        LineItem(sku="DGK-TEE-0012", description="DGK STACKED TEE BLACK", size="M", qty=3, unit_price_net=10.0, public_price=29.9),
        LineItem(sku="DGK-TEE-0013", description="DGK STACKED TEE WHITE", size="L", qty=2, public_price=29.9,
                 warnings=["Quantité illisible"]),
    ]


def _alerts(df):
    """Même enchaînement que la page : lignes → produits → alertes par ligne (après build_dataframe)."""
    products = [normalize_item(i, RULES, MAPPING, COLL, 2.4, 20) for i in df_to_items(df)]
    build_dataframe(products, template_columns())
    return line_alerts(df, [p.warnings for p in products])


def test_editor_frame_numbers_lines_and_keeps_extraction_alerts():
    df = editor_frame(_items())
    assert list(df.index) == [1, 2]
    assert df.columns[0] == STATUS and list(df[STATUS]) == ["", ALERT_MARK]
    assert list(df[EXTRACTION_ALERTS]) == ["", "Quantité illisible"]


def test_apply_editor_edits_cells_deletions_additions_without_touching_source():
    base = editor_frame(_items())
    state = {"edited_rows": {"0": {"Qté": 5}}, "deleted_rows": [1], "added_rows": [{"SKU": "NEW-1", "Qté": 1, "_index": 9}]}
    out = apply_editor_edits(base, state)
    assert list(out["SKU"]) == ["DGK-TEE-0012", "NEW-1"]
    assert out.loc[1, "Qté"] == 5 and out.loc[2, "Qté"] == 1
    assert list(out.index) == [1, 2]
    assert base.loc[1, "Qté"] == 3 and len(base) == 2  # tableau de référence intact
    assert apply_editor_edits(base, None).equals(base)


def test_line_alerts_merges_extraction_and_normalisation_by_position():
    df = editor_frame(_items())
    alerts = _alerts(df)
    assert alerts[0] == []
    assert alerts[1][0] == "Quantité illisible"
    assert any(a.startswith(NO_COST) for a in alerts[1])


def test_line_alerts_skips_rows_without_sku_and_removes_duplicates():
    df = apply_editor_edits(editor_frame(_items()), {"edited_rows": {0: {"SKU": ""}}})
    assert line_alerts(df, [["A", "A", "B"]]) == [[], ["A", "B"]]


def test_fixing_a_line_removes_its_alert_and_normalisation_alerts_are_not_reread():
    df = with_alerts(editor_frame(_items()), _alerts(editor_frame(_items())))
    fixed = apply_editor_edits(df, {"edited_rows": {1: {"PU Net": 12.0}}})
    alerts = _alerts(fixed)
    assert not any(a.startswith(NO_COST) for a in alerts[1])  # la colonne Alertes affichée n'est pas relue
    assert alerts[1] == ["Quantité illisible"]  # l'alerte d'extraction reste
    assert alerts_changed(fixed, alerts)
    assert not alerts_changed(with_alerts(fixed, alerts), alerts)


def test_alerts_changed_ignores_added_row_without_alert():
    df = with_alerts(editor_frame(_items()), [[], ["X"]])
    added = apply_editor_edits(df, {"added_rows": [{"SKU": "NEW-1"}]})
    assert not alerts_changed(added, [[], ["X"], []])
    assert alerts_changed(added, [[], ["X"], ["Y"]])


def test_group_alerts_gives_line_numbers_and_unique_skus():
    df = editor_frame(_items() + [LineItem(sku="DGK-TEE-0013", description="DGK STACKED TEE WHITE", size="XL", qty=1)])
    grouped = group_alerts(df, [["A"], ["A", "B"], ["A"]])
    assert grouped == {"A": ([1, 2, 3], ["DGK-TEE-0012", "DGK-TEE-0013"]), "B": ([2], ["DGK-TEE-0013"])}


def test_with_alerts_only_changes_computed_columns():
    df = editor_frame(_items())
    out = with_alerts(df, [["A"], []])
    assert list(out[STATUS]) == [ALERT_MARK, ""] and list(out[ALERTS]) == ["A", ""]
    assert out.drop(columns=[STATUS, ALERTS]).equals(df.drop(columns=[STATUS, ALERTS]))
