"""Santé de la configuration (points à compléter) et validité de la config livrée."""

from aides import COLL, MAPPING, RULES, _local


def test_config_health():
    from stockage.config import config_health
    issues = config_health(RULES, MAPPING, COLL)
    assert any("sans Type Shopify" in i for i in issues)
    assert config_health({"brands": ["A"], "product_types": []}, {}, {"allowed": ["X"]}) == []


def test_config_health_flags_invalid_kind_and_duplicates():
    from stockage.config import config_health
    rules = {"brands": ["A"], "product_types": [
        {"type_key": "a", "kind": "oops"}, {"type_key": "a", "kind": "deck"}]}
    out = " ".join(config_health(rules, {"a": "X"}, {"allowed": ["Y"]}))
    assert "« Variantes créées » invalide" in out and "en double" in out


# ----------------------------- Formats fournisseurs -----------------------------
def test_shipped_formats_are_all_valid():
    from stockage.config import config_health
    from stockage.config import load_formats
    profiles, templates, problems = load_formats()
    assert (profiles or templates) and not problems
    assert not any("format" in i.lower() for i in config_health(RULES, MAPPING, COLL, _local().load("supplier_formats.json")))
