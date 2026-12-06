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
