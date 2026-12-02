"""Modèles de données partagés entre les modules."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import pandas as pd


@dataclass
class LineItem:
    """Une ligne brute extraite d'une facture / BL / bon de commande."""

    sku: str
    description: str = ""
    qty: int = 0
    unit_price_gross: Optional[float] = None  # PU HT avant remise
    unit_price_net: Optional[float] = None  # PU Net après remise
    total: Optional[float] = None
    public_price: Optional[float] = None  # Prix public TTC
    barcode: str = ""  # Gencod / EAN (toujours conservé en texte)
    size: str = ""  # taille explicite (colonne « Taille / Quantité ») : prioritaire sur la taille lue dans la désignation
    color: str = ""  # couleur explicite (colonne « Couleur ») : prioritaire sur la couleur lue dans la désignation
    warnings: list[str] = field(default_factory=list)


EDITOR_COLUMNS = {
    "sku": "SKU",
    "description": "Description",
    "size": "Taille",
    "color": "Couleur",
    "qty": "Qté",
    "unit_price_gross": "PU HT (brut)",
    "unit_price_net": "PU Net",
    "total": "Total",
    "public_price": "Prix public TTC",
    "barcode": "Barcode",
}
# Alertes d'extraction seules (colonne cachée de l'étape 2) : la colonne « Alertes » y affiche aussi celles de la
# normalisation, qui ne doivent pas être relues comme des alertes de la ligne (elles ne disparaîtraient jamais)
EXTRACTION_ALERTS = "Alertes d'extraction"


def items_to_df(items: list[LineItem]) -> pd.DataFrame:
    """Convertit des LineItem en DataFrame éditable (+ colonne Alertes)."""
    rows = []
    for it in items:
        row = {label: getattr(it, attr) for attr, label in EDITOR_COLUMNS.items()}
        row["Alertes"] = " | ".join(it.warnings)
        rows.append(row)
    return pd.DataFrame(rows, columns=[*EDITOR_COLUMNS.values(), "Alertes"])


def _clean(value, cast=None, default=None):
    if value is None or (isinstance(value, float) and pd.isna(value)) or value is pd.NA:
        return default
    if isinstance(value, str) and not value.strip():
        return default
    return cast(value) if cast else value


def row_sku(row) -> str:
    """SKU d'une ligne du tableau (vide = ligne ignorée par `df_to_items`)."""
    return str(_clean(row.get("SKU"), str, "")).strip()


def df_to_items(df: pd.DataFrame) -> list[LineItem]:
    """Reconstruit des LineItem depuis le DataFrame édité par l'utilisateur (lignes sans SKU ignorées)."""
    alerts = EXTRACTION_ALERTS if EXTRACTION_ALERTS in df.columns else "Alertes"
    items: list[LineItem] = []
    for _, r in df.iterrows():
        sku = row_sku(r)
        if not sku:
            continue
        items.append(
            LineItem(
                sku=sku,
                description=str(_clean(r.get("Description"), str, "")),
                qty=_clean(r.get("Qté"), lambda v: int(float(v)), 0),
                unit_price_gross=_clean(r.get("PU HT (brut)"), float),
                unit_price_net=_clean(r.get("PU Net"), float),
                total=_clean(r.get("Total"), float),
                public_price=_clean(r.get("Prix public TTC"), float),
                barcode=str(_clean(r.get("Barcode"), str, "")).strip(),
                size=str(_clean(r.get("Taille"), str, "")).strip(),
                color=str(_clean(r.get("Couleur"), str, "")).strip(),
                warnings=[w for w in str(_clean(r.get(alerts), str, "")).split(" | ") if w],
            )
        )
    return items
