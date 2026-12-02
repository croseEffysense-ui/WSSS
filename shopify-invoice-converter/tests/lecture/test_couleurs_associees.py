"""Couleurs regroupées : variantes d'écriture (Gray, Gris -> Grey), étiquette couleur dans les Tags, colonne Couleur,
ancien format, aller-retour Google Sheet, vue Couleurs (conflits, proposition de regroupement)."""
import pandas as pd

from converter.models import LineItem
from converter.normalizer import (
    color_aliases, color_reads, color_tag, merged_colors, normalize_item, product_tags, unknown_colors,
)
from converter.quality import _column_checks
from converter.shopify_builder import build_dataframe
from stockage.config import config_health, template_columns
from stockage.fiches_config import (
    ERROR, TAG_AS_COLOR, WARNING, ColorRow, color_hints, color_problems, color_rows_from_rules, color_status, rules_from_color_rows,
    suggest_color_groups, try_designation,
)
from stockage.sources import (
    DEFAULT_COLOR_LABELS, DOC_RULES, T_COLORS, T_SETTINGS, _legacy_doc_to_sheets, docs_to_sheets, sheets_to_doc,
)
from stockage.tables_config import validate_color_rows

# règles minimales et figées (indépendantes de config/, que l'utilisateur modifie)
OLD = {
    "brands": ["Santa Cruz"],
    "colors": ["Black", "Grey", "Gray", "Gris", "Heather Grey"],
    "product_types": [{"keywords": ["tee"], "type_key": "tee", "kind": "apparel", "label": "T-Shirt"}],
    "title_ignore": [],
}
# mêmes couleurs, regroupées : Gray et Gris s'écrivent Grey ; Heather Grey garde son nom, étiquette Gris
RULES = {
    **OLD,
    "colors": ["Black", "Grey", "Heather Grey"],
    "color_variants": {"Grey": ["Gray", "Gris"], "Black": ["Noir"]},
    "color_tags": {"Grey": "Gris", "Heather Grey": "Gris", "Black": "Noir"},
}
MAPPING = {"tee": "T-Shirt"}
COLL = {"allowed": ["T-Shirts", "Gris"], "by_type_key": {"tee": ["T-Shirts"]}, "by_brand": {}}


def _p(description, rules=RULES, color="", coll=COLL):
    return normalize_item(LineItem(sku="SC-1", description=description, qty=1, unit_price_net=10, color=color),
                          rules, MAPPING, coll, 2.4, 20)


# ----------------------------- Lecture et titre -----------------------------
def test_une_variante_donne_la_couleur_du_titre():
    p = _p("Santa Cruz Screaming Hand Tee GRAY M")
    assert p.title == "Santa Cruz - T-Shirt - Screaming Hand - Grey"
    assert (p.color, p.color_read) == ("Grey", "Gray")
    assert _p("Santa Cruz Screaming Hand Tee Noir M").title.endswith("- Black")
    # expression plus longue : « Heather Grey » l'emporte sur « Grey » (la plus à droite, puis la plus longue)
    assert _p("Santa Cruz Flame Tee Heather Grey M").title == "Santa Cruz - T-Shirt - Flame - Heather Grey"


def test_deux_variantes_donnent_le_meme_produit():
    items = [LineItem(sku="SC-1", description=f"Santa Cruz Screaming Hand Tee {c} {s}", qty=1, unit_price_net=10)
             for c, s in (("Gray", "M"), ("Grey", "L"), ("GRIS", "XL"))]
    products = [normalize_item(i, RULES, MAPPING, COLL, 2.4, 20) for i in items]
    df = build_dataframe(products, template_columns())
    assert set(df["URL handle"]) == {"santa-cruz-t-shirt-screaming-hand-grey"} and list(df["Option1 value"]) == ["M", "L", "XL"]
    assert list(df["Title"]) == ["Santa Cruz - T-Shirt - Screaming Hand - Grey", "", ""]
    # signalé dans l'aperçu (étape 2) : écritures réunies, orthographe de la liste des couleurs
    assert merged_colors(products) == {"Grey": ["Gray", "Grey", "Gris"]}
    # sans regroupement (ancien format) : deux produits, comme avant
    old = {normalize_item(i, OLD, MAPPING, COLL, 2.4, 20).handle for i in items}
    assert len(old) == 3 and merged_colors([normalize_item(i, OLD, MAPPING, COLL, 2.4, 20) for i in items]) == {}


def test_colonne_couleur_passe_par_l_association():
    p = _p("Santa Cruz Screaming Hand Tee Grey M", color="GRAY")
    # écrite comme la couleur du titre, et l'autre écriture du groupe retirée de la désignation (pas de « Grey - Grey »)
    assert p.title == "Santa Cruz - T-Shirt - Screaming Hand - Grey" and p.title.count("Grey") == 1
    assert (p.color, p.color_read) == ("Grey", "GRAY") and not any("absente" in w for w in p.warnings)
    assert unknown_colors(["gris", "GRAY", "Bleu Pétrole"], color_reads(RULES)) == ["Bleu Pétrole"]


def test_couleur_inconnue_propose_de_l_associer():
    p = _p("Santa Cruz Screaming Hand Tee M", color="GRY")
    assert p.title.endswith("- Gry")
    alerte = next(w for w in p.warnings if "absente de la liste des couleurs" in w)
    assert "variante d'une couleur existante" in alerte and "Aussi écrite sur les factures" in alerte
    items = [LineItem(sku="A", description="X", qty=1, color="GRY")]
    check = next(c for c in _column_checks(items, {"color": "Couleur"}, color_reads(RULES)) if c.key == "color_unknown")
    assert "GRY" in check.detail and "variante d'une couleur existante" in check.detail


# ----------------------------- Étiquette couleur (Tags) -----------------------------
def test_etiquette_presente_sans_doublon():
    assert _p("Santa Cruz Screaming Hand Tee Gray M").tags == "nouveautés, T-Shirts, Gris"
    # étiquette déjà présente comme collection (casse ignorée) : pas de doublon
    coll = {**COLL, "by_type_key": {"tee": ["T-Shirts", "Gris"]}}
    assert _p("Santa Cruz Screaming Hand Tee Gray M", coll=coll).tags == "nouveautés, T-Shirts, Gris"
    assert product_tags("tee", "", COLL, "t-shirts")[0] == ["nouveautés", "T-Shirts"]
    # sans étiquette configurée : la couleur du titre ; sans couleur : rien
    assert _p("Santa Cruz Screaming Hand Tee Black M", rules=OLD).tags == "nouveautés, T-Shirts, Black"
    assert _p("Santa Cruz Screaming Hand Tee M").tags == "nouveautés, T-Shirts"


def test_etiquette_virgule_refusee_et_desactivable():
    tags, warnings = product_tags("tee", "", COLL, "Gris, clair")
    assert tags == ["nouveautés", "T-Shirts"] and any("virgule" in w for w in warnings)
    assert color_tag("Grey", {**RULES, "color_tag": False}) == ""
    assert _p("Santa Cruz Screaming Hand Tee Gray M", rules={**RULES, "color_tag": False}).tags == "nouveautés, T-Shirts"


# ----------------------------- Ancien format -----------------------------
def test_ancien_format_chaque_couleur_est_elle_meme():
    assert color_reads(OLD) == OLD["colors"]
    assert color_aliases(OLD) == {c.lower(): c for c in OLD["colors"]}
    assert _p("Santa Cruz Screaming Hand Tee Gray M", rules=OLD).title.endswith("- Gray")
    # ancien onglet « colors » (une colonne) : lu sans variante ni étiquette
    legacy = _legacy_doc_to_sheets(DOC_RULES, OLD)
    assert sheets_to_doc(DOC_RULES, legacy)["colors"] == OLD["colors"]
    assert "color_variants" not in sheets_to_doc(DOC_RULES, legacy)


def test_onglet_couleurs_sans_les_colonnes_facultatives():
    sheets = docs_to_sheets({DOC_RULES: OLD})
    sheets[T_COLORS] = [["Couleur"], *[[c] for c in OLD["colors"]]]  # Sheet d'avant les variantes
    del sheets[T_SETTINGS][-2:]  # ni « Étiquettes couleur » ni « Étiquette couleur dans les Tags »
    doc = sheets_to_doc(DOC_RULES, sheets)
    assert doc["colors"] == OLD["colors"] and not {"color_variants", "color_tags", "color_labels", "color_tag"} & set(doc)


# ----------------------------- Aller-retour Google Sheet -----------------------------
def test_aller_retour_sheet_sans_perte():
    doc = {**sheets_to_doc(DOC_RULES, docs_to_sheets({DOC_RULES: OLD})), **{k: RULES[k] for k in ("colors", "color_variants", "color_tags")},
           "color_labels": ["Gris", "Noir", "Bordeaux"], "color_tag": False}
    sheets = docs_to_sheets({DOC_RULES: doc})
    assert sheets[T_COLORS][0] == ["Couleur", "Aussi écrite sur les factures", "Étiquette boutique"]
    assert sheets[T_COLORS][2] == ["Grey", "Gray ; Gris", "Gris"]
    assert ["Étiquettes couleur", "Gris ; Noir ; Bordeaux"] in sheets[T_SETTINGS]
    assert ["Étiquette couleur dans les Tags", "non"] in sheets[T_SETTINGS]
    assert sheets_to_doc(DOC_RULES, sheets) == doc
    # valeurs par défaut : non écrites dans le document (un JSON d'avant les variantes reste identique)
    defaults = docs_to_sheets({DOC_RULES: OLD})
    assert ["Étiquettes couleur", " ; ".join(DEFAULT_COLOR_LABELS)] in defaults[T_SETTINGS]
    assert not {"color_labels", "color_tag"} & set(sheets_to_doc(DOC_RULES, defaults))


# ----------------------------- Vue Couleurs (fonctions pures) -----------------------------
def test_lignes_de_la_vue_et_decomposition_inverse():
    rows = color_rows_from_rules(RULES)
    assert rows[1] == ColorRow("Grey", ["Gray", "Gris"], "Gris")
    assert rules_from_color_rows(rows, RULES) == RULES
    assert rules_from_color_rows([ColorRow("Black")], RULES) == {**OLD, "colors": ["Black"]}


def test_conflits_orphelines_et_mots_supprimes():
    rows = [ColorRow("Grey", ["Gray"], "Gris"), ColorRow("Gray"), ColorRow("Navy", [], "Bleu nuit"), ColorRow("Red", [], "Rouge, vif")]
    problems = color_problems(rows, DEFAULT_COLOR_LABELS, ["Navy"])
    errors = [p.message for p in problems if p.level == ERROR]
    warnings = [p.message for p in problems if p.level == WARNING]
    assert any("« Gray » est écrit deux fois" in m for m in errors) and any("virgule" in m for m in errors)
    assert any("« Bleu nuit »" in m and "absente des étiquettes proposées" in m for m in warnings)
    assert any("« Navy » est aussi dans les Mots supprimés" in m for m in warnings)
    assert color_status(rows[1], rows, problems) == "⛔ conflit" and color_status(rows[2], rows, problems) == "⚠️ à vérifier"


def test_validation_du_tableau():
    df = pd.DataFrame({"color": ["Grey", "", "Black", None], "variants": ["Gray ; Gris ; grey", "", "Noir", "Blk"],
                       "tag": ["Gris", "", TAG_AS_COLOR, ""]})  # « (couleur du titre) » = pas d'étiquette particulière
    rows, errors = validate_color_rows(df, DEFAULT_COLOR_LABELS, [])
    assert rows == [ColorRow("Grey", ["Gray", "Gris"], "Gris"), ColorRow("Black", ["Noir"], "")]
    assert errors == ["Ligne sans « Couleur dans le titre » (Blk) : complétez-la ou supprimez-la."]
    _, errors = validate_color_rows(pd.DataFrame({"color": ["Grey", "Gray"], "variants": ["Gray", ""], "tag": ["", ""]}),
                                    DEFAULT_COLOR_LABELS, [])
    assert len(errors) == 1 and "deux fois" in errors[0]


def test_proposition_de_regroupement_de_la_liste_actuelle():
    actuelle = ["Black", "White", "Red", "Blue", "Navy", "Green", "Yellow", "Grey", "Gray", "Brown", "Orange", "Purple",
                "Pink", "Beige", "Cream", "Olive", "Noir", "Blanc", "Rouge", "Bleu", "Vert", "Jaune", "Gris", "Marron",
                "Rose", "Violet", "Natural"]
    rows = color_rows_from_rules({"colors": actuelle})
    assert color_hints(rows)["Gray"] == "Grey" and color_hints(rows)["Noir"] == "Black"
    proposed, changes = suggest_color_groups(rows)
    by = {r.color: r for r in proposed}
    assert by["Grey"] == ColorRow("Grey", ["Gray", "Gris"], "Gris") and by["Black"] == ColorRow("Black", ["Noir"], "Noir")
    assert by["Purple"].variants == ["Violet"] and by["Navy"] == ColorRow("Navy", [], "Bleu marine")
    assert by["Olive"].tag == "Kaki" and by["Natural"].tag == "Écru" and len(proposed) == 16
    assert "« Gray » devient une écriture de « Grey »" in changes
    assert not color_problems(proposed, DEFAULT_COLOR_LABELS, [])
    # la proposition ne modifie pas les lignes d'origine (rien n'est enregistré)
    assert rows[7] == ColorRow("Grey") and suggest_color_groups(proposed)[1] == []


def test_essai_et_sante_de_la_configuration():
    r = try_designation("Santa Cruz Screaming Hand Tee GRAY M", RULES, MAPPING, COLL)
    assert (r.color_read, r.color, r.tags) == ("Gray", "Grey", "nouveautés, T-Shirts, Gris")
    sick = {**RULES, "color_variants": {"Grey": ["Black"]}}
    assert any("« Black » est écrit deux fois" in i for i in config_health(sick, MAPPING, COLL))
