"""Lecture « colonnes de fin de ligne » (références AAA-BBB-1234 et nombres en fin de bloc)."""
from converter.formats import profiles_from_doc
from converter.pdf_parser import parse_text

from aides import BL, PROFILES, SAMPLE


def test_parse_blocks_and_barcode():
    items = parse_text(SAMPLE, BL)
    assert [i.sku for i in items] == ["DGK-TEE-0012", "DGK-TEE-0013", "DGK-WAL-0001", "SPI-WHE-0100"]
    assert items[0].barcode == "3760123456789"
    assert items[0].qty == 3 and items[0].unit_price_net == 10.0 and items[0].public_price == 29.9
    assert items[1].qty == 3  # numbers on next line
    assert not items[0].warnings


def test_poc_simple_profile():
    items = parse_text("SCA-TEE-12915\nSkate Tee\n2 10.87 21.74\n", PROFILES["Facture simple (Qté, PU HT, Total)"])
    assert items[0].qty == 2 and items[0].total == 21.74


def test_best_tail_profile_is_chosen():
    # détection automatique parmi les formats « colonnes de fin de ligne » (analysis.best_candidate)
    from converter.analysis import METHOD_TAIL, Candidate, best_candidate

    def best(text):
        return best_candidate([Candidate(n, METHOD_TAIL, parse_text(text, cols), columns=cols) for n, cols in PROFILES.items()])
    chosen = best(SAMPLE)
    assert chosen.name.startswith("BL complet") and len(chosen.items) == 4
    chosen = best("AB-CD-1 Tee 5 10,00\nAB-CD-2 Cap 3 12,00\n")
    assert chosen.name.startswith("Bon de commande") and chosen.items[0].qty == 5


def test_new_supplier_format_is_used_for_parsing():
    from converter.formats import profiles_from_doc
    profiles, _ = profiles_from_doc({"formats": [{"name": "Fournisseur X", "columns": ["qty", "public_price", "unit_price_net"]}]})
    item = parse_text("AB-CD-1 Tee 2 39,90 15,00\n", profiles["Fournisseur X"])[0]
    assert item.qty == 2 and item.public_price == 39.9 and item.unit_price_net == 15.0
