"""Règles de lecture génériques : lignes d'information répétées (« HS Code: »), désignation qui déborde sous une colonne
chiffrée, fin du tableau (titre de pied de facture, ligne de frais) et lignes qui ne sont jamais des articles (IBAN)."""
from converter.analysis import METHOD_TEMPLATE, Analysis, Candidate
from converter.quality import _article_like, quality_report, table_end
from converter.table_parser import ROLE_FOOTER, ROLE_IGNORED, LineTrace, ROLE_ITEM, parse_pages
from test_table_parser import L

MAPPING = {"sku": "SKU", "description": "Description", "qty": "Qty", "unit_price_gross": "Price", "total": "Total"}
HEADER = L(1, 100, ("SKU", 40), ("Description", 120), ("Qty", 260), ("Price", 400), ("Total", 470))


def article(top, sku, desc, qty="1", price="10.00", total="10.00"):
    return L(1, top, (sku, 40), (desc, 120), (qty, 320), (price, 400), (total, 470))


def test_repeated_info_lines_are_neither_items_nor_description():
    page = [HEADER]
    for n, top in enumerate((120, 150, 180)):
        page += [article(top, f"AB-10{n}", "Hoodie Black"), L(1, top + 11, ("Composition: 80% cotton 20% polyester", 120))]
    items, trace = parse_pages([page], MAPPING)
    assert [i.description for i in items] == ["Hoodie Black"] * 3
    infos = [lt for lt in trace.lines if lt.text.startswith("Composition")]
    assert all(lt.role == ROLE_IGNORED and lt.detail.startswith("ligne d'information") for lt in infos)


def test_info_line_seen_once_still_continues_the_description():
    page = [HEADER, article(120, "AB-100", "Hoodie Black"), L(1, 131, ("Edition: limited", 120))]
    items, _ = parse_pages([page], MAPPING)
    assert items[0].description == "Hoodie Black Edition: limited"


def test_description_overflowing_under_the_qty_header_stays_whole():
    page = [HEADER, article(120, "F11000400", "Leather Suede - Black / Natural Black")]
    items, trace = parse_pages([page], MAPPING)
    assert items[0].description == "Leather Suede - Black / Natural Black" and items[0].qty == 1
    assert trace.cells[0]["Qty"] == "1"  # le texte qui déborde n'est jamais affiché sous la colonne Qté


def test_footer_title_ends_the_table_and_iban_is_never_an_orphan():
    page = [HEADER, article(120, "AB-100", "Hoodie Black"),
            L(1, 160, ("PAYMENT INFORMATION", 40)),
            L(1, 180, ("IBAN: FR76 1680 7004 1738 0783 5421 157", 40))]
    items, trace = parse_pages([page], MAPPING)
    assert len(items) == 1
    assert next(lt for lt in trace.lines if lt.text == "PAYMENT INFORMATION").role == ROLE_FOOTER
    c = Candidate("t", METHOD_TEMPLATE, items, trace)
    report = quality_report(Analysis(text="", pages=[page], candidates=[c], chosen=c))
    assert report.get("orphans").status == "ok"


def test_article_like_rejects_bank_and_contact_lines():
    assert not _article_like("IBAN: FR76 1680 7004 1738 0783 5421 157")
    assert not _article_like("FR76 1680 7004 1738 0783 5421 157")
    assert not _article_like("Phone: +33 7 69 90 50 99 AB12 3")
    assert _article_like("CD-2002 Hoodie 1 30,00 30,00")


def test_lines_after_the_last_fee_line_are_after_the_table():
    lines = [LineTrace(1, 100, "AB-1 Tee 1 10,00", ROLE_ITEM), LineTrace(1, 110, "CD-2 Tee 1 10,00", ROLE_IGNORED),
             LineTrace(1, 120, "SHP Shipment 1 125.00 125.00", ROLE_IGNORED), LineTrace(1, 130, "BIC: AB12 1", ROLE_IGNORED)]
    assert table_end(lines) == 3  # la ligne oubliée CD-2 reste DANS le tableau ; après les frais, non
