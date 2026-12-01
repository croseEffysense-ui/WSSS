"""Non-régression sur les VRAIES factures fournisseurs (dossier « Factures fournisseurs »).

Chaque facture doit être lue sans alerte, avec le bon nombre d'unités et un total égal à celui imprimé sur la facture.
Ces tests sont ignorés si le dossier n'existe pas (ex. intégration continue) ; variable INVOICES_DIR pour un autre dossier.
Indépendants de la configuration métier : ils ne contrôlent que l'extraction.
"""
import pytest

from converter.analysis import AUTO, analyze
from stockage.config import load_formats

from aides import EXPECTED, INVOICES, skip_until_model_reads, supplier_of


@pytest.fixture(scope="module")
def formats():
    profiles, templates, _ = load_formats()
    return profiles, templates


@pytest.mark.skipif(not INVOICES.is_dir(), reason="dossier des factures fournisseurs absent")
@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_invoice_is_read_correctly(name, formats):
    pdf = INVOICES / f"{name}.pdf"
    if not pdf.exists():
        pytest.skip(f"{pdf.name} absent")
    lines, units, total, tol, fmt = EXPECTED[name]
    a = analyze(pdf.read_bytes(), AUTO, *formats)
    skip_until_model_reads(name, a, formats[1])
    assert not a.error, a.error
    assert len(a.items) == lines and sum(i.qty for i in a.items) == units
    assert [i for i in a.items if i.warnings] == [], [(i.sku, i.warnings) for i in a.items if i.warnings][:3]
    assert abs(sum(i.total for i in a.items) - total) <= tol
    templates = formats[1]
    # reconnue par l'identifiant (TVA), pas par simple lecture des tableaux
    assert supplier_of(a.chosen.name, templates) == fmt and a.chosen.supplier_match
    # et aucun modèle d'un AUTRE fournisseur ne doit se croire reconnu (les versions du même fournisseur, si)
    assert {supplier_of(c.name, templates) for c in a.candidates if c.supplier_match} == {fmt}
    declared = a.declared_units
    assert declared is None or declared == units  # le total d'unités imprimé, s'il existe, doit concorder
