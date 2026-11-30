"""Lignes de regroupement (sous-total d'un modèle : référence parente, Qté et Total = sommes du groupe, sans prix
unitaire) et lignes de frais précédées d'un code (« SHP Shipment 1 125.00 125.00 »)."""
from converter.analysis import Analysis, Candidate, METHOD_TEMPLATE
from converter.quality import fee_label, fees, quality_report
from converter.table_parser import ROLE_GROUP, parse_pages
from test_table_parser import L

MAPPING = {"sku": "SKU", "description": "Description", "qty": "Qty", "unit_price_gross": "Price", "total": "Total"}
HEADER = L(1, 100, ("SKU", 40), ("Description", 120), ("Qty", 400), ("Price", 450), ("Total", 510))


def row(top, sku, desc, qty, price, total, page=1):
    cols = [(sku, 40), (desc, 120), (qty, 400)] + ([(price, 450)] if price else []) + [(total, 510)]
    return L(page, top, *cols)


PAGE1 = [
    HEADER,
    row(120, "F11000", "1 PM - Black", "3", None, "162.00"),
    L(1, 131, ("Country of origin: Viet Nam", 120)),
    row(150, "F11000400", "1 PM - Black - M07", "1", "54.00", "54.00"),
    L(1, 161, ("HS Code: 640399", 120)),
    row(180, "F11000410", "1 PM - Black - M08", "2", "54.00", "108.00"),
    L(1, 191, ("HS Code: 640399", 120)),
    row(210, "F12200", "1.30PM - Black", "2", None, "86.00"),
    row(240, "F12200380", "1.30PM - Black - M05.5", "1", "43.00", "43.00"),
]
PAGE2 = [  # le groupe F12200 continue sur la page suivante
    L(2, 40, ("SKU", 40), ("Description", 120), ("Qty", 400), ("Price", 450), ("Total", 510)),
    row(60, "F12200390", "1.30PM - Black - M06.5", "1", "43.00", "43.00", page=2),
    L(2, 90, ("SHP", 40), ("Shipment", 120), ("1", 400), ("125.00", 450), ("125.00", 510)),
    L(2, 120, ("PAYMENT INFORMATION", 40), ("Total units: 5", 400)),
]


def test_group_rows_are_ignored_and_traced():
    items, trace = parse_pages([PAGE1, PAGE2], MAPPING)
    assert [i.sku for i in items] == ["F11000400", "F11000410", "F12200380", "F12200390"]
    assert sum(i.qty for i in items) == 5 and not any(i.warnings for i in items)
    assert [(g["sku"], g["qty"], g["total"], g["children"]) for g in trace.groups] == [("F11000", 3, 162.0, 2), ("F12200", 2, 86.0, 2)]
    roles = {lt.text.split()[0]: (lt.role, lt.detail) for lt in trace.lines}
    assert roles["F11000"][0] == ROLE_GROUP and "sommes vérifiées" in roles["F11000"][1]
    assert len(trace.cells) == len(items)


def test_group_row_with_wrong_sums_stays_an_item_with_a_warning():
    page = [HEADER, row(120, "F11000", "1 PM - Black", "4", None, "162.00"),
            row(150, "F11000400", "1 PM - Black - M07", "1", "54.00", "54.00"),
            row(180, "F11000410", "1 PM - Black - M08", "2", "54.00", "108.00")]
    items, trace = parse_pages([page], MAPPING)
    assert [i.sku for i in items][0] == "F11000" and not trace.groups
    assert items[0].warnings and items[0].warnings[0].startswith("Ligne de regroupement probable")


def test_no_group_without_unit_price_column():
    """Sans colonne de prix unitaire, « pas de PU » ne distingue rien : aucune ligne n'est retirée."""
    mapping = {k: v for k, v in MAPPING.items() if k != "unit_price_gross"}
    items, trace = parse_pages([PAGE1], mapping)
    assert "F11000" in [i.sku for i in items] and not trace.groups


def test_fee_line_with_code_is_counted_in_the_total():
    assert fee_label("SHP Shipment 1 125.00 125.00") == "Shipment"
    assert fee_label("Shipment") == "Shipment" and fee_label("Delivery Charge Non UK") == "Delivery Charge Non UK"
    assert fee_label("F11000400 1 PM - Black 1 54.00") is None and fee_label("SHP Shoes 1 54.00") is None
    items, trace = parse_pages([PAGE1, PAGE2], MAPPING)
    c = Candidate("VPM", METHOD_TEMPLATE, items, trace)
    a = Analysis(text="Total units: 5\nSubtotal (EUR): €373.00", pages=[PAGE1, PAGE2], candidates=[c], chosen=c)
    assert [f.amount for f in fees(a)] == [125.0]
    report = quality_report(a, printed_total=373.0)
    assert report.get("total").status == "ok" and report.get("units").status == "ok"
    assert report.get("groups").status == "ok" and "2 sous-total" in report.get("groups").detail
