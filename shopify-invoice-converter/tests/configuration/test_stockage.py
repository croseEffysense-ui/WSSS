"""Stockage de la config : fichiers JSON locaux et Google Sheet (passerelle simulée)."""

from aides import FakeGateway, _local, _strip


def test_save_json_roundtrip(tmp_path, monkeypatch):
    from stockage import config
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    config.save_json("x.json", {"a": "é"})
    assert config.load_json("x.json") == {"a": "é"}


def test_sheets_seed_and_roundtrip_equals_local():
    from stockage.sources import ALL_SHEETS, SheetsStore
    gw = FakeGateway()
    store = SheetsStore(gw, seed=_local())
    for doc in ("product_rules.json", "product_type_mapping.json", "collections.json", "supplier_formats.json"):
        assert store.load(doc) == _strip(_local().load(doc))
    assert set(gw.sheets) == set(ALL_SHEETS)  # onglets créés et pré-remplis


def test_sheets_save_writes_only_changed_sheets_and_caches():
    from stockage.sources import T_TYPES, SheetsStore
    gw = FakeGateway()
    store = SheetsStore(gw, seed=_local())
    mapping = store.load("product_type_mapping.json")
    reads_before, gw.writes = gw.reads, []
    store.load("collections.json"); store.load("product_rules.json")
    assert gw.reads == reads_before  # servi par le cache
    mapping["deck"] = "Planche"
    store.save("product_type_mapping.json", mapping)
    assert gw.writes == [T_TYPES]  # le Type Shopify est une colonne de « Types de produits »
    store.save("product_type_mapping.json", mapping)  # inchangé : aucune écriture
    assert gw.writes == [T_TYPES]
    assert store.load("product_type_mapping.json")["deck"] == "Planche"


def test_sheets_direct_edit_visible_after_refresh_and_column_order_free():
    from stockage.sources import T_TYPES, SheetsStore
    gw = FakeGateway()
    store = SheetsStore(gw, seed=_local())
    store.load("product_type_mapping.json")
    gw.sheets[T_TYPES] = [["Collections", "type shopify", "Code", "notes", "Variantes", "Mots reconnus", "Mot du titre"],
                          ["", "Casquette", "cap", "x", "", "", ""], ["", "", "", "", "", "", ""]]
    assert store.load("product_type_mapping.json").get("cap") != "Casquette"  # cache encore valide
    store.refresh()
    assert store.load("product_type_mapping.json") == {"cap": "Casquette"}


def test_sheets_missing_column_gives_clear_error():
    import pytest
    from stockage.sources import T_TYPES, SheetsStore, StorageError
    gw = FakeGateway()
    store = SheetsStore(gw, seed=_local())
    store.load("collections.json")
    gw.sheets[T_TYPES] = [["Code"], ["cap"]]
    store.refresh()
    with pytest.raises(StorageError, match="Types de produits.*Type Shopify"):
        store.load("product_type_mapping.json")


def test_build_store_selection():
    import pytest
    from stockage.sources import StorageError, build_store
    local = _local()
    assert build_store({}, {}, local) is local  # rien de configuré
    assert build_store({"config_sheet": {"spreadsheet": "x"}, "gcp_service_account": {"a": 1}}, {"CONFIG_BACKEND": "json"}, local) is local
    with pytest.raises(StorageError, match="incomplète"):
        build_store({"config_sheet": {"spreadsheet": "x"}}, {}, local)
    with pytest.raises(StorageError, match="JSON"):
        build_store({}, {"GOOGLE_SERVICE_ACCOUNT_JSON": "{bad", "CONFIG_SHEET_ID": "x"}, local)


def test_sheets_formats_roundtrip_and_hand_edit():
    from stockage.sources import T_FORMATS, SheetsStore
    gw = FakeGateway()
    store = SheetsStore(gw, seed=_local())
    doc = store.load("supplier_formats.json")
    doc["formats"].append({"name": "Spitfire", "columns": ["qty", "unit_price_net"], "notes": "BL 2025"})
    store.save("supplier_formats.json", doc)
    assert gw.writes[-1] == T_FORMATS and gw.sheets[T_FORMATS][-1] == ["Spitfire", "Qté, PU Net", "BL 2025"]
    # édition à la main dans le Sheet : libellés libres, ordre des colonnes libre, anciens en-têtes anglais acceptés
    gw.sheets[T_FORMATS] = [["notes", "columns", "name"], ["", "quantité, pu ht, total", "Vans"]]
    store.refresh()
    assert store.load("supplier_formats.json") == {"formats": [{"name": "Vans", "columns": ["qty", "unit_price_gross", "total"], "notes": ""}]}


def test_local_save_formats_roundtrip(tmp_path):
    from stockage.sources import LocalJsonStore
    store = LocalJsonStore(tmp_path)
    store.save("supplier_formats.json", {"formats": [{"name": "É", "columns": ["qty"], "notes": ""}]})
    assert store.load("supplier_formats.json")["formats"][0]["name"] == "É"
