"""Factures dont chaque article tient sur plusieurs lignes (ex. Obey) : en-tête anglais sur 2 lignes, référence sur une
ligne, tailles sur la suivante (« XXS XS S M L » ou « O/S »), quantités et prix en dessous, prix public « MSRP: ».
Cas synthétique, puis cas réel anonymisé (tests/fixtures/obey_anonymise.json, rejoué sans le PDF)."""
from pathlib import Path

from converter.diagnostic_bundle import load_pages_fixture
from converter.identifiers import find_identifiers
from converter.quality import quality_report
from converter.table_parser import ParseOptions, find_header, pages_text, parse_pages, size_row
from converter.template_builder import propose_template
from aides import L

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "obey_anonymise.json"
OWN = ["FR71419568217", "wallstreetskateshop.com"]

HEADER = [
    L(1, 308, ("STYLE", 31), ("DESCRIPTION", 232), ("TOTAL", 457), ("UNIT", 504), ("EXTENDED", 547)),
    L(1, 316.7, ("NUMBER", 29), ("CLR", 84), ("SIZE SHIPPED", 232), ("SHIPPED", 457), ("PRICE", 504), ("AMOUNT", 547)),
]
HOOD = [
    L(1, 334, ("111640029", 21), ("DUBL", 85), ("OBEY DRACO ZIP HOOD", 114)),
    L(1, 347, ("XXS", 121), ("XS", 144), ("S", 167), ("M", 186), ("L", 205), ("XL", 219)),
    L(1, 355.5, ("_", 67), ("1", 168), ("2", 186), ("2", 205), ("5", 485), ("40,00", 512), ("200,00", 547)),
    L(1, 367.6, ("MSRP:", 431), ("100,00", 507)),
    L(1, 377, ("Content: 80% COTTON C/O: CHINA", 114)),
]
SOCKS = [
    L(1, 400, ("100260093", 21), ("WHBK", 85), ("COOPER SOCKS", 114)),
    L(1, 412, ("O/S", 121)),
    L(1, 420.3, ("_", 67), ("3", 130), ("3", 485), ("6,40", 517), ("19,20", 552)),
    L(1, 432, ("MSRP:", 431), ("16,00", 512)),
]
MAPPING = {"sku": "STYLE NUMBER + CLR", "description": "DESCRIPTION SIZE SHIPPED", "qty": "TOTAL SHIPPED",
           "unit_price_gross": "UNIT PRICE", "total": "EXTENDED AMOUNT"}


def test_two_line_english_header_is_recognized():
    start, end, columns = find_header([*HEADER, *HOOD])
    assert (start, end) == (0, 2)
    assert {c.label: c.field for c in columns if c.field} == {
        "STYLE NUMBER": "sku", "DESCRIPTION SIZE SHIPPED": "description", "TOTAL SHIPPED": "qty",
        "UNIT PRICE": "unit_price_gross", "EXTENDED AMOUNT": "total"}


def test_stacked_items_with_size_grid_and_msrp():
    page = [*HEADER, *HOOD, *SOCKS]
    assert parse_pages([page], MAPPING)[0] == []  # sans l'option : référence et quantités jamais sur la même ligne
    items, _ = parse_pages([page], MAPPING, ParseOptions(item_layout="stacked", size_layout="grid"))
    assert [(i.sku, i.size, i.qty, i.unit_price_net, i.total, i.public_price) for i in items] == [
        ("111640029-DUBL", "S", 1, 40.0, 40.0, 100.0), ("111640029-DUBL", "M", 2, 40.0, 80.0, 100.0),
        ("111640029-DUBL", "L", 2, 40.0, 80.0, 100.0),
        ("100260093-WHBK", "", 3, 6.4, 19.2, 16.0),  # taille unique « O/S » : pas de variante
    ]
    # la désignation s'arrête à la ligne des quantités : ni « MSRP », ni la composition
    assert items[0].description == "OBEY DRACO ZIP HOOD" and items[-1].description == "COOPER SOCKS"
    assert all(not i.warnings for i in items)


def test_size_row_and_ambiguous_size():
    assert size_row(L(1, 1, ("XXS", 10), ("XS", 30), ("3XL", 50))) and size_row(L(1, 1, ("O/S", 10)))
    assert not size_row(L(1, 1, ("_", 10), ("3", 30), ("6,40", 50)))
    belt = [L(1, 400, ("100050041", 21), ("BLK", 85), ("BELT", 114)), L(1, 412, ("S/ML/XL", 140)),
            L(1, 420, ("_", 67), ("2", 168), ("2", 485), ("26,00", 512), ("52,00", 552))]
    item = parse_pages([[*HEADER, *belt]], MAPPING, ParseOptions(item_layout="stacked", size_layout="grid"))[0][0]
    assert item.size == "S/ML/XL" and item.warnings == ["Taille ambiguë « S/ML/XL » : vérifiez-la"]


def test_iban_is_never_a_vat_number():
    text = "IBAN: BE19 0018 1502 6412 BIC: GEBABEBB\nOBEY DUTCH VAT ID: NL850812203B01\nBE19 0018 1502 6412"
    assert [i.value for i in find_identifiers(text) if i.kind == "TVA"] == ["NL850812203B01"]


def test_anonymized_obey_invoice_is_proposed_and_read_completely():
    pages = load_pages_fixture(FIXTURE)
    proposal = propose_template(pages, pages_text(pages), OWN)
    # CLR = code couleur (un mot par ligne) : proposée en Couleur, la désignation alignée juste à sa droite ne s'y mêle pas
    assert proposal.mapping == {"sku": "STYLE NUMBER", "color": "CLR", "description": "DESCRIPTION SIZE SHIPPED",
                                "qty": "TOTAL SHIPPED", "unit_price_gross": "UNIT PRICE", "total": "EXTENDED AMOUNT"}
    assert proposal.options["item_layout"] == "stacked" and proposal.options["size_layout"] == "grid"
    assert proposal.options["single_word"] == ["CLR"]
    items = proposal.items
    assert len(items) == 19 and sum(i.qty for i in items) == 37 and round(sum(i.total for i in items), 2) == 782.40
    assert len({(i.sku, i.color, i.size) for i in items}) == 19  # deux coloris du même style restent distincts
    assert sum(1 for i in items if i.public_price) == 19  # « MSRP: » lu sur chaque article
    r = quality_report(proposal.analysis, printed_total=782.40, name="Obey", own=OWN)
    assert r.can_save, r.text()
    assert r.get("printed").status == "warning"  # « S/ML/XL » : à vérifier, sans bloquer l'enregistrement
