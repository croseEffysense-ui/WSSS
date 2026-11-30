"""Identifiants du fournisseur dans le texte d'une facture : TVA espacée ou coupée, SIREN, domaines, les nôtres exclus."""
from converter.identifiers import (
    KIND_DOMAIN, KIND_SIREN, KIND_VAT, find_identifiers, fr_vat_from_siren, fr_vat_key, is_own, luhn_ok, siren_of,
    supplier_identifiers, valid_vat,
)

OWN = ["FR71419568217", "wallstreetskateshop.com"]


def _values(text, kind=None, own=OWN):
    return [i.value for i in find_identifiers(text, own) if kind is None or i.kind == kind]


def test_fr_vat_key_and_validation():
    assert fr_vat_key("403419393") == "55" and fr_vat_from_siren("403419393") == "FR55403419393"
    assert valid_vat("FR55403419393") and not valid_vat("FR00403419393")  # clé fausse
    assert valid_vat("GB137554850") and valid_vat("DE160705175") and not valid_vat("DE12345")
    assert luhn_ok("403419393") and not luhn_ok("403419394")
    assert siren_of("FR55403419393") == "403419393" and siren_of("40341939300034") == "403419393" and siren_of("abc") is None


def test_vat_compact_spaced_and_never_an_iban():
    text = (
        "VAT Reg. No.: GB137 5548 50\n"
        "VAT Number: FR71 419 568 217\n"
        "TVA: FR78353238520 RCS PARIS 353238520\n"
        "IBAN: FR76 3000 4008 2800 0117 3356 476 BIC: BNPAFRPP\n"
        "LES 123456789 PIECES\n"
    )
    vats = _values(text, KIND_VAT)
    assert vats == ["GB137554850", "FR71419568217", "FR78353238520"]  # ni l'IBAN, ni « ES 123456789 » dans un mot


def test_vat_split_on_two_lines_is_rebuilt_from_siren():
    text = "TVA Intracommunautaire : FR 55\nN°SIREN : 40341939300034\n"
    found = find_identifiers(text, OWN)
    vat = next(i for i in found if i.kind == KIND_VAT)
    assert vat.value == "FR55403419393" and vat.derived and "SIREN" in vat.context
    assert [i.value for i in found if i.kind == KIND_SIREN] == ["403419393"]


def test_siren_already_covered_by_vat_is_not_rebuilt_twice():
    found = find_identifiers("TVA: FR78353238520 SIRET 353 238 520 00772", OWN)
    assert [i.value for i in found if i.kind == KIND_VAT] == ["FR78353238520"]


def test_own_identifiers_are_flagged_by_vat_siren_and_domain():
    text = (
        "Nº TVA: FR71419568217\nSIREN: 419568217\nEmail: info@WALLSTREETSKATESHOP.COM\n"
        "contact@shop.wallstreetskateshop.com\nNº TVA: FR58085480069\nwww.adidas.fr\n"
    )
    found = {i.value: i.own for i in find_identifiers(text, OWN)}
    assert found == {"FR71419568217": True, "419568217": True, "wallstreetskateshop.com": True,
                     "shop.wallstreetskateshop.com": True, "FR58085480069": False, "adidas.fr": False}
    assert is_own("FR71 419 568 217", OWN) and not is_own("FR58085480069", OWN)


def test_supplier_identifiers_exclude_ours_and_list_vat_first():
    text = "Email: sales@shiner.co.uk\nVAT Reg. No.: GB137 5548 50\nNo. TVA FR71419568217\n"
    found = supplier_identifiers(text, OWN)
    assert [(i.kind, i.value) for i in found] == [(KIND_VAT, "GB137554850"), (KIND_DOMAIN, "shiner.co.uk")]


def test_context_is_the_pdf_line():
    found = find_identifiers("  TVA:   FR21524038817   Tel: 04 78 39 38 40 ", OWN)
    assert found[0].context == "TVA: FR21524038817 Tel: 04 78 39 38 40"
