"""Largeur de planche : dimension « largeur X longueur » lue dans la désignation (facture type V7), arrondie sans fausser
une largeur réelle, préremplie dans la colonne Taille de l'étape 2 (familles de variante « deck » seulement).
Uniquement des désignations synthétiques : aucun PDF ni donnée réelle."""
import pytest

from converter.models import LineItem
from converter.normalizer import board_widths, deck_width, normalize_item
from converter.sizes import board_dimension, board_width_ok
from converter.table_parser import parse_pages
from aides import L

DECK = "SANTA CRUZ DECK OPUS COLOR 7-PLY BIRCH 8.125 X 31.7"
CRUISER = "SANTA CRUZ COMPLETE CRUISER RAINBOW TIE DYE 8.79 X 29.05"
TYPES = [
    {"keywords": ["complete skateboard", "skateboard complet", "complete", "+cruiser"], "type_key": "complete",
     "kind": "deck", "label": "Complete"},
    {"keywords": ["deck", "board", "planche"], "type_key": "deck", "kind": "deck", "label": "Board"},
    {"keywords": ["wheels", "wheel"], "type_key": "wheels", "kind": "wheel", "label": "Wheels"},
    {"keywords": ["trucks", "truck"], "type_key": "trucks", "kind": "other", "label": "Trucks"},
    {"keywords": ["jean", "jeans"], "type_key": "pants", "kind": "apparel", "label": "Pants"},
]
RULES = {"brands": ["Santa Cruz", "Independent"], "colors": [], "product_types": TYPES, "sized_numeric_kinds": ["apparel"]}
MAPPING = {"complete": "Skateboard Complet", "deck": "Board", "wheels": "Roues", "trucks": "Trucks", "pants": "Pantalon"}


def norm(description, size="", rules=RULES):
    return normalize_item(LineItem(sku="X", description=description, qty=1, size=size), rules, MAPPING, {}, 2.4, 20.0)


@pytest.mark.parametrize("text, width, length", [
    ("8.125 X 31.7", "8.125", "31.7"),
    ("8.79x29.05", "8.79", "29.05"),
    ('8.25" x 32"', "8.25", "32"),
    ("8.5 X 32.1", "8.5", "32.1"),
    ("8,25 × 32", "8.25", "32"),  # virgule décimale, signe ×
    ("31.7 X 8.125", "8.125", "31.7"),  # ordre inversé
    ("Longboard 10x42", "10", "42"),
    ("Mini Cruiser 6 x 22", "6", "22"),
    (DECK, "8.125", "31.7"),
    (CRUISER, "8.79", "29.05"),
])
def test_board_dimension_is_read(text, width, length):
    assert board_dimension(text)[:2] == (width, length)


def test_board_dimension_is_removed_from_the_text():
    assert board_dimension(DECK) == ("8.125", "31.7", "SANTA CRUZ DECK OPUS COLOR 7-PLY BIRCH", None)


@pytest.mark.parametrize("text", [
    "OJ WHEELS (JEU DE 4) 60MM SUPER JUICE NEON ORANGE 78A",  # roues
    "INDEPENDENT TRUCK POLISHED 149",  # trucks
    "SANTA CRUZ DECK OPUS COLOR 7-PLY BIRCH",  # « 7-PLY »
    "Jean Loose 32x34",  # tour de taille x longueur de jambe
    "Tee 2 X 10 pack",
    "Lot 3 x 8.25",
    "BLACK NUBUCK Taille: 5 5.5 6 6.5 7 8 8.5 9.5 10",  # pointures
    "Deck Logo 8.25",  # largeur seule : pas une dimension (lue autrement pour les planches)
    "Prix 29.05 Qté 2",
])
def test_board_dimension_ignores_other_numbers(text):
    assert board_dimension(text) == ("", "", text, None)


def test_two_dimensions_are_ambiguous_nothing_is_chosen():
    width, _, rest, problem = board_dimension("Pack 8.25x32 8.5x32")
    assert width == "" and rest == "Pack 8.25x32 8.5x32" and problem.startswith("Dimension de planche ambiguë")


@pytest.mark.parametrize("raw, expected", [
    ("8.0", "8"), ("8.125", "8.125"), ("8,125", "8.125"), ("8.25", "8.25"), ("8.375", "8.375"), ("8.5", "8.5"),
    ("8.13", "8.125"), ("8.38", "8.375"), ("8.63", "8.625"), ("8.88", "8.875"),  # 1/8 imprimé arrondi
    ("8.79", "8.79"), ("8.06", "8.06"), ("9.56", "9.56"),  # largeurs réelles : gardées
])
def test_deck_width_rounds_only_printed_eighths(raw, expected):
    assert deck_width(raw) == expected


def test_board_width_ok():
    assert board_width_ok("8.25") and board_width_ok("8,79") and board_width_ok('8.25"') and board_width_ok("10")
    assert not any(board_width_ok(v) for v in ("", "M", "149", "60mm", "42"))


# ----------------------------- Les deux lignes V7 -----------------------------
def test_v7_deck_line():
    p = norm(DECK)
    assert (p.title, p.product_type, p.option1_name, p.option1_value) == (
        "Santa Cruz Board - Opus Color 7-Ply Birch", "Board", "Largeur", "8.125")
    assert p.weight_g == 1000 and not any("Largeur" in w or "Dimension" in w for w in p.warnings)


def test_v7_cruiser_line_in_a_deck_family():
    p = norm(CRUISER)
    assert (p.title, p.product_type, p.option1_name, p.option1_value) == (
        "Santa Cruz Complete - Cruiser Rainbow Tie Dye", "Skateboard Complet", "Largeur", "8.79")  # pas arrondi à 8.75
    assert not any("Largeur" in w or "Dimension" in w for w in p.warnings)


def test_family_not_set_to_deck_is_left_untouched():
    """Famille « complete » de variante « other » : rien n'est fait (ni option, ni dimension retirée, ni alerte)."""
    rules = {**RULES, "product_types": [{**TYPES[0], "kind": "other"}, *TYPES[1:]]}
    p = norm(CRUISER, rules=rules)
    assert p.title == "Santa Cruz - Complete - Cruiser Rainbow Tie Dye 8.79 X 29.05"
    assert (p.option1_name, p.option1_value) == ("", "")
    assert not any("Largeur" in w or "Dimension" in w for w in p.warnings)
    assert board_widths([LineItem(sku="X", description=CRUISER)], rules)[0].size == ""


def test_width_typed_at_step_2_wins_and_reaches_the_csv():
    p = norm(DECK, size="8.25")
    assert (p.option1_value, p.title) == ("8.25", "Santa Cruz Board - Opus Color 7-Ply Birch")
    ambiguous = norm("Santa Cruz Deck Pack 8.25x32 8.5x32")
    assert ambiguous.option1_value == "" and any(w.startswith("Dimension de planche ambiguë") for w in ambiguous.warnings)
    fixed = norm("Santa Cruz Deck Pack 8.25x32 8.5x32", size="8.5")  # largeur saisie : l'alerte disparaît
    assert fixed.option1_value == "8.5" and not any("Dimension" in w for w in fixed.warnings)


def test_size_that_is_not_a_width_is_reported():
    p = norm(DECK, size="M")
    assert p.option1_value == "8.125" and any(w.startswith("Taille « M » ignorée") for w in p.warnings)


def test_missing_width_alert_says_what_to_do():
    p = norm("Santa Cruz Deck Opus Color")
    assert p.option1_value == ""  # jamais inventée
    alert = next(w for w in p.warnings if w.startswith("Largeur de planche non trouvée"))
    assert "colonne Taille à l'étape 2" in alert and "option Largeur" in alert


# ----------------------------- Étape 2 : colonne Taille préremplie -----------------------------
def test_step_2_size_is_prefilled_for_deck_families_only():
    items = [LineItem(sku=s, description=d) for s, d in (
        ("1", DECK), ("2", CRUISER), ("3", "OJ WHEELS 60MM SUPER JUICE 78A"), ("4", "INDEPENDENT TRUCK POLISHED 149"),
        ("5", "Santa Cruz Jean Loose 32x34"), ("6", "Santa Cruz Deck Opus Color"))]
    items.append(LineItem(sku="7", description=DECK, size="8.5"))  # taille déjà lue ou saisie : gardée
    out = board_widths(items, RULES)
    assert [i.size for i in out] == ["8.125", "8.79", "", "", "", "", "8.5"]
    assert out[0].description == DECK  # désignation laissée telle quelle (longueur visible)
    assert items[0].size == ""  # lignes copiées : l'analyse n'est pas modifiée


def test_default_type_of_the_template_is_used():
    item = LineItem(sku="1", description="SANTA CRUZ OPUS 8.25 X 32")  # aucun mot-clé : type par défaut du modèle
    assert board_widths([item], RULES)[0].size == ""
    assert board_widths([item], RULES, default_type="deck")[0].size == "8.25"


def test_dimension_split_over_two_pdf_lines_is_glued_back():
    """« … BIRCH 8.125 X » / « 31.7 » : la suite de la désignation est recollée, la dimension reste lisible."""
    page = [
        L(1, 50, ("Réf.", 20), ("Désignation", 120), ("Qté", 400), ("Prix", 450), ("Total", 510)),
        L(1, 80, ("SCDK0825", 20), ("SANTA CRUZ DECK OPUS COLOR 7-PLY BIRCH 8.125 X", 120), ("2", 400), ("27.20", 450),
          ("54.40", 510)),
        L(1, 89, ("31.7", 120)),
    ]
    item = parse_pages([page])[0][0]
    assert item.description == DECK
    assert board_widths([item], RULES)[0].size == "8.125"
