"""Répartition des produits par type d'article (indicateurs de l'étape 2).

Module pur (aucune dépendance à Streamlit) : regroupe les Product normalisés par Product Type Shopify
(à défaut par type_key), additionne unités, références et valeur d'achat, puis trie par unités décroissantes.
"""
from __future__ import annotations

from dataclasses import dataclass

from .normalizer import Product

UNKNOWN_KEY = ""  # clé de regroupement des articles sans type reconnu
UNKNOWN_LABEL = "Type non reconnu"
UNKNOWN_ICON = "❓"
DEFAULT_ICON = "📦"

# Icône par type_key connu, puis par kind ; une clé ajoutée dans la configuration retombe sur son kind ou sur 📦
ICON_BY_TYPE_KEY = {
    "tee": "👕", "hoodie": "🧥", "jacket": "🧥", "pants": "👖", "shorts": "🩳", "shoes": "👟",
    "cap": "🧢", "beanie": "🧶", "bag": "🎒", "wallet": "👛", "belt": "🪢", "deck": "🛹", "wheels": "🛞",
}
ICON_BY_KIND = {"deck": "🛹", "wheel": "🛞", "apparel": "👕", "cap": "🧢"}


@dataclass
class TypeCount:
    """Une carte de la répartition : un type présent dans la facture (ou les articles non reconnus)."""

    key: str  # Product Type Shopify, ou « key:<type_key> » si le Product Type est vide, ou "" (non reconnu)
    label: str
    icon: str
    units: int = 0  # somme des Qté
    refs: int = 0  # SKU distincts
    value: float = 0.0  # somme cost × qty (même formule que l'indicateur « Valeur d'achat »)
    unknown: bool = False
    shopify_type_missing: bool = False  # famille reconnue mais sans Type Shopify (fiche « 👕 Familles de produits »)


def type_icon(type_key: str, kind: str) -> str:
    """Icône d'un type : par type_key, sinon par kind, sinon 📦."""
    return ICON_BY_TYPE_KEY.get(type_key) or ICON_BY_KIND.get(kind) or DEFAULT_ICON


def type_breakdown(products: list[Product], product_types: list[dict]) -> list[TypeCount]:
    """Répartition par type, triée : non reconnus en tête, puis unités décroissantes, puis libellé.

    La somme des `units` est toujours égale à la somme des Qté des produits (aucun produit n'est écarté).
    """
    labels = {r.get("type_key", ""): r.get("label", "") for r in product_types}
    groups: dict[str, TypeCount] = {}
    skus: dict[str, set[str]] = {}
    for p in products:
        if not p.type_key:
            key, label, icon = UNKNOWN_KEY, UNKNOWN_LABEL, UNKNOWN_ICON
        elif p.product_type:
            key, label, icon = p.product_type, p.product_type, type_icon(p.type_key, p.kind)
        else:
            key, label, icon = f"key:{p.type_key}", labels.get(p.type_key) or p.type_key, type_icon(p.type_key, p.kind)
        group = groups.setdefault(key, TypeCount(key=key, label=label, icon=icon, unknown=not p.type_key,
                                                 shopify_type_missing=bool(p.type_key) and not p.product_type))
        group.units += p.qty
        group.value += (p.cost or 0) * p.qty
        skus.setdefault(key, set()).add(p.sku)
    for key, group in groups.items():
        group.refs = len(skus[key])
    return sorted(groups.values(), key=lambda g: (not g.unknown, -g.units, g.label.lower()))
