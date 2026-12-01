"""Tableaux éditables de la configuration métier (Paramètres Shopify → Données métier) : libellés, validation
et tri. Module pur (sans Streamlit) : l'affichage est dans config_ui.py."""
from __future__ import annotations

from typing import Optional

import pandas as pd

from converter.formats import (
    MAX_COLUMNS, TABLE_FIELDS, entry_version, field_key, is_archived, normalize_label, validate_format, validate_table,
)
from converter.sizes import DOC_SIZES, SIZE_SYSTEMS, size_key, validate_charts

from .sources import DOC_FORMATS, VALID_KINDS

KINDS = VALID_KINDS
# Libellés affichés pour le « kind » (le code avant « · » est ce qui est enregistré)
KIND_LABELS = {
    "deck": "deck · Largeur (8.25…)",
    "wheel": "wheel · Dureté + Diamètre (99D, 56mm)",
    "apparel": "apparel · Taille (S, M… ou 28, 30…)",
    "cap": "cap · Taille (S/M, L/XL…)",
    "other": "other · Aucune (sauf taille donnée par la facture)",
}
KIND_HELP = (
    "deck = variante Largeur, wheel = Dureté + Diamètre, apparel = Taille en lettres ou en chiffres, "
    "cap = Taille en lettres, other = pas de variante sauf si la facture donne la taille"
)


def kind_code(value) -> str:
    """« apparel · Taille (…) » ou « apparel » -> « apparel »."""
    return str(value or "").split("·")[0].strip()


# ----------------------------- Validation -----------------------------
def _blank(value) -> bool:
    """Cellule vide : None, NaN ou pd.NA (les tableaux sont en texte, une cellule vide vaut pd.NA)."""
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):  # liste, dict… : jamais « vide » au sens d'une cellule
        return False


def _cell(value) -> str:
    return "" if _blank(value) else str(value).strip()


def text_df(df: pd.DataFrame) -> pd.DataFrame:
    """Toutes les colonnes en texte : un tableau vide serait sinon vu comme numérique (et refuserait le texte)."""
    return df.astype("string")


def clean_list(values, label: str) -> tuple[list[str], list[str]]:
    """Retire vides et doublons (insensible à la casse). Retourne (liste, erreurs)."""
    out: list[str] = []
    seen: set[str] = set()
    errors: list[str] = []
    for v in values:
        if _blank(v):
            continue
        v = str(v).strip()
        if not v:
            continue
        if v.lower() in seen:
            errors.append(f"{label} : doublon « {v} »")
            continue
        seen.add(v.lower())
        out.append(v)
    return out, errors


def validate_types(df: pd.DataFrame) -> tuple[list[dict], list[str]]:
    rules: list[dict] = []
    errors: list[str] = []
    keys: set[str] = set()
    for n, (_, r) in enumerate(df.iterrows(), start=1):
        raw = [str(c).strip().lower() for c in _cell(r.get("keywords")).split(",")]
        keywords = [k for k in raw if k]
        type_key = _cell(r.get("type_key"))
        kind = kind_code(_cell(r.get("kind")))
        label = _cell(r.get("label"))
        size_chart = _cell(r.get("size_chart"))
        if not (keywords or type_key or label):
            continue  # ligne vide
        if not keywords:
            errors.append(f"Ligne {n} : au moins un mot qui identifie le type est requis")
        if not type_key:
            errors.append(f"Ligne {n} : code du type requis")
        elif type_key in keys:
            errors.append(f"Ligne {n} : code du type « {type_key} » en double")
        keys.add(type_key)
        if kind not in KINDS:
            errors.append(f"Ligne {n} : choisissez les variantes créées parmi {KINDS}")
        rules.append({"keywords": keywords, "type_key": type_key, "kind": kind, "label": label,
                      **({"size_chart": size_chart} if size_chart else {})})
    return rules, errors


def validate_size_charts(df: pd.DataFrame) -> tuple[list[dict], list[str]]:
    """Tableau éditable (chart, system, from, to) -> (lignes à enregistrer, erreurs)."""
    rows = [
        {"chart": _cell(r.get("chart")), "system": _cell(r.get("system")).upper(), "from": _cell(r.get("from")), "to": _cell(r.get("to"))}
        for _, r in df.iterrows()
    ]
    rows = [r for r in rows if any(r.values())]
    return rows, validate_charts(rows)


def validate_mapping(df: pd.DataFrame) -> tuple[dict[str, str], list[str]]:
    mapping: dict[str, str] = {}
    errors: list[str] = []
    for n, (_, r) in enumerate(df.iterrows(), start=1):
        key = _cell(r.get("type_key"))
        val = _cell(r.get("product_type"))
        if not key:
            if val:
                errors.append(f"Ligne {n} : type_key manquant")
            continue
        if key in mapping:
            errors.append(f"type_key « {key} » en double")
        mapping[key] = val
    return mapping, errors


def _collection_pairs(df: Optional[pd.DataFrame], key_col: str, what: str, allowed: list[str]) -> tuple[dict, list[str]]:
    """Lignes (clé, collection) -> {clé: collection | [collections]} ; plusieurs lignes par clé permises."""
    out: dict = {}
    errors: list[str] = []
    seen: set[tuple[str, str]] = set()
    for _, r in (df if df is not None else pd.DataFrame()).iterrows():
        key, coll = _cell(r.get(key_col)), _cell(r.get("collection"))
        if not key and not coll:
            continue
        if not key or not coll:
            errors.append(f"Association {what} → collection incomplète")
        elif coll not in allowed:
            errors.append(f"« {coll} » n'est pas dans la liste de vos collections (orthographe exacte requise)")
        elif (key.lower(), coll) in seen:
            errors.append(f"« {key} » → « {coll} » en double")
        else:
            seen.add((key.lower(), coll))
            out[key] = coll if key not in out else [*([out[key]] if isinstance(out[key], str) else out[key]), coll]
    return out, errors


def validate_collections(
    allowed_df: pd.DataFrame, by_df: pd.DataFrame, brand_df: Optional[pd.DataFrame] = None
) -> tuple[dict, list[str]]:
    """Liste des collections + associations type → collection(s) et marque → collection(s)."""
    allowed, errors = clean_list(allowed_df["Collection"], "Collections autorisées")
    by_type, e1 = _collection_pairs(by_df, "type_key", "type", allowed)
    by_brand, e2 = _collection_pairs(brand_df, "brand", "marque", allowed)
    return {"allowed": allowed, "by_type_key": by_type, "by_brand": by_brand}, errors + e1 + e2


FORMAT_COLUMNS = [f"Colonne {i}" for i in range(1, MAX_COLUMNS + 1)]


def validate_formats(df: pd.DataFrame) -> tuple[list[dict], list[str]]:
    """Tableau éditable (name, Colonne 1..N, notes) -> (formats à enregistrer, erreurs)."""
    formats: list[dict] = []
    errors: list[str] = []
    names: set[str] = set()
    for n, (_, r) in enumerate(df.iterrows(), start=1):
        name, notes = _cell(r.get("name")), _cell(r.get("notes"))
        labels = [_cell(r.get(c)) for c in FORMAT_COLUMNS]
        columns = [field_key(lb) or lb.lower() for lb in labels if lb]  # cases vides ignorées : l'ordre reste celui de lecture
        if not (name or columns or notes):
            continue  # ligne vide
        errors += [f"Ligne {n} : {e}" for e in validate_format(name, columns)]
        if name:
            if name.lower() in names:
                errors.append(f"Ligne {n} : fournisseur « {name} » en double")
            names.add(name.lower())
        formats.append({"name": name, "columns": columns, "notes": notes})
    return formats, errors


def validate_templates(df: pd.DataFrame) -> tuple[list[dict], list[str]]:
    """Tableau éditable (name, match, un en-tête par champ, notes) -> (modèles par en-têtes à enregistrer, erreurs)."""
    templates: list[dict] = []
    errors: list[str] = []
    names: set[tuple[str, int]] = set()
    for n, (_, r) in enumerate(df.iterrows(), start=1):
        name, match, notes = _cell(r.get("name")), _cell(r.get("match")), _cell(r.get("notes"))
        version_text, label, archived = _cell(r.get("version")), _cell(r.get("version_label")), _cell(r.get("archived"))
        system, chart = _cell(r.get("size_system")).upper(), _cell(r.get("size_chart"))
        vendor, dtype = _cell(r.get("default_vendor")), _cell(r.get("default_type"))
        table = {fld: _cell(r.get(label)) for fld, label in TABLE_FIELDS.items() if _cell(r.get(label))}
        if not (name or table or match or notes):
            continue  # ligne vide
        errors += [f"Modèle {n} : {e}" for e in validate_table(name, table)]
        if system and system not in SIZE_SYSTEMS:
            errors.append(f"Modèle {n} : système de tailles « {system} » inconnu (vide = FR/EU, ou {', '.join(SIZE_SYSTEMS)})")
        version = entry_version({"version": version_text})
        if not version:
            errors.append(f"Modèle {n} : n° de version « {version_text} » illisible (un nombre entier : 1, 2, 3…)")
        if name:
            if (name.lower(), version) in names:
                errors.append(f"Modèle {n} : fournisseur « {name} »" + (f" version {version}" if version > 1 else "") + " en double")
            names.add((name.lower(), version))
        entry = {"name": name, "table": table, "match": match}
        entry.update({k: v for k, v in (("size_system", system), ("size_chart", chart),
                                        ("default_vendor", vendor), ("default_type", dtype)) if v})
        if version > 1:
            entry["version"] = version
        if label:
            entry["version_label"] = label
        if is_archived({"archived": archived}):
            entry["archived"] = True
        templates.append({**entry, "notes": notes})
    return templates, errors


def _alpha(text) -> str:
    """Clé de tri alphabétique : sans accents ni casse (« Éclair » se range avec « eclair »)."""
    return normalize_label(text)


def sort_section(doc_name: str, data: dict, section: str = "") -> dict:
    """Copie de `data` avec les éléments de la section triés par ordre alphabétique."""
    if doc_name == "product_rules.json" and section in ("brands", "colors", "title_ignore"):
        return {**data, section: sorted(data.get(section, []), key=_alpha)}
    if doc_name == "product_rules.json" and section == "product_types":
        return {**data, "product_types": sorted(data.get("product_types", []), key=lambda r: _alpha(r.get("type_key", "")))}
    if doc_name == "product_type_mapping.json":
        meta = {k: v for k, v in data.items() if k.startswith("_")}
        return {**meta, **dict(sorted(((k, v) for k, v in data.items() if not k.startswith("_")), key=lambda kv: _alpha(kv[0])))}
    if doc_name == "collections.json":
        def by_key(mapping: dict) -> dict:
            return {k: (v if isinstance(v, str) else sorted(v, key=_alpha))
                    for k, v in sorted(mapping.items(), key=lambda kv: _alpha(kv[0]))}
        return {
            **data,
            "allowed": sorted(data.get("allowed", []), key=_alpha),
            "by_type_key": by_key(data.get("by_type_key", {})),
            "by_brand": by_key(data.get("by_brand", {})),
        }
    if doc_name == DOC_FORMATS:
        return {**data, "formats": sorted(data.get("formats", []), key=lambda f: _alpha(f.get("name", "")))}
    if doc_name == DOC_SIZES:
        def size_order(r: dict) -> tuple:
            key = size_key(r.get("from", ""))
            try:
                number = float(key)
            except ValueError:
                number = float("inf")
            return _alpha(r.get("chart", "")), str(r.get("system", "")), number, key
        return {**data, "charts": sorted(data.get("charts", []), key=size_order)}
    raise ValueError(f"Tri non prévu pour {doc_name} / {section}")
