"""Bout en bout : facture VPM V2 (proforma 3 pages, faux gras, articles regroupés par modèle, pointures US « M07 »).

Rejouée sans le PDF depuis tests/fixtures/vpm_v2_anonymise.json (mots après dédoublonnage du faux gras ; ni IBAN, ni
adresse, ni téléphone). Les tests sur le vrai PDF (versions v1 / v2 du modèle) sont ignorés si le dossier manque."""
from pathlib import Path

import pytest

from converter.config import load_json
from converter.diagnostic_bundle import load_pages_fixture
from converter.normalizer import normalize_item
from converter.quality import fees, quality_report
from converter.sizes import charts_from_doc, suggest_size_pattern
from converter.table_parser import pages_text
from converter.template_builder import evaluate, propose_template
from test_real_invoices import INVOICES

FIXTURE = Path(__file__).parent / "fixtures" / "vpm_v2_anonymise.json"
OWN = ["FR71419568217", "wallstreetskateshop.com"]
VAT = "FR30983268830"
MAPPING = {"sku": "SKU", "description": "Description", "qty": "Qty", "unit_price_gross": "Price", "total": "Total"}
OPTIONS = {"size_pattern": "letter_code"}
FAMILIES = {"F11000", "F11008", "F11302", "F13000", "F12200"}


@pytest.fixture(scope="module")
def invoice():
    pages = load_pages_fixture(FIXTURE)
    return pages, pages_text(pages)


def test_v2_reads_52_units_and_2820_euros_without_family_rows(invoice):
    pages, text = invoice
    ev = evaluate(pages, text, MAPPING, OPTIONS, match=VAT)
    items = ev.items
    assert len(items) == 40 and sum(i.qty for i in items) == 52
    assert not FAMILIES & {i.sku for i in items} and all(len(i.sku) == 9 for i in items)  # aucune ligne de famille
    assert [g["sku"] for g in ev.analysis.table_trace.groups] == sorted(FAMILIES, key=["F11000", "F11008", "F11302", "F13000", "F12200"].index)
    assert all(g["bold"] for g in ev.analysis.table_trace.groups)
    lines_total = round(sum(i.total for i in items), 2)
    assert lines_total == 2695.00 and [f.amount for f in fees(ev.analysis)] == [125.0]
    assert ev.total is not None and ev.total.value == 2820.00 and ev.total.label == "Subtotal (EUR)"
    report = quality_report(ev.analysis, printed_total=ev.total.value, match=VAT, name="VPM", own=OWN)
    assert report.can_save, report.text()
    assert report.get("units").detail == "52 lues, 52 annoncées" and report.get("orphans").status == "ok"


def test_v2_descriptions_sizes_and_info_lines(invoice):
    pages, text = invoice
    ev = evaluate(pages, text, MAPPING, OPTIONS, match=VAT)
    items = ev.items
    assert all(i.size for i in items) and not any(i.warnings for i in items)
    first = items[0]
    assert (first.sku, first.size, first.description) == ("F11000400", "7", "1 PM - Black - Leather Suede - Black / Natural Black")
    mid = next(i for i in items if i.sku == "F13000420")  # désignation sur 2 lignes, recollée ; « HS Code » exclu
    assert (mid.size, mid.description) == ("8.5", "1PM MID - Black - Leather Suede / Canvas - Black / Natural Black")
    assert not any("HS Code" in i.description or "Country" in i.description for i in items)


def test_v2_us_sizes_are_converted_to_french_sizes(invoice):
    pages, text = invoice
    items = evaluate(pages, text, MAPPING, OPTIONS, match=VAT).items
    rules, charts = load_json("product_rules.json"), charts_from_doc(load_json("size_conversions.json"))
    converted = {}
    for i in items:
        p = normalize_item(i, rules, load_json("product_type_mapping.json"), load_json("collections.json"), 2.0, 20.0,
                           "US", "Chaussures", charts, default_type="shoes")
        converted[i.size] = p.option1_value
        assert "M0" not in p.title and "M1" not in p.title
        assert not any(w.startswith("Taille") for w in p.warnings), p.warnings
    assert converted["7"] == "39" and converted["8.5"] == "41" and converted["12"] == "46"


def test_v2_proposal_needs_no_manual_fix(invoice):
    pages, text = invoice
    proposal = propose_template(pages, text, OWN)
    assert proposal.mapping == MAPPING and proposal.match == VAT
    assert "item_layout" not in proposal.options  # plus de « article sur plusieurs lignes » proposé à tort
    assert proposal.evaluation.total is not None and proposal.evaluation.total.value == 2820.00
    assert suggest_size_pattern([i.description for i in proposal.items]) == "letter_code"


# ----------------------------- Vrai PDF : versions v1 et v2 du modèle VPM -----------------------------
@pytest.mark.skipif(not INVOICES.is_dir(), reason="dossier des factures fournisseurs absent")
def test_each_vpm_invoice_is_read_by_its_own_version():
    from converter.analysis import AUTO, analyze
    from converter.config import load_formats
    from converter.formats import formats_from_doc, upsert_template
    from converter.storage import DOC_FORMATS

    v1, v2 = INVOICES / "VPM V1.pdf", INVOICES / "Village PM V2.pdf"
    if not (v1.exists() and v2.exists()):
        pytest.skip("factures VPM absentes")
    profiles, templates, _ = load_formats()
    if not any(t.get("supplier") == "VPM" and t["table"] == MAPPING for t in templates.values()):
        # version 2 pas encore enregistrée : ajoutée en mémoire, comme le fera l'assistant (« nouvelle version »)
        doc = upsert_template(load_json(DOC_FORMATS), "VPM", MAPPING, VAT, options=OPTIONS, version=max(
            (t["version"] for t in templates.values() if t.get("supplier") == "VPM"), default=1) + 1)
        profiles, templates, problems = formats_from_doc(doc)
        assert not [p for p in problems if "VPM" in p]
    versions = tuple(k for k, t in templates.items() if t.get("supplier") == "VPM")
    old = analyze(v1.read_bytes(), "VPM", profiles, templates, versions)
    new = analyze(v2.read_bytes(), "VPM", profiles, templates, versions)
    assert templates[old.chosen.name]["table"] != MAPPING and (len(old.items), sum(i.qty for i in old.items)) == (45, 50)
    assert templates[new.chosen.name]["table"] == MAPPING and (len(new.items), sum(i.qty for i in new.items)) == (40, 52)
    # et en détection automatique, chaque facture est reconnue par une version de VPM (même n° de TVA)
    for pdf, units in ((v1, 50), (v2, 52)):
        a = analyze(pdf.read_bytes(), AUTO, profiles, templates)
        assert templates[a.chosen.name]["supplier"] == "VPM" and sum(i.qty for i in a.items) == units
