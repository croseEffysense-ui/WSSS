"""Lecture des factures tableur (converter/tabular_reader.py) : CSV, XLSX, en-tête décalé, totaux, tailles, sécurité."""
import io
import zipfile

import pytest

from converter.tabular_reader import (
    SIGNATURE_COMPATIBLE, SIGNATURE_DIFFERENT, SIGNATURE_SAME, TabularError, TabularOptions, check_upload, comments,
    detect_separator, find_header_row, parse_rows, read_table, signature_level,
)
from converter.table_parser import ROLE_FOOTER, ParseOptions
from fixtures.v7_tableur_anonymise import FICHIER_1, FICHIER_2, HEADERS, v7_mapping, xlsx_bytes

SIMPLE = {"sku": "Référence", "description": "Désignation", "qty": "Quantité", "unit_price_net": "Prix net", "total": "Total"}


def _csv(text: str, encoding: str = "cp1252") -> bytes:
    return text.replace("\n", "\r\n").encode(encoding)


# ----------------------------- CSV -----------------------------
def test_csv_semicolon_cp1252_with_decimal_comma():
    data = _csv("Référence;Désignation;Quantité;Prix net;Total\n"
                "AB-001;Casquette été;2;12,50;25,00\n"
                "AB-002;Tee-shirt brodé;1;1 234,56;1 234,56\n")
    table = read_table("facture.csv", data)
    assert table.encoding == "cp1252" and table.separator == ";"
    items, trace = parse_rows(table, SIMPLE)
    assert [(i.sku, i.description, i.qty, i.unit_price_net, i.total) for i in items] == [
        ("AB-001", "Casquette été", 2, 12.5, 25.0), ("AB-002", "Tee-shirt brodé", 1, 1234.56, 1234.56)]
    assert not any(i.warnings for i in items) and not trace.problem


def test_csv_utf8_bom_comma_and_tab_separators():
    bom = "﻿Référence,Désignation,Quantité,Prix net,Total\nX1,Été,3,2.50,7.50\n".encode("utf-8")
    table = read_table("a.csv", bom)
    assert table.encoding == "utf-8-sig" and table.separator == "," and table.rows[0][0] == "Référence"
    assert parse_rows(table, SIMPLE)[0][0].total == 7.5
    assert detect_separator("a\tb\tc\n1\t2\t3\n") == "tab"
    # séparateur imposé par le modèle
    table = read_table("a.csv", _csv("Référence;Désignation;Quantité;Prix net;Total\nX1;Y;1;2,5;2,5\n"), sep=";")
    assert table.separator == ";" and parse_rows(table, SIMPLE)[0][0].unit_price_net == 2.5


# ----------------------------- XLSX -----------------------------
def test_xlsx_header_below_title_rows_and_total_row_ignored():
    above = [["FACTURE N° 2026-001"], ["Société Exemple", "", "12 rue des Tests"], []]
    rows = [*FICHIER_1[:2], ("", "", "", "", "", "", "", "TOTAL HT", "255.00")]
    data = xlsx_bytes(rows, above=above, merge="A1:D1")
    table = read_table("f.xlsx", data)
    assert table.rows[0][:4] == ["FACTURE N° 2026-001"] * 4  # titre fusionné recopié sur sa ligne
    assert find_header_row(table.rows) == 3 and find_header_row(table.rows, v7_mapping()) == 3
    items, trace = parse_rows(table, v7_mapping())
    assert [i.sku for i in items] == ["SKCOMP001", "SKCOMP002"]
    assert any(ln.role == ROLE_FOOTER for ln in trace.lines)


def test_xlsx_sheet_choice():
    data = xlsx_bytes(FICHIER_1, sheet="Facture", extra_sheets=("Notes",))
    table = read_table("f.xlsx", data)  # sans choix : la première feuille non vide
    assert table.sheets == ["Facture", "Notes"] and table.sheet == "Facture"
    with pytest.raises(TabularError, match="Notes"):  # feuille choisie mais vide : dit clairement
        read_table("f.xlsx", data, sheet="Notes")
    assert read_table("f.xlsx", data, sheet="Absente").notes  # feuille du modèle disparue : signalée


def test_numbers_stored_as_text_with_comma_and_sizes_grid():
    data = _csv("Référence;Désignation;Prix net;S;M;L;XL\n"
                "TEE-01;Tee logo;\"12,50\";1;;2;0\n"
                "SOUS-TOTAL;;;;;;\n")
    mapping = {"sku": "Référence", "description": "Désignation", "unit_price_net": "Prix net", "sizes": "S + M + L + XL"}
    items, trace = parse_rows(read_table("g.csv", data), mapping)
    assert [(i.sku, i.size, i.qty, i.unit_price_net, i.total) for i in items] == [
        ("TEE-01", "S", 1, 12.5, 12.5), ("TEE-01", "L", 2, 12.5, 25.0)]
    assert "S ×1" in trace.cells[0]["→ Tailles lues"]


def test_one_size_per_line_and_size_in_description():
    data = _csv("Référence;Désignation;Taille;Qté;Prix net\nP1;Pantalon;M;1;40\nP1;Pantalon;L;2;40\n")
    mapping = {"sku": "Référence", "description": "Désignation", "size": "Taille", "qty": "Qté", "unit_price_net": "Prix net"}
    assert [(i.size, i.qty) for i in parse_rows(read_table("t.csv", data), mapping)[0]] == [("M", 1), ("L", 2)]


# ----------------------------- Fournisseur exemple : deux fichiers, un modèle -----------------------------
def test_two_supplier_files_read_with_the_same_model():
    mapping = v7_mapping()
    first = read_table("V7 1.xlsx", xlsx_bytes(FICHIER_1))
    items, trace = parse_rows(first, mapping)
    assert len(items) == 5 and comments(trace) == ["POUR CLIENT X"]
    assert items[0].qty == 2 and items[0].unit_price_net == 62.5 and items[0].public_price == 125.0
    assert items[0].barcode == "100000000017" and items[2].barcode == "" and not any(i.warnings for i in items)

    second = read_table("V7 2.xlsx", xlsx_bytes(FICHIER_2))
    items2, trace2 = parse_rows(second, mapping, TabularOptions.from_template({"header_row": "1"}))
    assert [i.sku for i in items2] == ["DECK00121", "DECK00116", "DECK00523", "WHEEL0153"]
    assert comments(trace2) == ["commentaire du client sur deux", "lignes de texte"]
    # bon de commande : « Quantité livrée » à 0 -> lu tel quel et signalé, jamais remplacé par la quantité commandée
    assert all(i.qty == 0 and "Quantité absente ou nulle" in i.warnings for i in items2)
    assert signature_level(HEADERS, second.headers(0), mapping)[0] == SIGNATURE_SAME


def test_signature_levels():
    mapping = v7_mapping()
    assert signature_level(HEADERS, [*HEADERS, "Poids"], mapping) == (SIGNATURE_COMPATIBLE, ["Poids"], [])
    level, _, gone = signature_level(HEADERS, [h for h in HEADERS if h != "Quantité livrée"], mapping)
    assert level == SIGNATURE_DIFFERENT and gone == ["Quantité livrée"]
    # casse, accents et ponctuation ignorés
    assert signature_level(HEADERS, [h.upper().replace("é", "e") for h in HEADERS], mapping)[0] == SIGNATURE_SAME


def test_model_headers_missing_gives_no_item_and_a_problem():
    items, trace = parse_rows(read_table("x.csv", _csv("A;B;C\n1;2;3\n")), SIMPLE)
    assert items == [] and "introuvables" in trace.problem


def test_ignore_lines_and_unreadable_number():
    data = _csv("Référence;Désignation;Quantité;Prix net;Total\nA1;Frais de dossier;1;5;5\nA2;Bonnet;deux;5;10\n")
    opts = TabularOptions(parse=ParseOptions(ignore_lines=("frais de dossier",)))
    items, _ = parse_rows(read_table("x.csv", data), SIMPLE, opts)
    assert [i.sku for i in items] == ["A2"] and any("Nombre illisible" in w for w in items[0].warnings)


# ----------------------------- Sécurité -----------------------------
def test_upload_security():
    for name in ("a.xlsm", "a.xls", "a.ods", "a.exe"):
        with pytest.raises(TabularError):
            check_upload(name, b"x")
    with pytest.raises(TabularError, match="volumineux"):
        check_upload("a.csv", b"x" * (5 * 1024 * 1024 + 1))
    with pytest.raises(TabularError, match="illisible"):
        check_upload("a.xlsx", b"pas un zip")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:  # classeur renommé en .xlsx qui contient des macros
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/vbaProject.bin", b"macro")
    with pytest.raises(TabularError, match="macros"):
        check_upload("a.xlsx", buf.getvalue())


def test_formula_is_never_evaluated():
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Référence", "Désignation", "Quantité", "Prix net", "Total"])
    ws.append(["F1", "Formule", 2, 5, "=C2*D2"])  # aucune valeur enregistrée : la cellule reste vide
    buf = io.BytesIO()
    wb.save(buf)
    items, _ = parse_rows(read_table("f.xlsx", buf.getvalue()), SIMPLE)
    assert items[0].total is None and items[0].qty == 2


# ----------------------------- Analyse avec un modèle tableur (converter/analysis.py) -----------------------------
from converter.analysis import AUTO, AUTO_TABLE, analyze_file  # noqa: E402
from converter.formats import (  # noqa: E402
    current_key, formats_from_doc, source_versions, supplier_sources, supplier_versions, template_options,
)
from converter.model_check import LEVEL_SUCCESS, LEVEL_WARNING, check_model  # noqa: E402

V7_ROWS = [
    {"name": "V7", "table": {"sku": "Réf.", "description": "Désignation", "qty": "Qté liv", "unit_price_net": "Prix Net",
                             "total": "Montant HT"}, "match": "FR55403419393"},
    {"name": "V7", "table": v7_mapping(), "source": "tableur", "version": 2, "headers": HEADERS, "header_row": "1"},
]


def _templates(rows=V7_ROWS):
    profiles, templates, problems = formats_from_doc({"formats": rows})
    assert not problems
    return profiles, templates


def test_mixed_supplier_keeps_pdf_key_and_versions_by_type():
    _, templates = _templates()
    assert list(templates) == ["V7", "V7 · v2"]  # le modèle PDF garde son nom : rien ne change pour les PDF
    assert supplier_sources(templates, "V7") == ["pdf", "tableur"]
    assert current_key(templates, "V7", "tableur") == "V7 · v2" and current_key(templates, "V7", "pdf") == "V7"
    assert source_versions(templates, supplier_versions(templates)["V7"], "tableur") == ["V7 · v2"]
    # un modèle PDF seul reste identique (aucune clé ajoutée)
    _, alone = _templates(V7_ROWS[:1])
    assert "current" not in alone["V7"] and "source" not in alone["V7"]


def test_tabular_options_round_trip():
    opts = template_options({"source": "CSV/XLSX", "header_row": "3.0", "sheet": "Feuil1", "csv_sep": ";",
                             "headers": "Code produit ; Prix net"})
    assert opts == {"source": "tableur", "sheet": "Feuil1", "header_row": "3", "csv_sep": ";",
                    "headers": ["Code produit", "Prix net"]}
    assert "source" not in template_options({"source": "PDF"})  # PDF = rien d'écrit
    _, _, problems = formats_from_doc({"formats": [{"name": "X", "table": {"sku": "A", "qty": "B"}, "source": "word"}]})
    assert problems and "type de fichier" in problems[0]


def test_analyze_file_second_file_with_model_made_on_first():
    profiles, templates = _templates()
    a = analyze_file(xlsx_bytes(FICHIER_2), "Commande.xlsx", "V7 · v2", profiles, templates)
    assert not a.error and a.chosen.name == "V7 · v2" and a.chosen.supplier_match
    assert len(a.items) == 4 and "💬 Commentaire du fichier : commentaire du client sur deux" in a.notes
    check = check_model("V7 · v2", templates, a)
    assert check.level == LEVEL_SUCCESS and "mêmes colonnes" in check.message


def test_analyze_file_type_mismatch_and_auto_detection():
    profiles, templates = _templates()
    a = analyze_file(b"%PDF", "facture.pdf", "V7 · v2", profiles, templates)
    assert "CSV/XLSX" in a.error and a.chosen is None
    auto = analyze_file(xlsx_bytes(FICHIER_1), "x.xlsx", AUTO, profiles, templates)
    assert auto.chosen.name == "V7 · v2" and len(auto.items) == 5
    assert {c.name for c in auto.candidates} == {"V7 · v2", AUTO_TABLE}  # aucun modèle PDF essayé sur un tableur


def test_unknown_file_warns_and_generic_reading_works():
    profiles, templates = _templates()
    data = _csv("Référence;Désignation;Quantité;Prix net;Total\nA1;Bonnet;2;5;10\n")
    a = analyze_file(data, "autre.csv", "V7 · v2", profiles, templates)
    check = check_model("V7 · v2", templates, a)
    assert check.level == LEVEL_WARNING and a.error  # en-têtes du modèle absents : aucun article, alerte
    auto = analyze_file(data, "autre.csv", AUTO, profiles, templates)
    assert auto.chosen.name == AUTO_TABLE and auto.items[0].total == 10.0


# ----------------------------- Assistant CSV/XLSX (converter/tabular_builder.py) -----------------------------
from converter.quality import STATUS_OK, quality_report  # noqa: E402
from converter.tabular_builder import evaluate_file, propose_tabular  # noqa: E402


def test_proposal_on_first_file_reads_second_file():
    table = read_table("V7 1.xlsx", xlsx_bytes(FICHIER_1, above=[["Export commande"], []]))
    proposal = propose_tabular(table)
    assert proposal.header.start == 2 and not proposal.problem
    assert proposal.mapping == v7_mapping()  # « Quantité livrée » proposée avant « Quantité commandée »
    opts = proposal.options
    assert opts["source"] == "tableur" and opts["header_row"] == "3" and opts["headers"] == HEADERS
    assert [c.label for c in proposal.columns][:3] == ["Code produit", "Code variante", "Code gencod"]
    assert proposal.columns[0].examples == ("SKCOMP001", "SKCOMP002", "MAGAZ0301")
    # le modèle enregistré lit le 2e fichier (en-tête en ligne 1 : retrouvé par les libellés)
    ev = evaluate_file("V7 2.xlsx", xlsx_bytes(FICHIER_2), proposal.mapping, opts)
    assert len(ev.items) == 4 and ev.items[-1].sku == "WHEEL0153"


def test_quality_report_uses_header_signature_without_vat():
    table = read_table("V7 1.xlsx", xlsx_bytes(FICHIER_1))
    proposal = propose_tabular(table)
    report = quality_report(proposal.analysis, name="V7", headers=HEADERS, templates={}, mapping=proposal.mapping)
    checks = {c.key: c for c in report.checks}
    assert "vat" not in checks and checks["signature"].status == STATUS_OK
    twin = {"Autre": {"supplier": "Autre", "headers": HEADERS, "table": {}}}
    report = quality_report(proposal.analysis, name="V7", headers=HEADERS, templates=twin)
    assert "Autre" in {c.key: c for c in report.checks}["signature"].detail
