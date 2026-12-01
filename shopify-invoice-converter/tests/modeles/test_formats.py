"""Formats fournisseurs : libellés des colonnes, validation, lecture du document de config."""
from converter.formats import profiles_from_doc


def test_field_key_accepts_labels_keys_and_aliases():
    from converter.formats import columns_from_text, columns_to_text, field_key
    assert field_key("Qté") == "qty" and field_key("PU HT (brut)") == "unit_price_gross" and field_key("pu") == "unit_price_net"
    assert field_key("Prix public TTC") == "public_price" and field_key("total_ht") == "total" and field_key("n'importe quoi") is None
    cols = columns_from_text("Qté, PU Net, Total")
    assert cols == ["qty", "unit_price_net", "total"] and columns_from_text(columns_to_text(cols)) == cols
    assert columns_from_text("qty, bidule") == ["qty", "bidule"]  # inconnu conservé pour être signalé


def test_validate_format_rules():
    from converter.formats import validate_format
    assert validate_format("DGK", ["qty", "total"]) == []
    assert any("indispensable" in e for e in validate_format("X", ["total"]))
    assert any("double" in e for e in validate_format("X", ["qty", "qty"]))
    assert any("inconnue" in e for e in validate_format("X", ["qty", "bidule"]))
    assert any("requis" in e for e in validate_format("", ["qty"])) and any("au moins" in e for e in validate_format("X", []))


def test_profiles_from_doc_skips_invalid_and_duplicates_with_report():
    from converter.formats import profiles_from_doc
    doc = {"formats": [
        {"name": "A", "columns": ["qty", "total"]},
        {"name": "a", "columns": ["qty"]},  # doublon (casse ignorée)
        {"name": "B", "columns": ["total"]},  # sans Qté
        {"name": "", "columns": ["qty"]},  # sans nom
    ]}
    profiles, problems = profiles_from_doc(doc)
    assert profiles == {"A": ["qty", "total"]} and len(problems) == 3
