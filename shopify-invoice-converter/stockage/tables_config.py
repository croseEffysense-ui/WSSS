"""Tableaux éditables de la configuration métier (listes, tailles, modèles de facture) : validation et tri.
Module pur (sans Streamlit) : l'affichage est dans interface/editeur_config.py ; les fiches (familles, marques,
collections) sont dans fiches_config.py."""
from __future__ import annotations

import pandas as pd

from converter.formats import (
    MAX_COLUMNS, TABLE_FIELDS, entry_version, field_key, is_archived, normalize_label, validate_format, validate_table,
)
from converter.sizes import DOC_SIZES, SIZE_SYSTEMS, size_key, validate_charts

from .fiches_config import ERROR, TAG_AS_COLOR, ColorRow, color_problems
from .sources import DOC_FORMATS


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


def validate_color_rows(df: pd.DataFrame, labels: list[str], ignored: list[str]) -> tuple[list[ColorRow], list[str]]:
    """Tableau éditable des couleurs (color, variants « A ; B », tag) -> (lignes à enregistrer, erreurs bloquantes).

    Lignes vides ignorées ; une variante identique à sa couleur du titre est retirée (sans effet)."""
    rows: list[ColorRow] = []
    errors: list[str] = []
    for _, r in df.iterrows():
        color, tag = _cell(r.get("color")), _cell(r.get("tag"))
        tag = "" if tag == TAG_AS_COLOR else tag
        variants = [v.strip() for v in _cell(r.get("variants")).split(";") if v.strip()]
        if not color:
            if variants or tag:
                errors.append(f"Ligne sans « Couleur dans le titre » ({', '.join(variants) or tag}) : complétez-la ou supprimez-la.")
            continue
        variants = [v for v in variants if v.lower() != color.lower()]
        rows.append(ColorRow(color, variants, tag))
    errors += [p.message for p in color_problems(rows, labels, ignored) if p.level == ERROR]
    return rows, errors


def validate_size_charts(df: pd.DataFrame) -> tuple[list[dict], list[str]]:
    """Tableau éditable (chart, system, from, to) -> (lignes à enregistrer, erreurs)."""
    rows = [
        {"chart": _cell(r.get("chart")), "system": _cell(r.get("system")).upper(), "from": _cell(r.get("from")), "to": _cell(r.get("to"))}
        for _, r in df.iterrows()
    ]
    rows = [r for r in rows if any(r.values())]
    return rows, validate_charts(rows)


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
    # couleurs : variantes et étiquettes sont rangées par couleur du titre, seul l'ordre des lignes change
    if doc_name == "product_rules.json" and section in ("brands", "colors", "title_ignore", "color_labels"):
        return {**data, section: sorted(data.get(section, []), key=_alpha)}
    # Pas de tri des familles de produits : leur ordre décide de la détection (boutons ⬆️⬇️ des fiches)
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
