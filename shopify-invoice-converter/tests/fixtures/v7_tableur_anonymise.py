"""Exports XLSX d'un fournisseur (V7) anonymisés : même structure que les deux fichiers réels, contenus inventés.

Pièges conservés : en-tête en ligne 1 (10 colonnes), nombres enregistrés en TEXTE avec point décimal (« 62.50 »),
« Code variante » toujours vide, code-barres parfois absent, lignes de commentaire (Code produit « C », montants à 0),
fichier 2 = bon de commande : « Quantité livrée » à 0 partout. Les fichiers sont fabriqués en mémoire (openpyxl).
"""
from __future__ import annotations

import io

HEADERS = ["Code produit", "Code variante", "Code gencod", "Libellé produit", "Remise", "Prix net", "Prix public TTC",
           "Quantité commandée", "Quantité livrée", "Montant ligne"]

# (code, gencod, libellé, remise, prix net, prix public, qté commandée, qté livrée, montant)
FICHIER_1 = [
    ("SKCOMP001", "100000000017", "MARQUE A COMPLETE 7.50 X 28.25 MODELE UN", "0.00", "62.50", "125.00", "2.00", "2.00", "125.00"),
    ("SKCOMP002", "100000000024", "MARQUE A COMPLETE 8.0 X 31.25 MODELE DEUX", "0.00", "65.00", "130.00", "2.00", "2.00", "130.00"),
    ("MAGAZ0301", "", "MAGAZINE X 2026 03 MARS", "0.00", "6.50", "12.00", "1.00", "1.00", "6.50"),
    ("TRUCK0004", "100000000031", "MARQUE B TRUCK POLISHED 147 HI", "0.00", "18.00", "36.00", "4.00", "4.00", "72.00"),
    ("BEARI0010", "100000000048", "MARQUE C ROULEMENTS (JEU DE 8) CERAMIC", "20.00", "39.60", "99.00", "1.00", "1.00", "39.60"),
    ("C", "", "POUR CLIENT X", "0.00", "0.00", "", "0.00", "0.00", "0.00"),
]
FICHIER_2 = [
    ("C", "", "commentaire du client sur deux", "0.00", "0.00", "", "0.00", "0.00", "0.00"),
    ("C", "", " lignes de texte", "0.00", "0.00", "", "0.00", "0.00", "0.00"),
    ("DECK00121", "200000000016", "MARQUE D DECK MODELE ROUGE 8.0", "30.00", "28.70", "78.00", "1.00", "0.00", "28.70"),
    ("DECK00116", "200000000023", "MARQUE D DECK MODELE TONAL 8.125", "30.00", "28.70", "78.00", "2.00", "0.00", "57.40"),
    ("DECK00523", "200000000030", "MARQUE E DECK MODELE PD 8.0 X 31.5", "50.00", "22.50", "86.00", "2.00", "0.00", "45.00"),
    ("WHEEL0153", "200000000047", "MARQUE F WHEELS (JEU DE 4) 55MM MODELE 99A", "20.00", "14.00", "35.00", "12.00", "0.00", "168.00"),
]


def xlsx_bytes(rows: list[tuple], headers: list[str] = HEADERS, above: list[list] = (), sheet: str = "Worksheet",
               extra_sheets: tuple[str, ...] = (), merge: str = "") -> bytes:
    """Classeur XLSX : `above` = lignes au-dessus de l'en-tête ; cellules en texte comme dans les exports réels."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    for row in above:
        ws.append(list(row))
    ws.append(headers)
    for code, gencod, label, *numbers in rows:
        ws.append([code, None, gencod or None, label, *[n if n != "" else None for n in numbers]])
    if merge:
        ws.merge_cells(merge)
    for name in extra_sheets:
        wb.create_sheet(name)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def v7_mapping() -> dict[str, str]:
    """Modèle créé avec le fichier 1 : Qté = « Quantité livrée » (choix du magasin)."""
    return {"sku": "Code produit", "description": "Libellé produit", "barcode": "Code gencod", "unit_price_net": "Prix net",
            "public_price": "Prix public TTC", "qty": "Quantité livrée", "total": "Montant ligne"}
