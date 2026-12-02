"""Ligne de facture -> variantes Shopify : tailles, regroupement, titres."""
from stockage.config import template_columns
from converter.normalizer import normalize_item, normalize_size
from converter.pdf_parser import parse_text
from converter.shopify_builder import build_dataframe

from aides import BL, COLL, MAPPING, RULES, SAMPLE


def test_size_normalisation():
    assert normalize_size("2M") == "M" and normalize_size("3L") == "L" and normalize_size("4XL") == "XL"
    assert normalize_size("S/M") == "S/M" and normalize_size("Black") is None


def test_build_csv_grouping_and_rules():
    items = parse_text(SAMPLE, BL)
    prods = [normalize_item(i, RULES, MAPPING, COLL, 2.4, 20) for i in items]
    df = build_dataframe(prods, template_columns())
    assert list(df.columns) == template_columns()
    tee = df[df["URL handle"] == df["URL handle"].iloc[0]]
    assert len(tee) == 2 and tee["Title"].iloc[1] == ""
    assert set(tee["Option1 name"]) == {"Taille"} and list(tee["Option1 value"]) == ["M", "L"]
    # étiquette couleur en fin de Tags (sans variante configurée : la couleur du titre elle-même)
    assert df["Tags"].iloc[0] == "nouveautés, Black" and df["Published on online store"].iloc[0] == "FALSE"
    wheel = df[df["Option1 name"] == "Dureté"].iloc[0]
    assert wheel["Option2 value"] == "56mm" and wheel["Title"].endswith("56MM - 99D")
    wallet = df[df["Vendor"] == "DGK"].iloc[1]
    assert wallet["Type"] == "Porte Feuille" and wallet["Option1 name"] == ""


def test_title_has_no_duplicated_type_keyword():
    from converter.models import LineItem
    p = normalize_item(LineItem(sku="DGK-WAL-0001", description="DGK Wallet Brown", qty=1, unit_price_net=15, public_price=39.9),
                       RULES, MAPPING, COLL, 2.4, 20)
    assert p.title == "DGK - Wallet - Brown"
    p = normalize_item(LineItem(sku="SPI-WHE-0100", description="Spitfire Wheels Conical Full Wallstreet 99D 56mm", qty=4, unit_price_net=25),
                       RULES, MAPPING, COLL, 2.4, 20)
    assert p.title == "Spitfire Wheels - Conical Full Wallstreet - 56MM - 99D"
