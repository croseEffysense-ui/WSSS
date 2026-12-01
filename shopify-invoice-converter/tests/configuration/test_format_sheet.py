"""Format du Google Sheet : un onglet par objet (Types de produits, Marques…), en-têtes français, listes « ; ».
Lecture des deux formats (détection automatique), écriture du seul format actuel, zéro perte de données."""
import json
from pathlib import Path

import pytest

from aides import FakeGateway, _local

from stockage.sources import (
    ALL_SHEETS, DOC_COLLECTIONS, DOC_FORMATS, DOC_MAPPING, DOC_RULES, DOC_SCORES, DOC_SHEETS, FORMAT_EMPTY, FORMAT_NEW,
    FORMAT_OLD, LEGACY_DOC_SHEETS, OLD_FORMAT_MESSAGE, T_BRANDS, T_COLLECTIONS, T_SETTINGS, T_TYPES, SheetsStore,
    StorageError, _legacy_doc_to_sheets, detect_format, docs_to_sheets, read_table, sheets_to_doc,
)
from converter.sizes import DOC_SIZES

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "sheet_ancien_anonymise.json"
DOCS = [DOC_RULES, DOC_MAPPING, DOC_COLLECTIONS, DOC_FORMATS, DOC_SIZES, DOC_SCORES]


def ancien() -> dict:
    """Copie anonymisée du vrai Sheet, à l'ancien format (13 onglets dont LISEZ-MOI et deux copies)."""
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["sheets"]


def legacy_sheets(docs: dict) -> dict:
    """Sheet à l'ancien format fabriqué à partir de documents (comme avant la migration)."""
    out = {}
    for doc, data in docs.items():
        out.update(_legacy_doc_to_sheets(doc, data))
    return out


# ----------------------------- Zéro perte : ancien -> documents -> nouveau -> documents -----------------------------
def test_vraies_donnees_anonymisees_aller_retour_identique():
    sheets = ancien()
    assert detect_format(sheets) == FORMAT_OLD
    avant = {d: sheets_to_doc(d, sheets) for d in DOCS}
    onglets = docs_to_sheets(avant)
    assert set(onglets) == set(ALL_SHEETS) and detect_format(onglets) == FORMAT_NEW
    apres = {d: sheets_to_doc(d, onglets) for d in DOCS}
    assert apres == avant
    assert docs_to_sheets(apres) == onglets  # réécriture stable
    # volumes de vos données : rien n'a disparu
    assert (len(avant[DOC_RULES]["product_types"]), len(avant[DOC_MAPPING]), len(avant[DOC_RULES]["brands"])) == (66, 66, 84)
    assert len(avant[DOC_COLLECTIONS]["allowed"]) == 181 and len(avant[DOC_COLLECTIONS]["by_brand"]) == 70
    assert sum(len(v) if isinstance(v, list) else 1 for v in avant[DOC_COLLECTIONS]["by_type_key"].values()) == 58
    assert len(onglets[T_TYPES]) - 1 == 66 and len(onglets[T_BRANDS]) - 1 == 84


def test_config_livree_aller_retour_identique_par_le_nouveau_format():
    docs = {d: _local().load(d) for d in DOCS if d != DOC_SCORES}
    old = legacy_sheets(docs)
    avant = {d: sheets_to_doc(d, old) for d in docs}
    assert {d: sheets_to_doc(d, docs_to_sheets(avant)) for d in docs} == avant


# ----------------------------- Détection du format -----------------------------
def test_detection_du_format():
    assert detect_format({}) == FORMAT_EMPTY
    assert detect_format({"brands": [["brand"]], T_BRANDS: []}) == FORMAT_OLD
    assert detect_format({"brands": [["brand"], ["X"]], T_BRANDS: [["Marque"]]}) == FORMAT_NEW  # le nouveau l'emporte
    # les mêmes fonctions lisent l'un ou l'autre
    assert sheets_to_doc(DOC_RULES, {"colors": [["color"], ["Black"]]})["colors"] == ["Black"]
    assert sheets_to_doc(DOC_RULES, {"Couleurs": [["Couleur"], ["Black"]]})["colors"] == ["Black"]


# ----------------------------- En-têtes -----------------------------
def test_en_tetes_souples_mais_colonnes_obligatoires():
    rows = [["  MOTS reconnus ", "code", "Type  shopify", "variantes", "mot_du_titre", "COLLECTIONS", "Remarques"],
            ["Tee ; T-Shirt", "tee", "T-Shirt", "apparel", "T-Shirt", "A", "libre"]]
    assert read_table(rows, T_TYPES)[0]["keywords"] == "Tee ; T-Shirt"
    assert read_table([["keywords", "type_key", "kind", "label", "product_type", "collections"], ["a"]], T_TYPES)  # anglais
    with pytest.raises(StorageError) as exc:
        read_table([["Code", "Mots reconnus"], ["x", "y"]], T_TYPES)
    assert "Types de produits" in str(exc.value) and "Mot du titre, Code, Mots reconnus, Variantes, Type Shopify, Collections" in str(exc.value)


# ----------------------------- Séparateurs -----------------------------
def test_separateurs_point_virgule():
    sheets = {
        T_TYPES: [["Mot du titre", "Code", "Mots reconnus", "Variantes", "Type Shopify", "Collections"],
                  ["Protège", "pads", "genouillère, protège ; pads", "other", "Protections",
                   "Protection de Skate (Genou, Poigné, etc) ; NB Numeric | 933 Reynolds"]],
        T_BRANDS: [["Marque", "Collections"], ["Vans", "A ; B"]],
        T_SETTINGS: [["Réglage", "Valeur"], ["Mots retirés des titres", "(EU) ; ADULT, KIDS"],
                     ["Nos identifiants", "FR1, exemple.test"], ["sized_numeric_kinds", "apparel ; cap"]],
    }
    rules, coll = sheets_to_doc(DOC_RULES, sheets), sheets_to_doc(DOC_COLLECTIONS, sheets)
    assert rules["product_types"][0]["keywords"] == ["genouillère", "protège", "pads"]  # « , » toléré : jamais dans un mot
    assert coll["by_type_key"]["pads"] == ["Protection de Skate (Genou, Poigné, etc)", "NB Numeric | 933 Reynolds"]
    assert coll["by_brand"] == {"Vans": ["A", "B"]}
    assert rules["title_ignore"] == ["(EU)", "ADULT, KIDS"]  # la virgule fait partie du mot retiré
    assert rules["own_identifiers"] == ["FR1", "exemple.test"] and rules["sized_numeric_kinds"] == ["apparel", "cap"]


def test_reglage_absent_valeur_par_defaut():
    rules = sheets_to_doc(DOC_RULES, {T_SETTINGS: [["Réglage", "Valeur"]], T_TYPES: [["Mot du titre", "Code",
                                      "Mots reconnus", "Variantes", "Type Shopify", "Collections"]]})
    assert rules["sized_numeric_kinds"] == ["apparel"] and rules["title_ignore"] == []
    assert rules["own_identifiers"] == ["FR71419568217", "wallstreetskateshop.com"]


# ----------------------------- Cas limites sans perte -----------------------------
def test_code_sans_regle_et_marque_non_cherchee_conserves():
    docs = {
        DOC_RULES: {"brands": ["Vans"], "colors": [], "product_types": [
            {"keywords": ["tee"], "type_key": "tee", "kind": "apparel", "label": "T-Shirt"}],
            "sized_numeric_kinds": ["apparel"], "own_identifiers": ["FR1"], "title_ignore": []},
        DOC_MAPPING: {"tee": "T-Shirt", "orphelin": "Divers"},
        DOC_COLLECTIONS: {"allowed": ["A"], "by_type_key": {"tee": "A", "seul": ["A", "B"]}, "by_brand": {"Vans": "A", "Encore": "A"}},
    }
    tabs = docs_to_sheets(docs)
    assert ["", "orphelin", "", "", "", "Divers"] in tabs[T_TYPES] and ["", "seul", "", "", "", "", "A ; B"] in tabs[T_TYPES]
    assert ["Encore", "A", "non"] in tabs[T_BRANDS]
    back = {d: sheets_to_doc(d, tabs) for d in docs}
    # un code qui n'a que des collections reçoit un Type Shopify vide : même effet (alerte « sans Type Shopify »)
    assert back == {**docs, DOC_MAPPING: {**docs[DOC_MAPPING], "seul": ""}}


def test_code_en_double_type_shopify_et_collections_une_seule_fois():
    rule = {"keywords": ["a"], "type_key": "x", "kind": "other", "label": "A"}
    docs = {DOC_RULES: {"product_types": [rule, {**rule, "keywords": ["b"]}]}, DOC_MAPPING: {"x": "X"},
            DOC_COLLECTIONS: {"by_type_key": {"x": ["A", "B"]}}}
    tabs = docs_to_sheets(docs)
    assert tabs[T_TYPES][2][5:] == []  # 2e ligne du code : ni Type Shopify ni collections (pas de doublon à la relecture)
    assert sheets_to_doc(DOC_MAPPING, tabs) == {"x": "X"}
    assert sheets_to_doc(DOC_COLLECTIONS, tabs)["by_type_key"] == {"x": ["A", "B"]}


# ----------------------------- Application : SheetsStore -----------------------------
def test_sheet_ancien_format_lu_mais_configuration_non_enregistree():
    gw = FakeGateway()
    gw.sheets.update(ancien())
    store = SheetsStore(gw, seed=_local())
    rules = store.load(DOC_RULES)
    assert store.format == FORMAT_OLD and len(rules["brands"]) == 84
    assert gw.writes == []  # aucun onglet créé ni pré-rempli dans un Sheet pas encore migré
    with pytest.raises(StorageError, match="ancien format"):
        store.save(DOC_RULES, rules)
    assert gw.writes == [] and "migration" in OLD_FORMAT_MESSAGE
    # les records du jeu continuent de s'enregistrer, dans l'onglet de l'ancien format
    store.save(DOC_SCORES, {"scores": [{"pseudo": "Z", "score": "9", "date": "d"}]})
    assert gw.writes == ["scores"] and gw.sheets["scores"][0] == ["pseudo", "score", "date"]


def test_onglets_partages_enregistres_ensemble_comme_l_editeur():
    from stockage.fiches_config import Family, docs_from_families, families_from_docs, upsert_family
    gw = FakeGateway()
    store = SheetsStore(gw, seed=_local())
    rules, mapping, coll = (store.load(d) for d in (DOC_RULES, DOC_MAPPING, DOC_COLLECTIONS))
    families = upsert_family(families_from_docs(rules, mapping, coll),
                             Family("bonnet", "Bonnet", ["bonnet"], "cap", shopify_type="Bonnet", collections=["Bonnets", "Hiver"]))
    new = dict(zip((DOC_RULES, DOC_MAPPING, DOC_COLLECTIONS), docs_from_families(families, rules, mapping, coll)))
    gw.writes = []
    for doc, data in new.items():  # l'éditeur enregistre les trois documents l'un après l'autre
        store.save(doc, data)
    assert set(gw.writes) <= {T_TYPES, T_BRANDS, T_COLLECTIONS, "Couleurs", T_SETTINGS} and T_TYPES in gw.writes
    store.refresh()
    assert {d: store.load(d) for d in new} == new
    row = next(r for r in gw.sheets[T_TYPES] if r[1:2] == ["bonnet"])
    assert row[5:] == ["Bonnet", "Bonnets ; Hiver"]


def test_anciens_onglets_ignores_si_le_nouveau_format_existe():
    gw = FakeGateway()
    gw.sheets.update(docs_to_sheets({d: _local().load(d) for d in DOC_SHEETS if d != DOC_SCORES}))
    gw.sheets["brands"] = [["brand"], ["Marque fantôme"]]
    store = SheetsStore(gw, seed=_local())
    assert "Marque fantôme" not in store.load(DOC_RULES)["brands"] and store.format == FORMAT_NEW
    assert "brands" not in LEGACY_DOC_SHEETS[DOC_MAPPING]


# ----------------------------- Diagnostic : saisies à vérifier -----------------------------
def test_diagnostic_signale_les_erreurs_de_saisie():
    from stockage.diagnostic import sheet_content_problems, sheet_format
    sheets = {
        T_COLLECTIONS: [["Collection"], ["A"], ["B"], ["Protection (Genou, etc)"]],
        T_TYPES: [["Mot du titre", "Code", "Mots reconnus", "Variantes", "Type Shopify", "Collections"],
                  ["T-Shirt", "tee", "tee", "apparel", "T-Shirt", "A, B"],
                  ["Pads", "pads", "pads", "other", "", "Protection (Genou, etc)"],
                  ["Sans code", "", "x", "other"],
                  ["", "seul", "", "", "Divers"],
                  ["Cap", "tee", "cap", "casquette", "", "Typo"]],
        T_BRANDS: [["Marque", "Collections", "Cherchée dans les factures"], ["Vans", "A ; B", "peut-être"]],
        T_SETTINGS: [["Réglage", "Valeur"], ["Nos identifiants", "FR1"], ["Couleur préférée", "bleu"]],
    }
    problems = "\n".join(sheet_content_problems(sheets))
    assert "« A, B » inconnue : séparez les collections par « ; »" in problems
    assert "Protection (Genou, etc)" not in problems  # virgule dans un nom autorisé : pas une erreur
    assert "ligne 4 : pas de Code" in problems and "ligne 5 (code « seul ») : aucun mot reconnu" in problems
    assert "ligne 6 (code « tee ») : code déjà utilisé ligne 2" in problems and "Variantes « casquette »" in problems
    assert "« Typo » inconnue (absente de l'onglet Collections" in problems
    assert "« peut-être »" in problems and "« Mots retirés des titres » absente" in problems and "« Couleur préférée » inconnu" in problems
    assert (sheet_format(["brands", "Marques"]), sheet_format(["brands"]), sheet_format(["Feuille 1"])) == (FORMAT_NEW, FORMAT_OLD, FORMAT_EMPTY)
