"""Fiches de Données métier (stockage/fiches_config.py) : aller-retour fiches <-> documents, codes générés, contrôles."""
import copy
import json
from pathlib import Path

import pytest

from aides import _local
from stockage.fiches_config import (
    ERROR, WARNING, BrandRow, Family, apply_collection_list, brand_problems, brands_from_docs, chart_usage,
    collection_usage, docs_from_brands, docs_from_families, families_from_docs, family_problems, keyword_conflicts,
    move_family, new_type_key, parse_keywords, remove_family, rename_chart, templates_using_family, try_designation,
    upsert_family, word_list_conflicts,
)

FIGEE = Path(__file__).resolve().parents[1] / "golden" / "config_figee"

# Config volontairement « tordue » : valeurs texte et liste, casse différente, orphelins, clés inconnues, _comment
RULES = {
    "_comment": "x",
    "brands": ["Santa Cruz", "Vans"],
    "colors": ["Black"],
    "product_types": [
        {"keywords": ["hood tee", "hoodie"], "type_key": "hoodie", "kind": "apparel", "label": "Hoodie", "size_chart": "Vêtements"},
        {"keywords": ["tee", "+stan smith"], "type_key": "tee", "kind": "apparel", "label": "T-Shirt", "extra": 1},
        {"label": "", "type_key": "misc", "keywords": ["misc"], "kind": "other"},
    ],
    "sized_numeric_kinds": ["apparel"],
    "title_ignore": ["(EU)"],
}
MAPPING = {"_comment": "y", "tee": "T-Shirt", "hoodie": None, "orphelin": "Vieux"}
COLL = {
    "allowed": ["Textile", "Santa Cruz", "Skate"],
    "by_type_key": {"tee": "Textile", "hoodie": ["Textile", "Skate"], "fantome": "Textile", "vide": ""},
    "by_brand": {"santa cruz": "Santa Cruz", "Adidas": ["Textile"]},
}


def _docs(folder):
    def load(name):
        return json.loads((folder / name).read_text(encoding="utf-8"))
    return load("product_rules.json"), load("product_type_mapping.json"), load("collections.json")


@pytest.mark.parametrize("docs", [
    (RULES, MAPPING, COLL),
    _docs(FIGEE),
    (_local().load("product_rules.json"), _local().load("product_type_mapping.json"), _local().load("collections.json")),
], ids=["cas_limites", "config_figee", "config_locale"])
def test_round_trip_unchanged_documents(docs):
    rules, mapping, coll = docs
    before = copy.deepcopy(docs)
    out = docs_from_families(families_from_docs(rules, mapping, coll), rules, mapping, coll)
    assert json.dumps(out, ensure_ascii=False) == json.dumps(before, ensure_ascii=False)  # ordre des clés compris
    r2, c2 = docs_from_brands(brands_from_docs(rules, coll), rules, coll)
    assert json.dumps((r2, c2), ensure_ascii=False) == json.dumps((before[0], before[2]), ensure_ascii=False)
    c3, problems = apply_collection_list([(c, c) for c in coll.get("allowed", [])], coll)
    assert json.dumps(c3, ensure_ascii=False) == json.dumps(before[2], ensure_ascii=False) and not problems
    assert (rules, mapping, coll) == before  # les documents d'origine ne sont jamais modifiés


def test_family_view_groups_the_four_old_sections():
    fams = families_from_docs(RULES, MAPPING, COLL)
    assert [f.type_key for f in fams] == ["hoodie", "tee", "misc"]
    hoodie, tee, misc = fams
    assert hoodie.collections == ["Textile", "Skate"] and hoodie.size_chart == "Vêtements" and hoodie.shopify_type == ""
    assert tee.shopify_type == "T-Shirt" and tee.collections == ["Textile"] and tee.keywords == ["tee", "+stan smith"]
    assert misc.name == "misc"  # sans mot du titre : nom tiré du premier mot


def test_edit_add_delete_family_only_touches_what_changed():
    fams = families_from_docs(RULES, MAPPING, COLL)
    tee = fams[1]
    fams = upsert_family(fams, Family(**{**tee.__dict__, "shopify_type": "Tee-shirt", "collections": ["Textile", "Skate"]}))
    fams = upsert_family(fams, Family("", label="Cap", keywords=["cap"], kind="cap", shopify_type="Casquette", collections=["Skate"]))
    fams = remove_family(fams, "misc")
    rules, mapping, coll = docs_from_families(fams, RULES, MAPPING, COLL)
    assert [r["type_key"] for r in rules["product_types"]] == ["hoodie", "tee", "cap"]
    assert rules["product_types"][1]["extra"] == 1  # clé inconnue conservée
    assert rules["product_types"][2] == {"keywords": ["cap"], "type_key": "cap", "kind": "cap", "label": "Cap"}
    assert mapping == {"_comment": "y", "tee": "Tee-shirt", "hoodie": None, "orphelin": "Vieux", "cap": "Casquette"}
    assert coll["by_type_key"] == {"tee": ["Textile", "Skate"], "hoodie": ["Textile", "Skate"], "fantome": "Textile",
                                   "vide": "", "cap": "Skate"}
    # suppression : Type Shopify et collections de la famille partent avec elle
    rules, mapping, coll = docs_from_families(remove_family(fams, "tee"), RULES, MAPPING, COLL)
    assert "tee" not in mapping and "tee" not in coll["by_type_key"]


def test_new_family_without_shopify_type_gets_an_empty_entry():
    fams = upsert_family(families_from_docs(RULES, MAPPING, COLL), Family("", label="Bag", keywords=["bag"]))
    _, mapping, _ = docs_from_families(fams, RULES, MAPPING, COLL)
    assert mapping["bag"] == ""  # signalé par la santé de la configuration


def test_generated_codes():
    assert new_type_key("T-Shirt", []) == "t-shirt"
    assert new_type_key("Hoodie", ["hoodie", "Hoodie-2"]) == "hoodie-3"
    assert new_type_key("Porte-Feuille é", []) == "porte-feuille-e"
    assert new_type_key("!!", []) == "famille"
    assert parse_keywords(" Tee, T-Shirt ,, +Half Cab ") == ["tee", "t-shirt", "+half cab"]


def test_move_family_changes_detection_order():
    fams = families_from_docs(RULES, MAPPING, COLL)
    assert [f.type_key for f in move_family(fams, "tee", -1)] == ["tee", "hoodie", "misc"]
    assert [f.type_key for f in move_family(fams, "hoodie", -1)] == ["hoodie", "tee", "misc"]  # déjà en haut
    rules, _, _ = docs_from_families(move_family(fams, "misc", 1), RULES, MAPPING, COLL)
    assert rules == RULES


def test_keyword_conflicts():
    fams = [Family("tee", label="T-Shirt", keywords=["tee"]), Family("hoodie", label="Hoodie", keywords=["hood tee", "hoodie"]),
            Family("x", label="X", keywords=["+tee"])]
    out = keyword_conflicts(fams)
    assert "« hood tee » contient « tee »" in out["hoodie"][0] and "« tee » est aussi un mot" in out["x"][0]
    assert keyword_conflicts(list(reversed(fams[:2]))) == {}  # Hoodie au-dessus : plus de conflit


def test_family_problems():
    fams = families_from_docs(RULES, MAPPING, COLL)
    new = Family("", label="Hoodie", keywords=[], kind="??", size_chart="Inconnu", collections=["Nope"])
    problems = family_problems(new, fams, COLL["allowed"], ["Vêtements"])
    errors = [p.message for p in problems if p.level == ERROR]
    warnings = [p.message for p in problems if p.level == WARNING]
    assert len(errors) == 3 and problems[0].level == ERROR  # mots, variantes, collection ; erreurs d'abord
    assert any("Type Shopify manquant" in w for w in warnings) and any("Inconnu" in w for w in warnings)
    assert any("s'écrit déjà « Hoodie »" in w for w in warnings)
    tee = fams[1]  # « tee » contenu dans « hood tee » mais Hoodie est plus haut : le conflit est pour Hoodie, pas T-Shirt
    assert not [p for p in family_problems(tee, fams, COLL["allowed"], ["Vêtements"]) if "jamais" in p.message]
    assert [p for p in family_problems(new.__class__("", label="Tee2", keywords=["tee"], kind="other", shopify_type="X"),
                                       fams, [], []) if "jamais" in p.message]


def test_brands_view_and_save():
    rows = brands_from_docs(RULES, COLL)
    assert [(r.name, r.collections, r.detected, r.key) for r in rows] == [
        ("Santa Cruz", ["Santa Cruz"], True, "santa cruz"), ("Vans", [], True, ""), ("Adidas", ["Textile"], False, "Adidas")]
    rows[1].collections = ["Skate"]
    rows.append(BrandRow("Polar", ["Skate", "Textile"]))
    rows[0].name = "Santa Cruz Skateboards"
    rules, coll = docs_from_brands(rows, RULES, COLL)
    assert rules["brands"] == ["Santa Cruz Skateboards", "Vans", "Polar"]
    assert coll["by_brand"] == {"Santa Cruz Skateboards": "Santa Cruz", "Adidas": ["Textile"], "Vans": "Skate",
                                "Polar": ["Skate", "Textile"]}
    problems = brand_problems([BrandRow("A"), BrandRow("a"), BrandRow("", ["X"]), BrandRow("B", ["Nope"]),
                               BrandRow("C", detected=False)], ["X"])
    assert [p.level for p in problems] == [ERROR, ERROR, ERROR, WARNING]


def test_collection_list_rename_and_delete_follow_references():
    coll, problems = apply_collection_list([("Textile", "Vêtements"), ("Santa Cruz", ""), ("Skate", "Skate"), ("", "A, B")], COLL)
    assert coll["allowed"] == ["Vêtements", "Skate", "A, B"]
    assert coll["by_type_key"] == {"tee": "Vêtements", "hoodie": ["Vêtements", "Skate"], "fantome": "Vêtements", "vide": ""}
    assert coll["by_brand"] == {"Adidas": "Vêtements"}  # Santa Cruz supprimée : la marque n'a plus de collection
    assert [p.level for p in problems] == [WARNING]  # virgule
    _, problems = apply_collection_list([("", "X"), ("", "X")], COLL)
    assert problems[0].level == ERROR
    usage = collection_usage(RULES, COLL)
    assert usage["Textile"] == ["famille T-Shirt", "famille Hoodie", "famille fantome", "marque Adidas"]


def test_chart_usage_and_rename():
    formats = {"formats": [{"name": "Vans", "size_chart": "vêtements"}, {"name": "Autre"}]}
    sizes = {"charts": [{"chart": "Vêtements", "system": "US", "from": "S", "to": "S"}, {"chart": "Chaussures", "system": "US", "from": "9", "to": "42"}]}
    assert chart_usage(RULES, formats) == {"vêtements": ["famille Hoodie", "modèle Vans"]}
    s2, r2, f2, errors = rename_chart("Vêtements", "Textile", sizes, RULES, formats)
    assert not errors and [r["chart"] for r in s2["charts"]] == ["Textile", "Chaussures"]
    assert r2["product_types"][0]["size_chart"] == "Textile" and f2["formats"][0]["size_chart"] == "Textile"
    assert rename_chart("Vêtements", "chaussures", sizes, RULES, formats)[3]  # nom déjà pris
    assert sizes["charts"][0]["chart"] == "Vêtements"  # originaux intacts


def test_misc_helpers():
    assert word_list_conflicts(["Black", "Red"], ["black"]) == ["Black"]
    assert templates_using_family({"formats": [{"name": "Vans", "default_type": "shoes"}, {"name": "X"}]}) == {"shoes": ["Vans"]}


def test_try_designation_uses_the_same_rules_as_invoices():
    rules = {**RULES, "brands": ["Santa Cruz"], "colors": ["Black"]}
    r = try_designation("Santa Cruz Screaming Hand Tee Black M", rules, MAPPING, COLL)
    assert (r.family, r.vendor, r.title, r.variant) == ("T-Shirt", "Santa Cruz", "Santa Cruz - T-Shirt - Screaming Hand - Black", "Taille = M")
    assert r.shopify_type == "T-Shirt" and r.tags == "nouveautés, Textile, Santa Cruz, Black"
    assert not any(w.startswith("Prix") for w in r.warnings)
    assert try_designation("Chose inconnue", rules, MAPPING, COLL).family == ""
