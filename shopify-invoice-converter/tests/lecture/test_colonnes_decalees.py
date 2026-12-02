"""Colonnes dont le texte n'est pas sous son en-tête : la frontière entre deux colonnes de texte est lue sur les données
(débuts de mots alignés), ou imposée par l'option « un seul mot » du modèle. Cas réel anonymisé (Obey : code couleur sous
« CLR », désignations alignées à x≈114, loin à gauche de leur en-tête à x≈232), puis cas synthétiques génériques."""
from pathlib import Path

from converter.diagnostic_bundle import load_pages_fixture
from converter.formats import validate_options
from converter.table_parser import NUMERIC_FIELDS, ParseOptions, find_header, learn_zones, pages_text, parse_pages
from converter.template_builder import propose_template
from aides import L

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "obey_anonymise.json"
OWN = ["FR71419568217", "wallstreetskateshop.com"]
STACKED = ParseOptions(item_layout="stacked", size_layout="grid")
# modèle Obey tel qu'enregistré par l'utilisateur : CLR = Couleur
OBEY_COLOR = {"sku": "STYLE NUMBER", "color": "CLR", "description": "DESCRIPTION SIZE SHIPPED", "qty": "TOTAL SHIPPED",
              "unit_price_gross": "UNIT PRICE", "total": "EXTENDED AMOUNT"}
# même facture lue avec CLR recollé à la référence : désignations et quantités servent de référence (jamais touchées)
OBEY_SKU = {**{k: v for k, v in OBEY_COLOR.items() if k != "color"}, "sku": "STYLE NUMBER + CLR"}


def _first(items, sku):
    return next(i for i in items if i.sku == sku)


# ----------------------------- Obey (fixture anonymisée) -----------------------------
def test_obey_colour_column_keeps_a_single_code_and_the_full_description():
    pages = load_pages_fixture(FIXTURE)
    items, trace = parse_pages(pages, OBEY_COLOR, STACKED)
    # avant : « PCBL MMPYBM UI » / « EOZZS QPNES / PDCAP » (la couleur avalait le début de la désignation)
    assert (_first(items, "100260093").color, _first(items, "100260093").description) == ("PCBL", "MMPYBM UI EOZZS QPNES / PDCAP")
    assert (_first(items, "100030125").color, _first(items, "100030125").description) == ("KTN", "ULHHT WMTGDK DYEMKCQ CBXB")
    assert (_first(items, "111640029").color, _first(items, "111640029").description) == ("VZIJ", "TOZC GTEYB AUX EXAV ASWGM PDCAP ZOFV")
    assert all(len(i.color.split()) == 1 for i in items)
    assert trace.frontiers == ["« CLR » s'arrête à x≈114, « DESCRIPTION SIZE SHIPPED » commence là (début des textes aligné)"]


def test_obey_sizes_quantities_and_descriptions_unchanged():
    pages = load_pages_fixture(FIXTURE)
    by_colour, _ = parse_pages(pages, OBEY_COLOR, STACKED)
    by_sku, _ = parse_pages(pages, OBEY_SKU, STACKED)
    # la référence « STYLE + CLR » n'a jamais été touchée par le bug : elle sert d'étalon
    assert [(f"{i.sku}-{i.color}", i.description, i.size, i.qty, i.unit_price_net, i.total, i.public_price) for i in by_colour] \
        == [(i.sku, i.description, i.size, i.qty, i.unit_price_net, i.total, i.public_price) for i in by_sku]
    assert len(by_colour) == 19 and sum(i.qty for i in by_colour) == 37 and round(sum(i.total for i in by_colour), 2) == 782.40


def test_obey_single_word_option_reads_an_invoice_with_one_article():
    page3 = load_pages_fixture(FIXTURE)[2:]  # dernière page : un seul article, rien à aligner
    items, trace = parse_pages(page3, OBEY_COLOR, STACKED)
    assert items[0].color == "ADI TOZC IAFGDZ" and not trace.frontiers  # sans l'option : comportement d'avant
    items, trace = parse_pages(page3, OBEY_COLOR, ParseOptions(item_layout="stacked", size_layout="grid", single_word=("CLR",)))
    assert (items[0].color, items[0].description) == ("ADI", "TOZC IAFGDZ EXAV POASW HHBEZVI")
    assert "un seul mot par ligne" in trace.frontiers[0]


def test_obey_proposal_is_consistent():
    pages = load_pages_fixture(FIXTURE)
    proposal = propose_template(pages, pages_text(pages), OWN)
    assert proposal.mapping == OBEY_COLOR and proposal.options["single_word"] == ["CLR"]
    examples = {c.label: c.examples for c in proposal.columns}  # écran 3 : découpés comme à la lecture
    assert examples["CLR"] == ("PCBL", "KTN", "VZIJ")
    assert examples["DESCRIPTION SIZE SHIPPED"][0] == "MMPYBM UI EOZZS QPNES / PDCAP"
    # le modèle proposé relu tel quel donne la même chose
    again, _ = parse_pages(pages, proposal.mapping, ParseOptions.from_template(proposal.options))
    assert [(i.sku, i.color, i.description, i.size, i.qty) for i in again] == \
        [(i.sku, i.color, i.description, i.size, i.qty) for i in proposal.items]
    assert any("Un seul mot" in f for f in proposal.features)


# ----------------------------- Cas synthétiques génériques -----------------------------
HEADER = L(1, 100, ("Code", 20), ("Coloris", 80), ("Désignation", 250), ("Qté", 400), ("Prix", 450), ("Total", 500))
MAPPING = {"sku": "Code", "color": "Coloris", "description": "Désignation", "qty": "Qté", "unit_price_net": "Prix", "total": "Total"}


def _row(top, sku, code, desc):
    # le code couleur sous « Coloris » ; la désignation commence à x=120, sous la zone de « Coloris » (mi-distance : 182)
    return L(1, top, (sku, 20), (code, 82), (desc, 120), ("2", 405), ("10,00", 450), ("20,00", 500))


ROWS = [_row(120, "A1001", "BLK", "Tee shirt logo"), _row(132, "A1002", "NAVY", "Hoodie zip logo"),
        _row(144, "A1003", "RD", "Cap logo"), _row(156, "A1004", "WHTE", "Sock pack")]


def test_text_shifted_under_the_previous_header_is_given_back():
    items, trace = parse_pages([[HEADER, *ROWS]], MAPPING)
    assert [(i.color, i.description) for i in items] == [
        ("BLK", "Tee shirt logo"), ("NAVY", "Hoodie zip logo"), ("RD", "Cap logo"), ("WHTE", "Sock pack")]
    assert [i.qty for i in items] == [2, 2, 2, 2] and all(not i.warnings for i in items)
    assert len(trace.frontiers) == 1 and trace.frontiers[0].startswith("« Coloris » s'arrête à x≈120")


def test_numeric_columns_never_move():
    _, _, columns = find_header([HEADER, *ROWS], MAPPING)
    before = {c.label: (c.lo, c.hi) for c in columns if c.field in NUMERIC_FIELDS}
    learn_zones(columns, ROWS)
    assert {c.label: (c.lo, c.hi) for c in columns if c.field in NUMERIC_FIELDS} == before


def test_ambiguous_or_too_few_lines_keep_the_previous_reading():
    # codes de même longueur (« 001 », « 002 ») : rien ne distingue deux colonnes d'une seule -> lecture d'avant
    fixed = [_row(120 + 12 * n, f"A100{n}", f"00{n}", "Tee shirt logo") for n in range(1, 5)]
    items, trace = parse_pages([[HEADER, *fixed]], MAPPING)
    assert not trace.frontiers and items[0].color == "001 Tee shirt logo"
    # 2 articles seulement : pas assez de lignes pour lire une frontière
    items, trace = parse_pages([[HEADER, *ROWS[:2]]], MAPPING)
    assert not trace.frontiers and items[0].color == "BLK Tee shirt logo"
    # l'option « un seul mot » du modèle règle les deux cas
    for rows in (fixed, ROWS[:2]):
        items, _ = parse_pages([[HEADER, *rows]], MAPPING, ParseOptions(single_word=("coloris",)))
        assert all(len(i.color.split()) == 1 for i in items) and items[0].description == "Tee shirt logo"


def test_single_word_option_is_validated_and_optional():
    assert ParseOptions.from_template({}).single_word == ()  # modèles existants : comportement inchangé
    assert ParseOptions.from_template({"single_word": ["CLR"]}).single_word == ("CLR",)
    entry = {"name": "Obey", "table": OBEY_COLOR, "single_word": "CLR"}  # « ; » dans le Google Sheet
    assert validate_options(entry) == []
    assert validate_options({**entry, "single_word": "COLOR"}) == ["colonne d'un seul mot « COLOR » : ce n'est pas un en-tête du modèle"]
