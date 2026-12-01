"""Migration du Google Sheet ancien format -> format actuel (stockage/migration.py), sur la copie anonymisée de vos
données : simulation sans écriture, zéro perte, idempotence, archivage sans suppression, retour arrière, garde-fous."""
import hashlib
import json

import pytest

from aides import FakeGateway, _local
from test_format_sheet import DOCS, ancien

from stockage.migration import (
    ARCHIVE_PREFIX, GUIDE, MigrationError, apply_plan, archive_name, main, original_name, plan_migration, plan_rollback,
    read_sheet,
)
from stockage.sources import (
    ALL_SHEETS, DOC_COLLECTIONS, DOC_RULES, FORMAT_NEW, FORMAT_OLD, LEGACY_SHEETS, T_TYPES, SheetsStore, sheets_to_doc,
)


def sheet_ancien() -> FakeGateway:
    gw = FakeGateway()
    gw.sheets.update(ancien())
    gw.writes = []
    return gw


def docs_lus(gw) -> dict:
    """Ce que l'application lit (SheetsStore, détection automatique du format)."""
    store = SheetsStore(gw, seed=None)
    return {d: store.load(d) for d in DOCS}


def test_simulation_rapport_sans_rien_ecrire():
    gw = sheet_ancien()
    plan = plan_migration(*read_sheet(gw))
    assert not plan.blocked and plan.action == "migrer" and gw.writes == []
    assert set(plan.writes) == {*ALL_SHEETS, GUIDE}
    report = plan.report()
    assert "SIMULATION" in report and "Types de produits : 66 ligne(s) ← product_types (66), type_mapping (66), collections_by_type (58)" in report
    assert "Marques : 84 ligne(s) ← brands (84), collections_by_brand (70)" in report
    assert "Copie de supplier_formats » contient" in report and "absent(s) des modèles actuels" in report  # à vérifier
    archived = dict(plan.renames)
    assert set(archived) == {*LEGACY_SHEETS, "LISEZ-MOI", "Copie de supplier_formats", "Copie de GUIDE_ONGLETS"}
    assert archived["Copie de supplier_formats"] == "ANCIEN · copie supplier_formats"


def test_migration_zero_perte_puis_idempotente():
    gw = sheet_ancien()
    avant = docs_lus(gw)
    apply_plan(gw, plan_migration(*read_sheet(gw)), say=lambda _: None)
    # rien de supprimé : chaque ancien onglet est archivé à l'identique
    assert all(gw.sheets[archive_name(t)] == rows for t, rows in ancien().items())
    store = SheetsStore(gw, seed=None)
    assert {d: store.load(d) for d in DOCS} == avant and store.format == FORMAT_NEW
    assert GUIDE in gw.titles()
    # relancée : rien à faire
    again = plan_migration(*read_sheet(gw))
    assert again.action == "rien" and again.empty and not again.blocked
    assert "Rien à faire" in again.report(applying=True)


def test_retour_arriere_remet_l_ancien_format():
    gw = sheet_ancien()
    avant = docs_lus(gw)
    apply_plan(gw, plan_migration(*read_sheet(gw)), say=lambda _: None)
    rollback = plan_rollback(gw.titles())
    assert not rollback.blocked
    apply_plan(gw, rollback, say=lambda _: None)
    titles = gw.titles()
    assert all(t in titles for t in ancien()) and not any(t in titles for t in ALL_SHEETS)
    assert "REJETÉ · Types de produits" in titles  # rien n'est supprimé, même au retour arrière
    store = SheetsStore(gw, seed=None)
    assert {d: store.load(d) for d in DOCS} == avant and store.format == FORMAT_OLD
    assert plan_rollback(["brands"]).blocked  # rien à annuler


def test_migration_interrompue_terminee_au_lancement_suivant():
    gw = sheet_ancien()
    plan = plan_migration(*read_sheet(gw))
    for tab in ALL_SHEETS:  # coupure après l'écriture des nouveaux onglets, avant l'archivage
        gw.write(tab, plan.writes[tab])
    suite = plan_migration(*read_sheet(gw))
    assert suite.action == "terminer" and not suite.blocked and set(dict(suite.renames)) >= set(LEGACY_SHEETS)
    # mais si le nouveau format a été modifié depuis : on ne touche à rien
    gw.sheets[T_TYPES][1][2] = "mot modifié"
    assert plan_migration(*read_sheet(gw)).blocked


def test_valeur_impossible_a_ecrire_bloque_la_migration():
    gw = sheet_ancien()
    gw.sheets["collections_by_type"].append(["finger_skate", "Collection A; B"])
    plan = plan_migration(*read_sheet(gw))
    assert plan.blocked and any("contient « ; »" in e for e in plan.errors)
    with pytest.raises(MigrationError):
        apply_plan(gw, plan)
    assert gw.writes == []


def test_relecture_differente_arrete_avant_archivage():
    class Abime(FakeGateway):
        def write(self, name, rows):
            if name == T_TYPES:
                rows = rows[:-1]  # une ligne perdue à l'écriture
            super().write(name, rows)

    gw = Abime()
    gw.sheets.update(ancien())
    with pytest.raises(MigrationError, match="NON archivés"):
        apply_plan(gw, plan_migration(*read_sheet(gw)), say=lambda _: None)
    assert all(t in gw.sheets for t in LEGACY_SHEETS)  # anciens onglets intacts


def test_normalisations_signalees():
    gw = sheet_ancien()
    gw.sheets["collections_by_brand"].append(["MARQUE 01", "Collection 001"])  # même marque, autre casse
    del gw.sheets["collections_by_brand"][1]
    rules = sheets_to_doc(DOC_RULES, gw.sheets)
    assert "Marque 01" in rules["brands"]
    plan = plan_migration(*read_sheet(gw))
    assert not plan.blocked and any("MARQUE 01" in n for n in plan.normalisations)
    apply_plan(gw, plan, say=lambda _: None)
    assert "Marque 01" in sheets_to_doc(DOC_COLLECTIONS, {t: gw.sheets.get(t) for t in ALL_SHEETS})["by_brand"]


def test_noms_d_archive_courts_et_reversibles():
    for tab in [*LEGACY_SHEETS, "LISEZ-MOI", "Copie de supplier_formats", "Copie de GUIDE_ONGLETS"]:
        assert len(archive_name(tab)) <= 31 and original_name(archive_name(tab)) == tab
    assert original_name(ARCHIVE_PREFIX + "brands (2)") == "brands"


# ----------------------------- Ligne de commande sur un export .xlsx -----------------------------
def _xlsx(path, sheets):
    import openpyxl
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    wb.save(path)


def test_ligne_de_commande_xlsx(tmp_path, capsys):
    src, out = tmp_path / "export.xlsx", tmp_path / "migre.xlsx"
    _xlsx(src, ancien())
    empreinte = hashlib.sha256(src.read_bytes()).hexdigest()
    assert main(["--xlsx", str(src)]) == 0 and "SIMULATION" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["--xlsx", str(src), "--appliquer"])  # --sortie obligatoire : l'export n'est jamais modifié
    with pytest.raises(SystemExit):
        main(["--xlsx", str(src), "--sortie", str(src), "--appliquer"])
    assert main(["--xlsx", str(src), "--sortie", str(out), "--appliquer"]) == 0
    assert hashlib.sha256(src.read_bytes()).hexdigest() == empreinte and out.exists()
    capsys.readouterr()
    assert main(["--xlsx", str(out)]) == 0 and "Rien à faire" in capsys.readouterr().out
    from stockage.migration import XlsxGateway
    migrated = XlsxGateway(out)
    sheets, _ = read_sheet(migrated)
    assert {d: sheets_to_doc(d, {t: sheets.get(t) for t in ALL_SHEETS}) for d in DOCS} == {
        d: sheets_to_doc(d, ancien()) for d in DOCS}
    assert json.dumps(sheets[GUIDE], ensure_ascii=False).count("« ; »") >= 1


def test_config_livree_migre_aussi():
    from stockage.sources import _legacy_doc_to_sheets
    gw = FakeGateway()
    for d in DOCS[:-1]:
        gw.sheets.update(_legacy_doc_to_sheets(d, _local().load(d)))
    avant = docs_lus(gw)
    plan = plan_migration(*read_sheet(gw))
    assert not plan.blocked
    apply_plan(gw, plan, say=lambda _: None)
    assert docs_lus(gw) == avant
