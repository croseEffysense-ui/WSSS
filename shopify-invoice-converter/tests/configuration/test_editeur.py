"""Tableaux éditables de Paramètres Shopify → Données métier (listes, modèles de facture) : validation.
Les fiches (familles, marques, collections) sont testées dans test_fiches.py."""


def test_empty_text_tables_are_editable_and_blank_cells_ignored():
    import pandas as pd
    from stockage.tables_config import clean_list, text_df
    # tableau vide : la colonne doit être du texte (sinon Streamlit refuse la saisie de texte)
    assert str(text_df(pd.DataFrame({"Collection": []}))["Collection"].dtype) == "string"
    assert clean_list(pd.Series(["A", pd.NA], dtype="string"), "x") == (["A"], [])  # cellule vide = pd.NA, jamais « <NA> »


def test_config_validation():
    from stockage.tables_config import clean_list
    vals, errs = clean_list(["DGK", " dgk ", "", None, "Enjoi"], "Marques")
    assert vals == ["DGK", "Enjoi"] and len(errs) == 1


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
