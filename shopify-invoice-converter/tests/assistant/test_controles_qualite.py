"""Contrôles de qualité avant enregistrement d'un modèle : totaux imprimés, frais, contrôles graves / avertissements (informatifs, jamais bloquants).
Analyses synthétiques (sans PDF), puis les vraies factures du dossier « Factures fournisseurs » si présent."""
import pytest

from converter.analysis import AUTO, analyze
from converter.models import LineItem
from converter.quality import (
    KIND_HT, KIND_OTHER, KIND_TAX, KIND_TTC, STATUS_SERIOUS, STATUS_OK, STATUS_WARNING, PrintedTotal, best_total,
    column_doubts, fees, printed_totals, quality_report, reading_doubts,
)
from converter.table_parser import ROLE_IGNORED, ROLE_ITEM, ROLE_OUTSIDE, LineTrace

from aides import EXPECTED, INVOICES, skip_until_model_reads, _analysis, _item

OWN = ["FR71419568217", "wallstreetskateshop.com"]


def _status(report, key):
    return report.get(key).status


# ----------------------------- Totaux imprimés -----------------------------
def test_printed_totals_kinds_units_and_ambiguous_thousands():
    text = (
        "Sous-total avant remise 350,35\nMontant total HT 322,34\nMontant total TVA ( 20,00 %) 64,47\n"
        "Montant total TTC 386,81\nTotal units: 50\nTotal EUR: 13 430,34\n"
        "Remaining balance: €2,838.00 Subtotal (EUR): €2,838.00\n"
        "montants quelconques dus au Client par le Fournisseur au titre du contrat cadre 1218\n"
    )
    found = [(t.label, t.value, t.kind) for t in printed_totals(text)]
    assert ("Montant total HT", 322.34, KIND_HT) in found and ("Montant total TTC", 386.81, KIND_TTC) in found
    assert ("Montant total TVA (", 64.47, KIND_TAX) in found
    assert ("Total EUR", 430.34, KIND_OTHER) in found and ("Total EUR", 13430.34, KIND_OTHER) in found  # ambigu : les deux
    assert ("Subtotal (EUR)", 2838.0, KIND_HT) in found
    assert not any("units" in label.lower() for label, _, _ in found)  # total d'unités : pas un montant
    assert not any(v == 1218 for _, v, _ in found)  # phrase des conditions générales


def test_best_total_prefers_ht_then_last_printed():
    totals = [PrintedTotal("Sous-total après remise", 322.34, KIND_HT, ""), PrintedTotal("Montant total HT", 322.34, KIND_HT, ""),
              PrintedTotal("Total TTC", 322.34, KIND_TTC, "")]
    assert best_total(totals, 322.35).label == "Montant total HT"  # écart d'arrondi de 1 centime toléré
    assert best_total(totals, 400.0) is None


def test_fees_from_dropped_lines_and_from_ignored_table_lines():
    lines = [LineTrace(3, 700, "SKU: F2200 1 59.00 59.00", ROLE_ITEM), LineTrace(3, 738, "Shipment", ROLE_IGNORED),
             LineTrace(3, 743, "1 120.00 120.00", ROLE_IGNORED), LineTrace(3, 748, "SKU: SHP", ROLE_IGNORED)]
    dropped = [LineItem(sku="DEL-1", description="Delivery Charge", qty=1, unit_price_net=5.0, total=5.0)]
    a = _analysis([_item("F2200", 1, 59.0)], lines=lines, dropped=dropped)
    assert [(f.label, f.amount) for f in fees(a)] == [("Delivery Charge", 5.0), ("Shipment", 120.0)]


# ----------------------------- Contrôles -----------------------------
def test_clean_invoice_has_no_serious_check():
    items = [_item("AB-1", 2, 10.0), _item("AB-2", 1, 5.5)]
    a = _analysis(items, text="FR58085480069\nTotal units: 3")
    r = quality_report(a, printed_total=25.5, match="FR58085480069", name="Nouveau", own=OWN, templates={})
    assert r.reads_well and r.can_save, r.text()
    assert _status(r, "total") == _status(r, "units") == _status(r, "vat") == STATUS_OK


def test_total_mismatch_is_serious_and_missing_total_only_warns():
    a = _analysis([_item("AB-1", 2, 10.0)])
    assert _status(quality_report(a, printed_total=21.0, match="FR58085480069", name="N"), "total") == STATUS_SERIOUS
    assert _status(quality_report(a, printed_total=20.02, match="FR58085480069", name="N"), "total") == STATUS_OK
    r = quality_report(a, match="FR58085480069", name="N")
    assert _status(r, "total") == STATUS_WARNING and "impossible" in r.get("total").detail


def test_fees_count_in_total_check():
    lines = [LineTrace(1, 100, "AB-1", ROLE_ITEM), LineTrace(1, 120, "Frais de port 15,00", ROLE_IGNORED)]
    a = _analysis([_item("AB-1", 2, 10.0)], lines=lines)
    r = quality_report(a, printed_total=35.0, match="FR58085480069", name="N")
    assert _status(r, "total") == STATUS_OK and "15.00 € de frais" in r.get("total").detail


def test_units_mismatch_is_serious():
    a = _analysis([_item("AB-1", 2, 10.0)], text="FR58085480069 Total units: 3")
    assert _status(quality_report(a, match="FR58085480069", name="N"), "units") == STATUS_SERIOUS


def test_clean_ratio_thresholds():
    ok = [_item(f"AB-{n}", 1, 1.0) for n in range(19)]
    one = quality_report(_analysis([*ok, _item("AB-X", 1, 1.0, warnings=["!"])]), name="N")
    two = quality_report(_analysis([*ok[:18], _item("AB-X", 1, 1.0, warnings=["!"]), _item("AB-Y", 1, 1.0, warnings=["!"])]), name="N")
    assert _status(one, "clean") == STATUS_WARNING  # 19/20 = 95 % : avertissement
    assert _status(two, "clean") == STATUS_SERIOUS  # 18/20 = 90 % : grave


def test_arithmetic_and_quantities():
    bad = [_item(f"AB-{n}", 2, 10.0, total=25.0) for n in range(3)]
    assert _status(quality_report(_analysis(bad), name="N"), "arithmetic") == STATUS_SERIOUS
    zero = quality_report(_analysis([_item("AB-1", 0, 10.0, total=0.0)]), name="N")
    assert _status(zero, "qty") == STATUS_SERIOUS


def test_orphan_article_line_and_unread_page_block():
    lines = [LineTrace(1, 100, "AB-1 Tee 2 10,00 20,00", ROLE_ITEM),
             LineTrace(1, 120, "CD-2002 Hoodie 1 30,00 30,00", ROLE_IGNORED, "isolée par des blancs, sans article collé"),
             LineTrace(2, 100, "EF-3003 Cap 1 15,00 15,00", ROLE_OUTSIDE),
             LineTrace(3, 100, "AB-4 Tee 1 10,00 10,00", ROLE_ITEM)]
    r = quality_report(_analysis([_item("AB-1", 2, 10.0), _item("AB-4", 1, 10.0)], lines=lines, pages=3), name="N")
    assert _status(r, "orphans") == STATUS_SERIOUS and "CD-2002" in r.get("orphans").detail
    assert _status(r, "pages") == STATUS_SERIOUS and "page(s) 2" in r.get("pages").detail


def test_information_lines_and_prose_are_not_orphans():
    lines = [LineTrace(1, 100, "AB-1 Tee 2 10,00 20,00", ROLE_ITEM),
             LineTrace(1, 110, "HS Code: 640299 Origine CN 12", ROLE_IGNORED, "ligne d'information (n° commande, douane, origine, page…)"),
             LineTrace(1, 120, "Frais de port SHP-01 1 120,00", ROLE_IGNORED, "isolée")]
    r = quality_report(_analysis([_item("AB-1", 2, 10.0)], lines=lines), name="N")
    assert _status(r, "orphans") == STATUS_OK


def test_vat_checks():
    a = _analysis([_item("AB-1")], text="TVA FR58085480069 client FR71419568217")
    tpl = {"Adidas": {"match": "FR58085480069"}}
    assert _status(quality_report(a, match="FR71419568217", name="N", own=OWN), "vat") == STATUS_SERIOUS  # le nôtre
    assert _status(quality_report(a, match="FR30983268830", name="N", own=OWN), "vat") == STATUS_SERIOUS  # absent du PDF
    assert _status(quality_report(a, match="FR58085480069", name="N", own=OWN, templates=tpl), "vat") == STATUS_SERIOUS  # déjà pris
    assert _status(quality_report(a, match="FR58085480069", name="Adidas", own=OWN, templates=tpl, replacing=True), "vat") == STATUS_OK
    assert _status(quality_report(a, match="", name="N"), "vat") == STATUS_WARNING


def test_name_checks():
    a = _analysis([_item("AB-1")])
    tpl = {"Adidas": {"match": "X"}}
    assert _status(quality_report(a, name=" "), "name") == STATUS_SERIOUS
    assert _status(quality_report(a, name="adidas", templates=tpl), "name") == STATUS_SERIOUS
    assert _status(quality_report(a, name="adidas", templates=tpl, replacing=True), "name") == STATUS_OK


def test_empty_analysis_is_serious_but_can_be_saved():
    r = quality_report(_analysis([]), name="N")
    assert not r.reads_well and r.can_save and _status(r, "items") == STATUS_SERIOUS


# ----------------------------- Écran d'analyse : doutes sur la lecture -----------------------------
def test_reading_doubts_only_reading_checks_and_ignore_old_forced_checks():
    clean = _analysis([_item("AB-1", 2, 10.0)], text="Total units: 2")
    assert reading_doubts(clean) == []  # ni total HT ni n° de TVA ni nom : propres à l'enregistrement
    wrong = _analysis([_item("AB-1", 2, 10.0)], text="Total units: 3")
    assert [c.key for c in reading_doubts(wrong)] == ["units"]
    forced = {"forced_checks": ["Unités (2 lues, 3 annoncées) — facture fausse — par Marie, le 2026-11-30"]}
    assert [c.key for c in reading_doubts(wrong, forced)] == ["units"]  # ancien forçage : signalé comme les autres
    assert reading_doubts(_analysis([])) == []  # aucun article : cas de l'erreur, pas d'un doute


# ----------------------------- Colonnes Référence / Couleur qui avalent leur voisine -----------------------------
def _cells(label, *values):
    return [{label: v} for v in values]


def test_column_doubts_signals():
    colour = {"color": "CLR"}
    # Obey avant la correction : le 1er mot (code) se répète, la suite (début de désignation) change à chaque ligne
    before = _cells("CLR", "PCBL MMPYBM UI", "KTN ULHHT", "UWG TOZC AHB", "UWG ZBJFULZ", "VZIJ TOZC GTEYB")
    assert "le 1er mot se répète (UWG)" in column_doubts(before, colour)["CLR"]
    # quelques lignes à plusieurs mots parmi des codes d'un mot
    assert "plusieurs mots sur 1 ligne(s) (« RD TEE »)" in column_doubts(_cells("CLR", "BLK", "NAVY", "WHT", "RD TEE"), colour)["CLR"]
    # Couleur : toutes différentes et aucune reconnue
    odd = _cells("CLR", "QXZ", "PLV", "MRT")
    assert "aucune reconnue" in column_doubts(odd, colour, ["Black", "Navy"])["CLR"]
    assert column_doubts(_cells("CLR", "Black", "Navy", "MRT"), colour, ["Black", "Navy"]) == {}
    # une référence différente à chaque ligne est normale ; codes d'un mot, couleurs répétées : rien à signaler
    assert column_doubts(_cells("Code", "A1", "A2", "A3"), {"sku": "Code"}) == {}
    assert column_doubts(_cells("CLR", "PCBL", "KTN", "UWG", "UWG"), colour, []) == {}
    # référence sur plusieurs colonnes : chaque morceau est contrôlé ; sans modèle : rien
    assert set(column_doubts(before, {"sku": "STYLE NUMBER + CLR"})) == {"CLR"}
    assert column_doubts(before, None) == {}


def test_overflow_check_is_a_warning_only_when_something_is_wrong():
    a = _analysis([_item("A1"), _item("A2"), _item("A3")])
    a.chosen.trace.cells = _cells("CLR", "PCBL MMPYBM UI", "KTN ULHHT", "KTN WMTGDK")
    r = quality_report(a, mapping={"sku": "SKU", "color": "CLR"})
    check = r.get("column_overflow-CLR")
    assert check.status == STATUS_WARNING and "cochez « Un seul mot »" in check.detail and check not in r.serious
    a.chosen.trace.cells = _cells("CLR", "PCBL", "KTN", "KTN")
    assert not [c for c in quality_report(a, mapping={"sku": "SKU", "color": "CLR"}).checks if c.key.startswith("column_overflow")]


# ----------------------------- Vraies factures -----------------------------


@pytest.mark.skipif(not INVOICES.is_dir(), reason="dossier des factures fournisseurs absent")
@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_real_invoice_passes_quality_with_its_model(name):
    from stockage.config import load_formats, own_identifiers
    from converter.identifiers import squash, supplier_identifiers
    from converter.quality import line_total

    pdf = INVOICES / f"{name}.pdf"
    if not pdf.exists():
        pytest.skip(f"{pdf.name} absent")
    profiles, templates = load_formats()[:2]
    fmt = EXPECTED[name][-1]
    a = analyze(pdf.read_bytes(), AUTO, profiles, templates)
    skip_until_model_reads(name, a, templates)
    own = own_identifiers()
    # le n° de TVA du modèle est proposé, et jamais le nôtre
    proposed = [squash(i.value) for i in supplier_identifiers(a.text, own)]
    assert squash(templates[fmt]["match"]) in proposed
    assert not any(squash(o) in proposed for o in own)
    # le total imprimé est retrouvé (frais compris) et aucun contrôle n'est grave
    expected = sum(line_total(i) for i in a.items) + sum(f.amount for f in fees(a))
    total = best_total(printed_totals(a.text), expected)
    assert total is not None
    r = quality_report(a, printed_total=total.value, match=templates[fmt]["match"], name=fmt, own=own,
                       templates=templates, replacing=True)
    assert r.reads_well, r.text()
