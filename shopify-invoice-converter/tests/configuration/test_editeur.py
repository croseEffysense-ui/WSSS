"""Tableaux éditables de Paramètres Shopify → Données métier : validation."""


def test_empty_text_tables_are_editable_and_blank_cells_ignored():
    import pandas as pd
    from stockage.tables_config import text_df, clean_list, validate_collections, validate_mapping, validate_types
    # tableau vide : la colonne doit être du texte (sinon Streamlit refuse la saisie de texte)
    assert str(text_df(pd.DataFrame({"Collection": []}))["Collection"].dtype) == "string"
    allowed = text_df(pd.DataFrame({"Collection": ["Skate", None]}))
    by_type = text_df(pd.DataFrame([{"type_key": "deck", "collection": "Skate"}, {"type_key": None, "collection": None}]))
    data, errs = validate_collections(allowed, by_type)  # cellules vides = pd.NA : ignorées, jamais « <NA> »
    assert data == {"allowed": ["Skate"], "by_type_key": {"deck": "Skate"}, "by_brand": {}} and not errs
    assert clean_list(pd.Series(["A", pd.NA], dtype="string"), "x") == (["A"], [])
    mapping, errs = validate_mapping(text_df(pd.DataFrame([{"type_key": "tee", "product_type": None}])))
    assert mapping == {"tee": ""} and not errs
    rules, errs = validate_types(text_df(pd.DataFrame([{"keywords": None, "type_key": None, "kind": None, "label": None}])))
    assert rules == [] and not errs


def test_kind_shown_with_label_is_saved_as_code():
    import pandas as pd
    from stockage.tables_config import KIND_LABELS, validate_types
    rules, errs = validate_types(pd.DataFrame([{"keywords": "tee", "type_key": "tee", "kind": KIND_LABELS["apparel"], "label": "T-Shirt"}]))
    assert not errs and rules[0]["kind"] == "apparel"


def test_config_validation():
    import pandas as pd
    from stockage.tables_config import clean_list, validate_collections, validate_mapping, validate_types

    vals, errs = clean_list(["DGK", " dgk ", "", None, "Enjoi"], "Marques")
    assert vals == ["DGK", "Enjoi"] and len(errs) == 1

    rules, errs = validate_types(pd.DataFrame([
        {"keywords": "Tee, T-Shirt", "type_key": "tee", "kind": "apparel", "label": "T-Shirt"},
        {"keywords": "", "type_key": "tee", "kind": "bad", "label": ""},
    ]))
    assert rules[0]["keywords"] == ["tee", "t-shirt"] and len(errs) == 3

    mapping, errs = validate_mapping(pd.DataFrame([{"type_key": "wallet", "product_type": "Porte Feuille"}]))
    assert mapping == {"wallet": "Porte Feuille"} and not errs

    data, errs = validate_collections(
        pd.DataFrame({"Collection": ["Skate"]}),
        pd.DataFrame([{"type_key": "deck", "collection": "Skate"}, {"type_key": "tee", "collection": "Nope"}]),
    )
    assert data["by_type_key"] == {"deck": "Skate"} and len(errs) == 1


def test_validate_formats_table():
    import pandas as pd
    from stockage.tables_config import FORMAT_COLUMNS, validate_formats

    def row(name, *cols, notes=""):
        return {"name": name, **{c: (cols[i] if i < len(cols) else None) for i, c in enumerate(FORMAT_COLUMNS)}, "notes": notes}

    ok, errs = validate_formats(pd.DataFrame([row("DGK", "Qté", None, "PU Net", "Total", notes="2025"), row(None)]))
    assert not errs and ok == [{"name": "DGK", "columns": ["qty", "unit_price_net", "total"], "notes": "2025"}]  # trou compacté, ligne vide ignorée

    _, errs = validate_formats(pd.DataFrame([row("A", "Qté"), row("a", "Total"), row("", "Qté", "Qté")]))
    assert len(errs) == 4  # doublon de nom, Qté manquante, nom requis, colonne en double

    formats, errs = validate_formats(pd.DataFrame([row(None)]))
    assert formats == [] and not errs  # aucun format fin de ligne : permis (modèles et lecture auto des tableaux)
