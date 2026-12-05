"""Lots 4 à 6 : aperçu annoté, dossier de diagnostic (anonymisation, rejeu sans PDF), validation croisée sur une
autre facture, et règles de l'écran « Tableau des articles » de l'assistant."""
import io
import json
import zipfile

import pytest
from PIL import Image

from converter.diagnostic_bundle import (
    anonymize_pages, anonymize_text, build_bundle, load_pages_fixture, pages_from_json, pages_to_json, scramble,
)
from converter.page_image import ColumnBox, draw_overlay, render_page
from converter.table_parser import parse_pages

from aides import ADIDAS, EXPECTED, INVOICES

OWN = ["FR71419568217", "wallstreetskateshop.com"]


# ----------------------------- Aperçu annoté -----------------------------
def test_draw_overlay_colors_used_columns_and_header():
    blank = Image.new("RGB", (200, 100), "white")
    out = draw_overlay(blank, [ColumnBox("Qté", 20, 60, "qty"), ColumnBox("Remise", 100, 140, None)], header=(10, 20), items=(40,))
    assert out.size == (200, 100)
    assert out.getpixel((40, 30)) != (255, 255, 255)  # colonne utilisée : teintée
    assert out.getpixel((170, 30)) == (255, 255, 255)  # hors colonnes : intact
    assert out.getpixel((40, 30)) != out.getpixel((120, 30))  # colonne non utilisée : grisée, autre teinte


def test_render_page_never_raises():
    assert render_page(b"pas un pdf", 1, []) is None


@pytest.mark.skipif(not (INVOICES / "Encore.pdf").exists(), reason="facture Encore absente")
def test_render_real_page():
    png = render_page((INVOICES / "Encore.pdf").read_bytes(), 1, [ColumnBox("Prix HA ht", 300, 340, "unit_price_gross")], (200, 210))
    assert png and Image.open(io.BytesIO(png)).size[0] > 500


# ----------------------------- Dossier de diagnostic -----------------------------
MAPPING = {"sku": "Numéro d'Article", "description": "Description de l'Article", "qty": "Quantité Totale",
           "unit_price_net": "Prix Net", "total": "Montant Net", "sizes": "Taille / Quantité"}


def test_pages_json_roundtrip_replays_the_same_reading():
    data = json.loads(json.dumps(pages_to_json([ADIDAS])))
    replay = load_pages_fixture(data)
    assert [[w.text for w in ln.words] for ln in replay[0]] == [[w.text for w in ln.words] for ln in ADIDAS]
    assert [i.sku for i in parse_pages(replay, MAPPING)[0]] == [i.sku for i in parse_pages([ADIDAS], MAPPING)[0]]
    assert pages_from_json({"pages": []}) == []


def test_scramble_is_reproducible_and_keeps_digits_and_case():
    assert scramble("Stan Smith-42") == scramble("Stan Smith-42") and scramble("Stan") != "Stan"
    out = scramble("Stan Smith-42")
    assert out[0].isupper() and out[-3:] == "-42" and len(out) == len("Stan Smith-42")


def test_anonymize_keeps_header_lines_references_and_numbers():
    header_keys = {(1, 159.0)}
    anon = anonymize_pages([ADIDAS], header_keys)
    texts = {w.text for ln in anon[0] for w in ln.words}
    assert "LC1068" in texts and "322,34" in texts  # référence et nombres gardés
    assert "Prix" in texts  # ligne d'en-tête gardée
    assert "SMITH" not in texts and "VINCENT" not in texts  # désignation brouillée
    assert anonymize_text("STAN SMITH LC1068 7", {"STAN"}) .split()[0] == "STAN"


def test_bundle_contents_and_anonymized_bundle_has_no_pdf_nor_image():
    items, trace = parse_pages([ADIDAS], MAPPING)
    full = zipfile.ZipFile(io.BytesIO(build_bundle(pages=[ADIDAS], trace=trace, template={"table": MAPPING}, report="✅ ok",
                                                   choices={"Nom": "Adidas"}, file_name="adidas.pdf", pdf_bytes=b"%PDF",
                                                   page_images={1: b"png"})))
    assert set(full.namelist()) == {"rapport.txt", "trace.json", "modele_propose.json", "mots.json", "texte.txt",
                                    "page_1.png", "adidas.pdf"}
    report = full.read("rapport.txt").decode("utf-8")
    assert "Nom : Adidas" in report and "✅ ok" in report and "adidas.pdf" in report
    anon = zipfile.ZipFile(io.BytesIO(build_bundle(pages=[ADIDAS], trace=trace, template={"table": MAPPING}, pdf_bytes=b"%PDF",
                                                   page_images={1: b"png"}, file_name="adidas.pdf", anonymize=True)))
    assert set(anon.namelist()) == {"rapport.txt", "trace.json", "modele_propose.json", "mots.json", "texte.txt"}
    dump = "".join(anon.read(n).decode("utf-8") for n in anon.namelist())
    assert "VINCENT" not in dump and "adidas.pdf" not in dump and "LC1068" in dump
    # le dossier anonymisé se rejoue : mêmes références, quantités et totaux
    replay = load_pages_fixture(anon.read("mots.json"))
    assert [(i.sku, i.qty, i.total) for i in parse_pages(replay, MAPPING)[0]] == [(i.sku, i.qty, i.total) for i in items]


# ----------------------------- Validation croisée (2ᵉ facture) -----------------------------
@pytest.mark.skipif(not INVOICES.is_dir(), reason="dossier des factures fournisseurs absent")
def test_other_invoice_check_passes_for_same_supplier_and_blocks_another_one():
    from stockage.config import load_formats
    from converter.quality import quality_report
    from converter.template_builder import evaluate_pdf
    if not ((INVOICES / "Santa Cruz.pdf").exists() and (INVOICES / "VPM V1.pdf").exists()):
        pytest.skip("factures absentes")
    _, templates, _ = load_formats()
    tpl = templates["Santa Cruz (Shiner)"]
    same = evaluate_pdf((INVOICES / "Santa Cruz.pdf").read_bytes(), tpl["table"], {}, tpl["match"])
    r = quality_report(same.analysis, printed_total=same.total.value, match=tpl["match"], name="X", own=OWN)
    assert r.reads_well and len(same.items) == EXPECTED["Santa Cruz"][0]
    other = evaluate_pdf((INVOICES / "VPM V1.pdf").read_bytes(), tpl["table"], {}, tpl["match"])
    r = quality_report(other.analysis, printed_total=other.total.value if other.total else None, match=tpl["match"], name="X", own=OWN)
    assert not r.reads_well  # facture d'un autre fournisseur : n° de TVA absent (et lecture incohérente)


# ----------------------------- Écran « Tableau des articles » -----------------------------
def test_wizard_mapping_rules():
    from converter.template_builder import ColumnInfo, Proposal
    from interface.assistant import _mapping
    cols = [ColumnInfo("Produit", "description", (), 10, 50), ColumnInfo("Couleur", "description", (), 60, 90),
            ColumnInfo("Code", "sku", (), 100, 130), ColumnInfo("Qté", "qty", (), 140, 160), ColumnInfo("Total", "total", (), 170, 200)]
    proposal = Proposal(columns=cols)
    mapping, errors = _mapping({}, proposal)
    assert mapping == {"description": "Produit + Couleur", "sku": "Code", "qty": "Qté", "total": "Total"} and errors == []
    mapping, errors = _mapping({"fields": {"Produit": "description", "Code": "sku", "Qté": "qty", "Total": "qty"}}, proposal)
    assert any("plusieurs colonnes" in e for e in errors)  # une quantité, une seule colonne
    _, errors = _mapping({"fields": {"Produit": "description"}}, proposal)
    assert errors  # sans quantité ni référence + prix : modèle invalide (validate_table)


def test_tabular_wizard_skips_supplier_screen_and_renumbers():
    # tableur : pas d'écran « Fournisseur » (aucun n° de TVA) ; écrans affichés 1 à 5, textes « écran N » renumérotés
    from interface.assistant import _neighbour, _screen_no, _screens, _steps
    pdf, tab = {"source": "pdf"}, {"source": "tableur"}
    assert _steps(pdf) == (1, 2, 3, 4, 5, 6) and _steps(tab) == (1, 3, 4, 5, 6)
    assert _neighbour(tab, 1, 1) == 3 and _neighbour(tab, 3, -1) == 1 and _neighbour(pdf, 1, 1) == 2
    assert _neighbour(tab, 6, 1) == 6  # dernier écran : on y reste
    assert [_screen_no(tab, s) for s in (1, 2, 3, 4, 5, 6)] == [1, 1, 2, 3, 4, 5]
    text = "vérifiez votre choix à l'écran 3 ; détail à l'écran 5 ; changez le nom (écran 2)"
    assert _screens(pdf, text) == text  # PDF : textes inchangés
    assert _screens(tab, text) == "vérifiez votre choix à l'écran 2 ; détail à l'écran 4 ; changez le nom (écran 1)"


def test_tabular_total_is_the_sum_of_the_line_total_column():
    # tableur avec une colonne « Montant ligne » : total HT calculé, plus de choix « total imprimé » à l'écran Vérification
    from converter.tabular_builder import evaluate_tabular
    from converter.tabular_reader import read_table
    from fixtures.v7_tableur_anonymise import FICHIER_1, v7_mapping, xlsx_bytes
    from interface.assistant import _column_total

    table = read_table("v7.xlsx", xlsx_bytes(FICHIER_1))
    ev = evaluate_tabular(table, 0, v7_mapping(), {"source": "tableur"})
    expected = round(sum(i.total or 0 for i in ev.items), 2)
    assert expected > 0 and _column_total({"source": "tableur"}, ev) == expected
    assert _column_total({"source": "pdf"}, ev) is None  # PDF : total imprimé choisi comme avant
    no_total = evaluate_tabular(table, 0, {k: v for k, v in v7_mapping().items() if k != "total"}, {"source": "tableur"})
    assert _column_total({"source": "tableur"}, no_total) is None  # sans colonne de total : choix comme avant
