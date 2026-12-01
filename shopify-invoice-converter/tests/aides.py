"""Outils et données partagés par plusieurs fichiers de tests : lignes synthétiques, config de référence, Google Sheet
simulé, vraies factures attendues, analyses synthétiques. Pas un fichier de tests : pytest ne le collecte pas."""
import os
from pathlib import Path

import pytest

from converter.analysis import METHOD_TEMPLATE, Analysis, Candidate
from converter.formats import profiles_from_doc
from converter.models import LineItem
from converter.table_parser import ROLE_ITEM, Line, LineTrace, TableTrace, Word

from stockage.config import load_json


CHAR = 5.0


def L(page, top, *cols, h=8.0):
    """Ligne synthétique : L(1, 100, ("Qté", 300), ("7", 306)) ; un tuple peut contenir plusieurs mots séparés d'un espace."""
    words = []
    for text, x in cols:
        for token in text.split(" "):
            words.append(Word(token, x, x + CHAR * len(token), top, top + h))
            x += CHAR * (len(token) + 1)
    return Line(page, words)


# Facture « type Adidas » : 11 colonnes, en-tête sur 3 lignes, tailles « 40 / 1 » parasites, nombres alignés à droite
ADIDAS = [
    L(1, 10, ("FACTURE adidas France FR58085480069", 300)),
    L(1, 154, ("Numéro", 60), ("Quantité", 294), ("Prix", 487), ("Remise", 532)),
    L(1, 159, ("Position", 17), ("Description de l'Article", 155), ("Taille / Quantité", 371), ("Prix Net", 581),
      ("Montant Net", 630), ("Montant TVA", 700), ("Montant Total", 770)),
    L(1, 164, ("d'Article", 59), ("Totale", 297), ("Catalogue", 476), ("Totale %", 529)),
    L(1, 181, ("Commande client : 1006301752", 20)),
    L(1, 196, ("1", 33), ("LC1068", 62), ("STAN SMITH ADV X VINCENT MILOU FTWW", 103), ("7", 306), ("3913 / 1", 334),
      ("40 / 1", 380), ("4113 / 1", 412), ("42 / 2", 452), ("50,05", 493), ("8,00", 553), ("46,05", 594),
      ("322,34", 655), ("64,47", 730), ("350,35", 805)),
    L(1, 205, ("4223 / 1", 386), ("4423 / 1", 430)),  # la répartition par taille continue sur la ligne suivante
    L(1, 225, ("7", 306), ("Sous-total avant remise", 680), ("350,35", 805)),
]


RULES = load_json("product_rules.json")


MAPPING = load_json("product_type_mapping.json")


COLL = load_json("collections.json")


# Formats de référence des tests (indépendants de config/supplier_formats.json, que l'utilisateur modifie)
TEST_FORMATS = {"formats": [
    {"name": "Facture simple (Qté, PU HT, Total)", "columns": ["qty", "unit_price_net", "total"]},
    {"name": "BL complet (Qté, PU HT, PU Net, Total, Prix public TTC)", "columns": ["qty", "unit_price_gross", "unit_price_net", "total", "public_price"]},
    {"name": "BL (Qté, PU HT, PU Net, Prix public TTC)", "columns": ["qty", "unit_price_gross", "unit_price_net", "public_price"]},
    {"name": "Bon de commande (Qté, PU)", "columns": ["qty", "unit_price_net"]},
]}


PROFILES, _ = profiles_from_doc(TEST_FORMATS)


BL = PROFILES["BL complet (Qté, PU HT, PU Net, Total, Prix public TTC)"]


SAMPLE = """Page 1
BON DE LIVRAISON
Désignation Qté PU
DGK-TEE-0012 DGK TEE BLACK 2M 3 12,00 10,00 30,00 29,90
3760123456789
DGK-TEE-0013 DGK TEE BLACK 3L
3 12,00 10,00 30,00 29,90
DGK-WAL-0001 DGK Wallet Brown 1 20,00 15,00 15,00 39,90
SPI-WHE-0100 Spitfire Wheels Conical Full Wallstreet 99D 56mm 4 30 25 100 59,90
Total HT 175,00
"""


# ----------------------------- Stockage Google Sheets (passerelle simulée) -----------------------------
class FakeGateway:
    description = "Google Sheet « test »"
    url = "https://example.test/sheet"

    def __init__(self):
        self.sheets: dict = {}
        self.writes: list[str] = []
        self.reads = 0

    def read_all(self, names):
        self.reads += 1
        return {n: self.sheets.get(n) for n in names}

    def write(self, name, rows):
        self.writes.append(name)
        self.sheets[name] = [list(r) for r in rows]

    def titles(self):  # migration : onglets présents, dans l'ordre
        return list(self.sheets)

    def rename(self, old, new):
        self.writes.append(f"{old} -> {new}")
        self.sheets = {(new if k == old else k): v for k, v in self.sheets.items()}


def _local():
    from stockage.sources import LocalJsonStore
    from stockage.config import CONFIG_DIR
    return LocalJsonStore(CONFIG_DIR)


def _strip(d):
    return {k: v for k, v in d.items() if not k.startswith("_")}


ROOT = Path(__file__).resolve().parents[2]


INVOICES = Path(os.environ.get("INVOICES_DIR", ROOT / "Factures fournisseurs"))


# facture -> (lignes, unités, total HT imprimé sur la facture, tolérance d'arrondi, fournisseur attendu : chaque facture doit
# être reconnue par le n° de TVA de son fournisseur ; un fournisseur peut avoir plusieurs versions de modèle, ex. VPM v1 / v2)
EXPECTED = {
    "Adidas": (6, 7, 322.34, 0.02, "Adidas"),
    "Carhartt": (8, 13, 430.34, 0.05, "Carhartt WIP"),
    "Encore": (21, 31, 1395.00, 0.02, "Encore"),
    "Santa Cruz": (55, 108, 2223.76, 0.02, "Santa Cruz (Shiner)"),  # sans la ligne « Delivery Charge » (0 €)
    "V7": (9, 31, 560.40, 0.02, "V7"),
    "Vans": (5, 30, 1050.30, 0.02, "Vans (VF France)"),
    "VPM V1": (45, 50, 2718.00, 0.02, "VPM"),  # 2 838 € facturés − 120 € de frais de port (« Shipment »)
    # nouveau format (faux gras, lignes de famille) : 2 820 € facturés − 125 € de frais (« SHP Shipment »)
    "Village PM V2": (40, 52, 2695.00, 0.02, "VPM"),
}


# factures dont la version du modèle est enregistrée par l'utilisateur (assistant) : test ignoré tant qu'elle manque
NEEDS_NEW_VERSION = {"Village PM V2"}


def supplier_of(name: str, templates: dict) -> str:
    """Fournisseur d'un modèle lu (« VPM · v1 » -> « VPM ») ; le nom tel quel pour une lecture sans modèle."""
    return str((templates.get(name) or {}).get("supplier", name))


def skip_until_model_reads(name: str, a, templates: dict) -> None:
    """Ignore le test d'une facture au nouveau format tant qu'aucune version du modèle de son fournisseur ne la lit."""
    if name in NEEDS_NEW_VERSION and (a.chosen is None or a.chosen.name not in templates or not a.items
                                      or supplier_of(a.chosen.name, templates) != EXPECTED[name][-1]):
        pytest.skip(f"{name} : version du modèle {EXPECTED[name][-1]} pour ce format pas encore enregistrée")


def _item(sku, qty=1, pu=10.0, total=None, warnings=None, desc="Produit test"):
    return LineItem(sku=sku, description=desc, qty=qty, unit_price_net=pu,
                    total=round(qty * pu, 2) if total is None else total, warnings=list(warnings or []))


def _analysis(items, text="FACTURE FR58085480069", lines=None, pages=1, dropped=None):
    trace = TableTrace(lines=lines if lines is not None else [LineTrace(1, 100 + n, i.sku, ROLE_ITEM) for n, i in enumerate(items)])
    c = Candidate("Fournisseur", METHOD_TEMPLATE, items, trace, supplier_match=True, fees=list(dropped or []))
    return Analysis(text=text, pages=[[] for _ in range(pages)], candidates=[c], chosen=c)
