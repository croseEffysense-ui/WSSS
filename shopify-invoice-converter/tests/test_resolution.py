"""Plus aucune impasse : chaque contrôle bloquant propose une action ; le forçage est réservé aux contrôles de lecture,
justifié par écrit et tracé dans le modèle (option forced_checks, aussi dans le Google Sheet)."""
from converter.analysis import METHOD_TEMPLATE, Analysis, Candidate
from converter.formats import formats_from_doc
from converter.models import LineItem
from converter.quality import (
    ACTION_FORCE, ACTION_NOT_ARTICLE, ACTION_SUPPLIER, ACTION_UNITS, Check, STATUS_BLOCKING, forced_entry, not_article_label,
    quality_report,
)
from converter.storage import doc_to_sheets, sheets_to_doc

OWN = ["FR71419568217"]


def _analysis(units_text: str) -> Analysis:
    items = [LineItem(sku="AB-1", description="Tee", qty=2, unit_price_gross=10.0, unit_price_net=10.0, total=20.0)]
    c = Candidate("t", METHOD_TEMPLATE, items)
    return Analysis(text=f"FR30983268830\n{units_text}", candidates=[c], chosen=c)


def test_every_blocking_check_has_an_action_and_only_reading_checks_can_be_forced():
    report = quality_report(_analysis("Total units: 2222"), match="FR30983268830", name="VPM", own=OWN)
    units = report.get("units")
    assert units.status == STATUS_BLOCKING and units.actions[0] == ACTION_UNITS and ACTION_FORCE in units.actions
    assert report.can_force
    own_vat = quality_report(_analysis("Total units: 2"), match="FR71419568217", name="VPM", own=OWN)
    vat = own_vat.get("vat")
    assert vat.status == STATUS_BLOCKING and vat.actions == (ACTION_SUPPLIER,) and not own_vat.can_force  # TVA : jamais forcée
    assert "numéro de TVA Wall Street retrouvé" in vat.detail
    for c in report.blocking + own_vat.blocking:
        assert c.actions  # aucune impasse


def test_declared_units_corrected_by_hand():
    report = quality_report(_analysis("Total units: 2222"), declared_units=2)
    assert report.get("units").status == "ok" and "corrigé à la main" in report.get("units").detail


def test_not_article_label_never_hides_real_articles():
    articles = ["F11000400 1 PM - Black - M07 1 54.00 54.00"]
    assert not_article_label("IBAN: FR76 1680 7004 1738 0783 5421 157", articles) == "IBAN:"
    # « 1 PM - Black » figure dans les articles : on écarte la ligne exacte, pas tous les « PM Black »
    assert not_article_label("F11000 1 PM - Black 13 702.00", articles) == "F11000 1 PM - Black 13 702.00"


def test_forced_entry_is_traced_and_survives_the_google_sheet():
    entry = forced_entry(Check("units", "Unités", STATUS_BLOCKING, "50 lues, 52 annoncées"),
                         "2 paires annulées à la main ; facture non corrigée", "Marie", "2026-11-30")
    assert entry.startswith("Unités (50 lues, 52 annoncées) — 2 paires annulées") and ";" not in entry
    doc = {"formats": [{"name": "VPM", "table": {"sku": "SKU", "qty": "Qty"}, "forced_checks": [entry]}]}
    _, templates, problems = formats_from_doc(sheets_to_doc("supplier_formats.json", doc_to_sheets("supplier_formats.json", doc)))
    assert not problems and templates["VPM"]["forced_checks"] == [entry]
    assert ACTION_NOT_ARTICLE in Check("orphans", "Lignes oubliées", STATUS_BLOCKING).actions
