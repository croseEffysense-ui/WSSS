"""Fige les sorties actuelles comme référence du filet golden. À lancer à la main, JAMAIS par pytest :

    .venv\\Scripts\\python.exe tests\\golden\\regenerer.py

Écrit les empreintes (tests/golden/empreintes.json, versionné) et les sorties complètes dans tests/golden/_local/reference/
(sur ce PC uniquement : elles contiennent le contenu des vraies factures). Ne le relancer que pour accepter
VOLONTAIREMENT un changement de comportement.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # dossier de l'application (paquet converter)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # dossier tests (paquet golden)

from golden.sorties import EMPREINTES, REFERENCE, Config, empreinte, factures, sorties_config, sorties_facture  # noqa: E402


def main() -> None:
    cfg = Config()
    sorties = sorties_config(cfg)
    pdfs = factures()
    if not pdfs:
        sys.exit("Dossier « Factures fournisseurs » introuvable : rien n'est figé.")
    for pdf in pdfs:
        print(f"Lecture de {pdf.name}…")
        sorties.update(sorties_facture(cfg, pdf.stem, pdf.read_bytes()))
    shutil.rmtree(REFERENCE, ignore_errors=True)
    for cle, texte in sorties.items():
        path = REFERENCE / cle
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(texte, encoding="utf-8", newline="")
    EMPREINTES.write_text(json.dumps({k: empreinte(v) for k, v in sorted(sorties.items())}, indent=1) + "\n",
                          encoding="utf-8")
    print(f"{len(sorties)} sorties figées ({len(pdfs)} factures).")


if __name__ == "__main__":
    main()
