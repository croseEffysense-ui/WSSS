"""Plus aucun blocage : les contrôles informent et proposent des conseils pour améliorer la lecture ; seuls les prérequis
techniques (nom vide, nom d'un autre fournisseur sans nouvelle version / correction) empêchent l'enregistrement.
L'ancien forçage a disparu ; les modèles qui ont encore l'option forced_checks se chargent et passent le Google Sheet."""
import converter.quality as quality
from converter.analysis import METHOD_TEMPLATE, Analysis, Candidate
from converter.formats import formats_from_doc
from converter.models import LineItem
from converter.quality import (
    ACTION_NOT_ARTICLE, ACTION_SUPPLIER, ACTION_UNITS, Check, STATUS_SERIOUS, not_article_label, quality_report,
    saved_match,
)
from stockage.sources import doc_to_sheets, sheets_to_doc

OWN = ["FR71419568217"]


def _analysis(units_text: str, items=None) -> Analysis:
    if items is None:
        items = [LineItem(sku="AB-1", description="Tee", qty=2, unit_price_gross=10.0, unit_price_net=10.0, total=20.0)]
    c = Candidate("t", METHOD_TEMPLATE, items)
    return Analysis(text=f"FR30983268830\n{units_text}", candidates=[c], chosen=c)


def test_every_serious_check_has_an_action_and_none_forces():
    report = quality_report(_analysis("Total units: 2222"), match="FR30983268830", name="VPM", own=OWN)
    units = report.get("units")
    assert units.status == STATUS_SERIOUS and units.actions[0] == ACTION_UNITS and "force" not in units.actions
    own_vat = quality_report(_analysis("Total units: 2"), match="FR71419568217", name="VPM", own=OWN)
    vat = own_vat.get("vat")
    assert vat.status == STATUS_SERIOUS and vat.actions == (ACTION_SUPPLIER,)
    assert "numéro de TVA Wall Street retrouvé" in vat.detail and "ne sera pas enregistré" in vat.detail
    for c in report.serious + own_vat.serious:
        assert c.actions  # toujours un conseil pour améliorer la lecture
    assert ACTION_NOT_ARTICLE in Check("orphans", "Lignes oubliées", STATUS_SERIOUS).actions


def test_serious_checks_never_prevent_saving():
    # écart d'unités, n° de TVA à revoir, aucun article lu : lecture approximative, enregistrement possible
    for r in (quality_report(_analysis("Total units: 2222"), match="FR30983268830", name="VPM", own=OWN),
              quality_report(_analysis("Total units: 2"), match="FR71419568217", name="VPM", own=OWN),
              quality_report(_analysis("", items=[]), name="VPM")):
        assert r.serious and not r.reads_well
        assert r.can_save and r.prerequisites == [], r.text()


def test_save_prerequisites():
    tpl = {"Adidas": {"match": "X"}}
    empty = quality_report(_analysis("Total units: 2"), name=" ")
    assert not empty.can_save and [c.key for c in empty.prerequisites] == ["name"]
    taken = quality_report(_analysis("Total units: 2"), name="adidas", templates=tpl)
    assert not taken.can_save and "nouvelle version ou correction" in taken.prerequisites[0].detail
    assert quality_report(_analysis("Total units: 2"), name="adidas", templates=tpl, replacing=True).can_save


def test_saved_match_drops_our_vat_and_another_suppliers():
    tpl = {"Adidas": {"match": "FR58085480069"}}
    assert saved_match("FR71419568217", name="VPM", own=OWN) == ""  # le nôtre : il reconnaîtrait toutes les factures
    assert saved_match("FR58085480069", name="VPM", own=OWN, templates=tpl) == ""  # pris par un autre fournisseur
    assert saved_match(" FR58085480069 ", name="Adidas", own=OWN, templates=tpl, replacing=True) == "FR58085480069"
    assert saved_match("FR30983268830", name="VPM", own=OWN, templates=tpl) == "FR30983268830"
    assert saved_match("", name="VPM", own=OWN) == ""


def test_no_force_left():
    for name in ("ACTION_FORCE", "FORCEABLE", "MIN_JUSTIFICATION", "forced_entry", "STATUS_BLOCKING"):
        assert not hasattr(quality, name), name
    assert not hasattr(quality.QualityReport, "can_force") and not hasattr(quality.QualityReport, "blocking")
    assert not hasattr(Check, "forceable")


def test_declared_units_corrected_by_hand():
    report = quality_report(_analysis("Total units: 2222"), declared_units=2)
    assert report.get("units").status == "ok" and "corrigé à la main" in report.get("units").detail


def test_not_article_label_never_hides_real_articles():
    articles = ["F11000400 1 PM - Black - M07 1 54.00 54.00"]
    assert not_article_label("IBAN: FR76 1680 7004 1738 0783 5421 157", articles) == "IBAN:"
    # « 1 PM - Black » figure dans les articles : on écarte la ligne exacte, pas tous les « PM Black »
    assert not_article_label("F11000 1 PM - Black 13 702.00", articles) == "F11000 1 PM - Black 13 702.00"


def test_old_forced_checks_load_and_survive_the_google_sheet():
    # trace écrite par l'ancien forçage : gardée en lecture, sans perte à l'aller-retour, jamais réécrite par l'assistant
    entry = "Unités (50 lues, 52 annoncées) — 2 paires annulées à la main, facture non corrigée — par Marie, le 2026-11-30"
    notes = f"⚠️ FORCÉ le 2026-11-30 : {entry}\nCréé avec l'assistant"
    doc = {"formats": [{"name": "VPM", "table": {"sku": "SKU", "qty": "Qty"}, "forced_checks": [entry], "notes": notes}]}
    _, templates, problems = formats_from_doc(sheets_to_doc("supplier_formats.json", doc_to_sheets("supplier_formats.json", doc)))
    assert not problems and templates["VPM"]["forced_checks"] == [entry]
    back = sheets_to_doc("supplier_formats.json", doc_to_sheets("supplier_formats.json", doc))
    assert back["formats"][0]["notes"] == notes  # notes « ⚠️ FORCÉ » intactes
