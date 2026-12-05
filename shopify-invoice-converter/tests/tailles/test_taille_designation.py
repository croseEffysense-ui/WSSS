"""Taille écrite dans la désignation (option `size_pattern` d'un modèle, choisie à l'écran 4 « Tailles »)."""
from converter.formats import formats_from_doc, template_options, validate_options
from converter.sizes import charts_from_doc, preview_sizes, size_from_text, suggest_size_pattern
from stockage.sources import doc_to_sheets, sheets_to_doc
from converter.table_parser import ParseOptions, parse_pages
from aides import L

VPM = "1 PM - Black - Leather Suede - M08.5 - Black / Natural Black"
CHARTS = charts_from_doc({"charts": [{"chart": "Chaussures", "system": "US", "from": "7", "to": "39"},
                                     {"chart": "Chaussures", "system": "US", "from": "8,5", "to": "41"}]})


def test_size_from_text_patterns():
    assert size_from_text(VPM, "letter_code") == ("8.5", "1 PM - Black - Leather Suede - Black / Natural Black", None)
    assert size_from_text("1PM MID - Black - M07 - Cream", "letter_code") == ("7", "1PM MID - Black - Cream", None)
    assert size_from_text("1.30PM - Black - Canvas", "letter_code") == ("", "1.30PM - Black - Canvas", None)  # « PM » : pas une taille
    assert size_from_text("Sneaker Low US 9.5 White", "us_mark") == ("9.5", "Sneaker Low White", None)
    assert size_from_text("Slide 42 EU", "eu_mark")[0] == "42" and size_from_text("Slide EU 42", "eu_mark")[0] == "42"
    assert size_from_text("Tee Black Size: XL", "size_label") == ("XL", "Tee Black", None)
    assert size_from_text("Hoodie Logo - Black - XL", "last_segment") == ("XL", "Hoodie Logo - Black", None)
    size, name, problem = size_from_text("Pack M07 M08", "letter_code")
    assert size == "" and name == "Pack M07 M08" and problem.startswith("Taille ambiguë")  # rien n'est deviné
    assert size_from_text(VPM, "") == ("", VPM, None)


def test_suggest_and_preview():
    descs = [VPM, "1PM - Cream - M07 - Cream / Cream", "1PM - Purple - M06.5 - Purple", "Shipment"]
    assert suggest_size_pattern(descs[:3]) == "letter_code"
    assert suggest_size_pattern(["Tee Black", "Hoodie Grey"]) == ""
    rows = preview_sizes(descs[:2], "letter_code", "US", "Chaussures", CHARTS)
    assert [(r["Taille lue"], r["Taille FR"]) for r in rows] == [("8.5", "41"), ("7", "39")]


def test_size_pattern_option_is_read_from_the_description():
    mapping = {"sku": "SKU", "description": "Description", "qty": "Qty", "unit_price_gross": "Price", "total": "Total"}
    page = [L(1, 100, ("SKU", 40), ("Description", 120), ("Qty", 400), ("Price", 450), ("Total", 510)),
            L(1, 120, ("F11000420", 40), (VPM, 120), ("2", 400), ("54.00", 450), ("108.00", 510))]
    item = parse_pages([page], mapping, ParseOptions(size_pattern="letter_code"))[0][0]
    assert (item.size, item.description, item.qty) == ("8.5", "1 PM - Black - Leather Suede - Black / Natural Black", 2)
    unchanged = parse_pages([page], mapping)[0][0]  # sans l'option : lecture d'avant, taille non lue
    assert unchanged.size == "" and unchanged.description == VPM


def test_size_pattern_schema_and_google_sheet_round_trip():
    entry = {"name": "VPM", "table": {"sku": "SKU", "qty": "Qty"}, "match": "FR30983268830", "size_pattern": "Letter_Code"}
    assert template_options(entry)["size_pattern"] == "letter_code" and not validate_options(entry)
    assert validate_options({**entry, "size_pattern": "zz"})
    doc = {"formats": [entry]}
    back = sheets_to_doc("supplier_formats.json", doc_to_sheets("supplier_formats.json", doc))
    _, templates, problems = formats_from_doc(back)
    assert not problems and templates["VPM"]["size_pattern"] == "letter_code"


def test_board_pattern_reads_the_width_of_a_deck_or_complete():
    # V7 : « SANTA CRUZ COMPLETE 7.50 X 28.25 SEQUENCE HAND MICRO » -> largeur 7.50, dimension retirée du nom
    assert size_from_text("SANTA CRUZ COMPLETE 7.50 X 28.25 SEQUENCE HAND MICRO", "board") == (
        "7.50", "SANTA CRUZ COMPLETE SEQUENCE HAND MICRO", None)
    assert size_from_text("SANTA CRUZ COMPLETE 7.75 X 30.00 SCREAMING HAND", "board")[0] == "7.75"
    assert size_from_text("Deck 31.7 X 8.125 Logo", "board")[:2] == ("8.125", "Deck Logo")  # ordre inversé
    assert size_from_text("JEAN 32X34", "board") == ("", "JEAN 32X34", None)  # pas une planche : rien n'est lu
    size, name, problem = size_from_text("DECK 8.25 X 32 / 8.5 X 32", "board")
    assert size == "" and "ambiguë" in problem  # deux dimensions : rien n'est deviné
    # choix explicite seulement : jamais proposé automatiquement (les PDF déjà enregistrés ne changent pas)
    assert suggest_size_pattern(["SANTA CRUZ COMPLETE 7.50 X 28.25 A", "SANTA CRUZ COMPLETE 7.75 X 30.00 B"]) == ""
    assert validate_options({"size_pattern": "board"}) == []
