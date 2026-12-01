"""Filet de sécurité « golden » : les sorties (lignes lues, CSV, assistant, aller-retour Google Sheet) doivent rester
identiques octet pour octet à celles figées par tests/golden/regenerer.py.

En cas d'écart, la sortie obtenue est écrite dans tests/golden/_local/actuel/ et le début du diff est affiché
(si la référence complète est présente sur ce PC). Les factures absentes sont ignorées (ex. autre PC).
"""
import difflib
import json

import pytest

from golden.sorties import ACTUEL, EMPREINTES, REFERENCE, Config, empreinte, factures, sorties_config, sorties_facture

pytestmark = pytest.mark.golden

ATTENDU = json.loads(EMPREINTES.read_text(encoding="utf-8")) if EMPREINTES.exists() else {}


@pytest.fixture(scope="module")
def cfg():
    return Config()


def _compare(obtenu: dict[str, str], prefixes: tuple[str, ...]) -> None:
    attendu = {k: v for k, v in ATTENDU.items() if k.startswith(prefixes)}
    assert attendu, f"Aucune empreinte pour {prefixes} : lancez tests/golden/regenerer.py"
    assert sorted(obtenu) == sorted(attendu), (
        f"sorties en plus : {sorted(set(obtenu) - set(attendu))} ; en moins : {sorted(set(attendu) - set(obtenu))}")
    ecarts = [k for k in sorted(obtenu) if empreinte(obtenu[k]) != attendu[k]]
    messages = []
    for cle in ecarts:
        (ACTUEL / cle).parent.mkdir(parents=True, exist_ok=True)
        (ACTUEL / cle).write_text(obtenu[cle], encoding="utf-8", newline="")
        ref = REFERENCE / cle
        if ref.exists():
            diff = difflib.unified_diff(ref.read_text(encoding="utf-8").splitlines(), obtenu[cle].splitlines(),
                                        "reference", "obtenu", lineterm="", n=1)
            messages.append(f"--- {cle}\n" + "\n".join(list(diff)[:30]))
        else:
            messages.append(f"--- {cle} (référence complète absente de ce PC)")
    assert not ecarts, f"{len(ecarts)} sortie(s) différente(s) :\n" + "\n".join(messages[:5])


def test_configuration(cfg):
    _compare(sorties_config(cfg), ("config/",))


@pytest.mark.parametrize("pdf", factures(), ids=lambda p: p.stem)
def test_facture(cfg, pdf):
    from golden.sorties import nom_fichier
    _compare(sorties_facture(cfg, pdf.stem, pdf.read_bytes()),
             (f"factures/{nom_fichier(pdf.stem)}/", f"assistant/{nom_fichier(pdf.stem)}."))


def test_toutes_les_factures_figees_sont_presentes():
    from golden.sorties import nom_fichier
    figees = {k.split("/")[1] for k in ATTENDU if k.startswith("factures/")}
    presentes = {nom_fichier(p.stem) for p in factures()}
    if not presentes:
        pytest.skip("dossier « Factures fournisseurs » absent")
    assert figees == presentes
