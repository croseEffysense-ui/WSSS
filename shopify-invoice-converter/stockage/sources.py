"""Stockage de la configuration : fichiers JSON locaux OU Google Sheets.

Les « documents » de config (product_rules.json, product_type_mapping.json, collections.json…)
sont exposés via la même interface `ConfigStore` (load/save/refresh). Avec Google Sheets, la config
est rangée en onglets-tables faciles à éditer à la main, un par objet manipulé (voir SHEET_COLUMNS) :
un même onglet peut alimenter plusieurs documents (Types de produits : règles, Type Shopify, collections).
L'ancien format (un onglet par morceau de document, en-têtes anglais) est encore lu, détecté automatiquement,
mais n'est plus écrit (migration : stockage/migration.py).

Ce module n'importe NI Streamlit NI le reste du projet (testable isolément) ; `gspread` n'est
importé que si Google Sheets est réellement configuré.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Mapping, Optional, Protocol

from converter.formats import (
    LIST_OPTIONS, TABULAR_OPTIONS, TEXT_OPTIONS, VERSION_FIELDS, columns_from_text, columns_to_text, entry_version, is_archived,
    reference_to_text, table_from_text, table_to_text, template_options,
)
from converter.sizes import DOC_SIZES, SIZE_SYSTEMS

log = logging.getLogger("converter.storage")
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

DOC_RULES = "product_rules.json"
DOC_MAPPING = "product_type_mapping.json"
DOC_COLLECTIONS = "collections.json"
DOC_FORMATS = "supplier_formats.json"
DOC_SCORES = "scores.json"  # records du mini-jeu du bandeau (stockage/records.py)

# Nos identifiants (Wall Street) : jamais proposés comme ceux d'un fournisseur. Valeur par défaut pour les
# configurations créées avant ce réglage (ligne « own_identifiers » absente de l'onglet settings).
DEFAULT_OWN_IDENTIFIERS = ["FR71419568217", "wallstreetskateshop.com"]

VALID_KINDS = ["deck", "wheel", "apparel", "cap", "other"]

# Étiquettes couleur proposées (Tags du CSV, filtres de la boutique) : noms français grand public. Valeur par défaut
# tant que la ligne « Étiquettes couleur » de l'onglet Réglages n'existe pas ; modifiable dans la vue Couleurs.
DEFAULT_COLOR_LABELS = ["Noir", "Blanc", "Gris", "Rouge", "Bleu", "Bleu marine", "Vert", "Kaki", "Jaune", "Orange",
                        "Marron", "Beige", "Crème", "Écru", "Rose", "Violet", "Multicolore"]

# Listes dans une cellule (collections, mots reconnus, réglages) : point-virgule. Pas la virgule : elle apparaît dans
# des noms de collections (« Protection de Skate (Genou, Poigné, etc) ») et dans les tailles (« 3,5 »).
LIST_SEP = " ; "

# ============================ Onglets du Sheet (format actuel) ============================
T_TYPES, T_BRANDS, T_COLLECTIONS, T_COLORS, T_SETTINGS = "Types de produits", "Marques", "Collections", "Couleurs", "Réglages"
T_FORMATS, T_SIZES, T_SCORES = "Modèles de facture", "Tailles", "Records du jeu"

# En-têtes français des options avancées d'un modèle (formats.py : TEXT_OPTIONS, LIST_OPTIONS)
_OPTION_HEADERS = {
    "size_layout": "Disposition des tailles", "sku_prefix": "Préfixe SKU", "decimal": "Séparateur décimal",
    "total_label": "Libellé du total", "units_label": "Libellé des unités", "item_layout": "Disposition des articles",
    "size_pattern": "Taille dans la désignation", "ignore_lines": "Lignes ignorées",
    "page_break_labels": "Libellés de report de page", "forced_checks": "Contrôles forcés",
    "single_word": "Colonnes d'un seul mot",
    # modèles tableur (CSV / XLSX) : colonnes facultatives, vides pour les modèles PDF
    "source": "Type de fichier", "sheet": "Feuille", "header_row": "Ligne d'en-tête", "csv_sep": "Séparateur CSV",
    "headers": "Colonnes du fichier",
}
assert set(_OPTION_HEADERS) == {*TEXT_OPTIONS, *LIST_OPTIONS}  # garde-fou : chaque option a son en-tête
# options des modèles PDF (ordre historique des colonnes) ; celles des modèles tableur viennent en fin d'onglet
_BASE_OPTIONS = [k for k in (*TEXT_OPTIONS, *LIST_OPTIONS) if k not in TABULAR_OPTIONS]

# Onglet -> colonnes : clé interne -> en-tête de la ligne 1, dans l'ordre d'écriture. L'ordre dans le Sheet est libre ;
# à la lecture, l'en-tête est reconnu sans tenir compte des majuscules, accents et espaces, et la clé interne
# (ancien nom anglais) est aussi acceptée.
SHEET_COLUMNS: dict[str, dict[str, str]] = {
    T_TYPES: {"label": "Mot du titre", "type_key": "Code", "keywords": "Mots reconnus", "kind": "Variantes",
              "size_chart": "Tableau de tailles", "product_type": "Type Shopify", "collections": "Collections"},
    T_BRANDS: {"brand": "Marque", "collections": "Collections", "detected": "Cherchée dans les factures"},
    T_COLLECTIONS: {"collection": "Collection"},
    T_COLORS: {"color": "Couleur", "variants": "Aussi écrite sur les factures", "tag": "Étiquette boutique"},
    T_SETTINGS: {"key": "Réglage", "value": "Valeur"},
    T_FORMATS: {"name": "Fournisseur", "columns": "Colonnes (ancien modèle)", "notes": "Notes", "match": "Identifiant",
                "table": "En-têtes", "size_system": "Système de tailles", "size_chart": "Tableau de tailles",
                "default_vendor": "Marque par défaut", "default_type": "Type par défaut", "logo": "Logo",
                **{k: _OPTION_HEADERS[k] for k in _BASE_OPTIONS}, "reference": "Totaux de référence",
                "version": "Version", "version_label": "Libellé de version", "created": "Créée le", "archived": "Archivée",
                **{k: _OPTION_HEADERS[k] for k in TABULAR_OPTIONS}},
    T_SIZES: {"chart": "Tableau", "system": "Système", "from": "Taille d'origine", "to": "Taille FR"},
    T_SCORES: {"pseudo": "Pseudo", "score": "Score", "date": "Date"},  # records du mini-jeu, partagés par l'équipe
}
# Colonnes facultatives (clés internes) : vides si absentes du Sheet, toujours écrites
_OPTIONAL_KEYS: dict[str, list[str]] = {
    T_TYPES: ["size_chart"],
    T_BRANDS: ["detected"],  # vide = oui ; « non » = marque fixée par un modèle, pas cherchée dans les désignations
    T_COLORS: ["variants", "tag"],  # vide = couleur lue et écrite telle quelle, étiquette = la couleur elle-même
    T_FORMATS: [k for k in SHEET_COLUMNS[T_FORMATS] if k not in ("name", "columns", "notes")],
}
# Onglet -> en-têtes obligatoires / facultatifs (messages d'erreur, diagnostic)
SHEET_SCHEMAS: dict[str, list[str]] = {
    tab: [h for k, h in cols.items() if k not in _OPTIONAL_KEYS.get(tab, [])] for tab, cols in SHEET_COLUMNS.items()}
SHEET_OPTIONAL: dict[str, list[str]] = {tab: [SHEET_COLUMNS[tab][k] for k in keys] for tab, keys in _OPTIONAL_KEYS.items()}
DOC_SHEETS: dict[str, list[str]] = {
    DOC_RULES: [T_BRANDS, T_COLORS, T_TYPES, T_SETTINGS],
    DOC_MAPPING: [T_TYPES],
    DOC_COLLECTIONS: [T_COLLECTIONS, T_TYPES, T_BRANDS],
    DOC_FORMATS: [T_FORMATS],
    DOC_SIZES: [T_SIZES],
    DOC_SCORES: [T_SCORES],
}
ALL_SHEETS = list(SHEET_COLUMNS)
# Lignes de l'onglet Réglages : clé interne -> libellé de la colonne « Réglage » (clé interne acceptée à la lecture)
SETTING_LABELS = {"title_ignore": "Mots retirés des titres", "sized_numeric_kinds": "Types à tailles numériques",
                  "own_identifiers": "Nos identifiants", "color_labels": "Étiquettes couleur",
                  "color_tag": "Étiquette couleur dans les Tags"}
# Listes déroulantes posées à la création d'un onglet (confort d'édition, non bloquantes)
DROPDOWNS: dict[str, dict[str, list[str]]] = {
    T_TYPES: {"kind": VALID_KINDS}, T_BRANDS: {"detected": ["oui", "non"]}, T_SIZES: {"system": SIZE_SYSTEMS},
    T_FORMATS: {"archived": ["oui"]},
}
FORMAT_NEW, FORMAT_OLD, FORMAT_EMPTY = "nouveau", "ancien", "vide"
OLD_FORMAT_MESSAGE = ("Le Google Sheet est encore à l'ancien format (onglets brands, product_types, type_mapping…) : "
                      "l'application le lit mais n'y enregistre plus la configuration. Faites migrer le Sheet "
                      "(python -m stockage.migration --sheet, voir README « Migrer le Google Sheet »), puis recommencez.")

# ============================ Ancien format (lu, jamais écrit sauf les records) ============================
# Onglet -> colonnes attendues (l'ordre dans le Sheet est libre, les noms comptent)
LEGACY_SHEET_SCHEMAS: dict[str, list[str]] = {
    "brands": ["brand"],
    "colors": ["color"],
    "product_types": ["keywords", "type_key", "kind", "label"],
    "settings": ["key", "value"],
    "type_mapping": ["type_key", "product_type"],
    "collections_allowed": ["collection"],
    "collections_by_type": ["type_key", "collection"],
    "collections_by_brand": ["brand", "collection"],
    "title_ignore": ["word"],
    "supplier_formats": ["name", "columns", "notes"],
    "size_conversions": ["chart", "system", "from", "to"],
    "scores": ["pseudo", "score", "date"],  # records du mini-jeu, partagés par l'équipe
}
# Colonnes facultatives : lues si présentes (Sheets créés avant leur ajout), toujours écrites
LEGACY_SHEET_OPTIONAL: dict[str, list[str]] = {
    "product_types": ["size_chart"],
    "supplier_formats": ["match", "table", "size_system", "size_chart", "default_vendor", "default_type", "logo",
                         *_BASE_OPTIONS, "reference",  # options facultatives des modèles (formats.py)
                         *VERSION_FIELDS,  # versions d'un modèle : n°, libellé, date de création, archivée (« oui »)
                         *TABULAR_OPTIONS],  # modèles tableur : type de fichier, feuille, ligne d'en-tête…
}
LEGACY_DOC_SHEETS: dict[str, list[str]] = {
    DOC_RULES: ["brands", "colors", "product_types", "settings", "title_ignore"],
    DOC_MAPPING: ["type_mapping"],
    DOC_COLLECTIONS: ["collections_allowed", "collections_by_type", "collections_by_brand"],
    DOC_FORMATS: ["supplier_formats"],
    DOC_SIZES: ["size_conversions"],
    DOC_SCORES: ["scores"],
}
LEGACY_SHEETS = list(LEGACY_SHEET_SCHEMAS)
SIZE_KEYS, SCORE_KEYS = ["chart", "system", "from", "to"], ["pseudo", "score", "date"]


class StorageError(OSError):
    """Erreur de stockage avec message lisible (sous-classe d'OSError : gérée comme une erreur d'E/S)."""


class ConfigStore(Protocol):
    description: str
    url: Optional[str]

    def load(self, name: str) -> dict: ...
    def save(self, name: str, data: dict) -> None: ...
    def refresh(self) -> None: ...


# ============================ Backend local (JSON) ============================
class LocalJsonStore:
    url: Optional[str] = None

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.description = f"Fichiers JSON locaux ({self.directory.name}/)"

    def load(self, name: str) -> dict:
        path = self.directory / name
        try:
            with path.open(encoding="utf-8") as fh:
                data = json.load(fh)
                return data
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"Fichier de configuration introuvable : {path}") from exc
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON invalide dans {path.name} (ligne {exc.lineno}) : {exc.msg}") from exc

    def save(self, name: str, data: dict) -> None:
        """Écriture atomique (fichier temporaire + os.replace)."""
        path = self.directory / name
        fd, tmp = tempfile.mkstemp(dir=self.directory, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            os.replace(tmp, path)
            log.info("Config locale enregistrée : %s", path)
        except OSError as exc:
            if os.path.exists(tmp):
                os.remove(tmp)
            log.error("Écriture impossible de %s : %s", path, exc)
            raise StorageError(f"Impossible d'écrire {path.name} : {exc}") from exc

    def refresh(self) -> None:  # rien à rafraîchir : lecture directe du disque
        return None


# ============================ Conversions document <-> onglets ============================
Rows = list[list[str]]


def _norm(rows: Rows) -> Rows:
    """Retire cellules/lignes vides de fin (l'API Google les omet) pour comparer proprement."""
    out: Rows = []
    for r in rows:
        r = [str(c) for c in r]
        while r and r[-1] == "":
            r.pop()
        out.append(r)
    while out and not out[-1]:
        out.pop()
    return out


def header_key(text: Any) -> str:
    """En-tête ou libellé comparable : sans accents, majuscules, « _ » ni espaces en trop (« Mots  Reconnus » = « mots reconnus »)."""
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    return " ".join(text.lower().replace("_", " ").split())


def _columns(sheet: str) -> tuple[dict[str, str], list[str], list[str]]:
    """(clé interne -> en-tête, clés obligatoires, clés facultatives) d'un onglet, du format actuel ou de l'ancien."""
    if sheet in SHEET_COLUMNS:
        cols, optional = SHEET_COLUMNS[sheet], _OPTIONAL_KEYS.get(sheet, [])
        return cols, [k for k in cols if k not in optional], list(optional)
    if sheet in LEGACY_SHEET_SCHEMAS:  # ancien format : en-tête = clé interne
        required, optional = LEGACY_SHEET_SCHEMAS[sheet], LEGACY_SHEET_OPTIONAL.get(sheet, [])
        return {k: k for k in (*required, *optional)}, list(required), list(optional)
    raise StorageError(f"Onglet inconnu de l'application : « {sheet} »")


def read_table(rows: Rows, sheet: str) -> list[dict[str, str]]:
    """Lit un onglet en enregistrements (clés internes) ; tolère l'ordre libre des colonnes et colonnes en plus."""
    if not rows:
        return []
    cols, required, optional = _columns(sheet)
    header = [header_key(c) for c in rows[0]]
    idx: dict[str, int] = {}
    for key in (*required, *optional):
        names = (header_key(cols[key]), header_key(key))  # en-tête français ou ancien nom anglais
        found = next((i for i, h in enumerate(header) if h in names), None)
        if found is not None:
            idx[key] = found
        elif key in required:
            raise StorageError(
                f"Onglet « {sheet} » : colonne « {cols[key]} » introuvable "
                f"(en-tête attendu : {', '.join(cols[k] for k in required)})."
            )
    out = []
    for r in rows[1:]:
        rec = {col: (str(r[i]).strip() if i < len(r) else "") for col, i in idx.items()}
        if any(rec.values()):
            out.append({**{c: "" for c in optional}, **rec})
    return out


def detect_format(sheets: Mapping[str, Optional[Rows]]) -> str:
    """Format d'un Sheet d'après ses onglets non vides : le format actuel l'emporte dès qu'un de ses onglets existe."""
    if any(sheets.get(s) for s in ALL_SHEETS):
        return FORMAT_NEW
    if any(sheets.get(s) for s in LEGACY_SHEETS):
        return FORMAT_OLD
    return FORMAT_EMPTY


def describe_columns(fmt: str = FORMAT_NEW) -> str:
    """Colonnes exactes attendues, onglet par onglet (messages d'erreur et diagnostic)."""
    if fmt == FORMAT_OLD:
        return "; ".join(f"{k} = {', '.join(v)}" for k, v in LEGACY_SHEET_SCHEMAS.items())
    return "; ".join(f"{tab} = {', '.join(SHEET_SCHEMAS[tab])}"
                     + (f" (facultatives : {', '.join(SHEET_OPTIONAL[tab])})" if SHEET_OPTIONAL.get(tab) else "")
                     for tab in ALL_SHEETS)


def _split(value: str) -> list[str]:
    return [p.strip() for p in value.split(",") if p.strip()]


def _split_list(value: str) -> list[str]:
    """Liste d'une cellule du format actuel : « A ; B » (la virgule fait partie de la valeur)."""
    return [p.strip() for p in str(value or "").split(";") if p.strip()]


def _split_codes(value: str) -> list[str]:
    """Liste de codes ou de mots sans virgule possible (mots reconnus, réglages) : « ; » ou « , » acceptés."""
    return [p.strip() for p in re.split(r"[;,]", str(value or "")) if p.strip()]


def _as_list(value) -> list[str]:
    """Collection(s) d'une association : texte seul ou liste."""
    return [value] if isinstance(value, str) else [str(v) for v in (value or [])]


def _is_no(value: str) -> bool:
    return header_key(value) in {"non", "no", "false", "faux", "0"}


def _grouped(records: list[dict[str, str]], key: str) -> dict:
    """Une ligne par (clé, collection) -> {clé: collection} ou {clé: [collections]} si plusieurs."""
    out: dict = {}
    for r in records:
        k, coll = r[key], r["collection"]
        if not (k and coll):
            continue
        if k not in out:
            out[k] = coll
        else:
            out[k] = [*([out[k]] if isinstance(out[k], str) else out[k]), coll]
    return out


def _ungrouped(mapping: Mapping) -> list[list[str]]:
    rows: list[list[str]] = []
    for k, v in mapping.items():
        for coll in ([v] if isinstance(v, str) else list(v or [])):
            rows.append([k, coll])
    return rows


def _version_fields(row: Mapping[str, str]) -> dict:
    """Cellules de version d'une ligne de modèle -> champs JSON (absents si vides : version 1, non archivée)."""
    out: dict = {}
    if row["version"].strip():
        n = entry_version({"version": row["version"]})
        out["version"] = n if n else row["version"].strip()  # illisible : gardé tel quel, signalé par formats_from_doc
    out.update({k: row[k].strip() for k in ("version_label", "created") if row[k].strip()})
    if is_archived({"archived": row["archived"]}):
        out["archived"] = True
    return out


def _version_cells(entry: Mapping) -> list[str]:
    version = entry.get("version")
    return [str(version) if version not in (None, "", 1) else "", str(entry.get("version_label") or ""),
            str(entry.get("created") or ""), "oui" if is_archived(dict(entry)) else ""]


def _formats_from_records(records: list[dict[str, str]]) -> dict:
    """Lignes de modèles de facture (clés internes, l'un ou l'autre format) -> document supplier_formats."""
    formats = []
    for r in records:
        if not r["name"]:
            continue
        entry: dict = {"name": r["name"]}
        if r["table"]:  # modèle par en-têtes
            entry.update(table=table_from_text(r["table"]), match=r["match"])
            entry.update({k: r[k] for k in ("size_system", "size_chart", "default_vendor", "default_type") if r[k]})
            entry.update(template_options({k: r[k] for k in (*TEXT_OPTIONS, *LIST_OPTIONS, "reference")}))
            entry.update(_version_fields(r))
        else:
            entry["columns"] = columns_from_text(r["columns"])
        if r["logo"]:  # fichier du logo dans assets/logos/ (facultatif)
            entry["logo"] = r["logo"]
        entry["notes"] = r["notes"]
        formats.append(entry)
    return {"formats": formats}


def _format_cells(f: Mapping) -> list[str]:
    """Cellules d'une ligne de modèle de facture, dans l'ordre des colonnes (identique dans les deux formats)."""
    return [f.get("name", ""), columns_to_text(f.get("columns", [])), f.get("notes", ""), f.get("match", ""),
            table_to_text(f.get("table") or {}), f.get("size_system", ""), f.get("size_chart", ""),
            f.get("default_vendor", ""), f.get("default_type", ""), f.get("logo", ""),
            *(_option_cell(f, k) for k in _BASE_OPTIONS), reference_to_text(f.get("reference") or {}), *_version_cells(f),
            *(_option_cell(f, k) for k in TABULAR_OPTIONS)]


def _option_cell(f: Mapping, key: str) -> str:
    """Cellule d'une option : texte, ou liste séparée par « ; »."""
    return " ; ".join(f.get(key) or []) if key in LIST_OPTIONS else str(f.get(key) or "")


def _settings(records: list[dict[str, str]]) -> dict[str, str]:
    """Onglet Réglages -> {clé interne: valeur} ; libellé français ou clé interne acceptés, réglage inconnu gardé tel quel."""
    names = {header_key(k): k for k in SETTING_LABELS} | {header_key(v): k for k, v in SETTING_LABELS.items()}
    return {names.get(header_key(r["key"]), r["key"]): r["value"] for r in records if r["key"]}


def _color_fields(records: list[dict[str, str]], settings: Mapping[str, str]) -> dict:
    """Onglet Couleurs (variantes, étiquette) et réglages des étiquettes -> clés color_* du document des règles.

    Seules les valeurs qui diffèrent du défaut sont écrites : un document sans ces clés (ancien format, JSON d'avant
    les variantes) fait l'aller-retour à l'identique."""
    out: dict = {}
    variants = {r["color"]: _split_list(r["variants"]) for r in records if r["color"] and _split_list(r["variants"])}
    tags = {r["color"]: r["tag"] for r in records if r["color"] and r["tag"]}
    labels = _split_list(settings.get("color_labels", LIST_SEP.join(DEFAULT_COLOR_LABELS)))
    if variants:
        out["color_variants"] = variants
    if tags:
        out["color_tags"] = tags
    if labels != DEFAULT_COLOR_LABELS:
        out["color_labels"] = labels
    if _is_no(settings.get("color_tag", "oui")):
        out["color_tag"] = False
    return out


def _color_rows(rules: Mapping) -> list[list[str]]:
    """Onglet Couleurs : une ligne par couleur du titre, avec ses variantes (« ; ») et son étiquette."""
    variants, tags = rules.get("color_variants") or {}, rules.get("color_tags") or {}
    return [[c, LIST_SEP.join(_as_list(variants.get(c))), str(tags.get(c) or "")] for c in rules.get("colors", [])]


def _is_rule(r: Mapping[str, str]) -> bool:
    """Ligne de Types de produits qui est une règle de détection. Une ligne avec seulement un Code (et un Type Shopify
    ou des collections) garde une association sans règle : rien n'est perdu, mais rien n'est détecté."""
    return bool(r["keywords"] or r["kind"] or r["label"] or r["size_chart"])


def sheets_to_doc(name: str, sheets: Mapping[str, Rows]) -> dict:
    """Reconstruit un document de config à partir des onglets (format actuel ou ancien, détecté automatiquement)."""
    if detect_format(sheets) == FORMAT_OLD:
        return _legacy_sheets_to_doc(name, sheets)
    t = lambda s: read_table(list(sheets.get(s) or []), s)  # noqa: E731
    if name == DOC_RULES:
        settings = _settings(t(T_SETTINGS))
        return {
            "brands": [r["brand"] for r in t(T_BRANDS) if r["brand"] and not _is_no(r["detected"])],
            "colors": [r["color"] for r in t(T_COLORS) if r["color"]],
            **_color_fields(t(T_COLORS), settings),
            "product_types": [
                {
                    "keywords": [k.lower() for k in _split_codes(r["keywords"])],
                    "type_key": r["type_key"],
                    "kind": r["kind"] or "other",
                    "label": r["label"],
                    **({"size_chart": r["size_chart"]} if r["size_chart"] else {}),
                }
                for r in t(T_TYPES)
                if r["type_key"] and _is_rule(r)
            ],
            "sized_numeric_kinds": _split_codes(settings.get("sized_numeric_kinds", "apparel")),
            "own_identifiers": _split_codes(settings.get("own_identifiers", LIST_SEP.join(DEFAULT_OWN_IDENTIFIERS))),
            "title_ignore": _split_list(settings.get("title_ignore", "")),
        }
    if name == DOC_MAPPING:
        mapping: dict = {}
        for r in t(T_TYPES):
            if r["type_key"] and (r["product_type"] or r["type_key"] not in mapping):  # code en double : valeur non vide
                mapping[r["type_key"]] = r["product_type"]
        return mapping
    if name == DOC_COLLECTIONS:
        return {
            "allowed": [r["collection"] for r in t(T_COLLECTIONS) if r["collection"]],
            "by_type_key": _grouped([{"type_key": r["type_key"], "collection": c}
                                     for r in t(T_TYPES) for c in _split_list(r["collections"])], "type_key"),
            "by_brand": _grouped([{"brand": r["brand"], "collection": c}
                                  for r in t(T_BRANDS) for c in _split_list(r["collections"])], "brand"),
        }
    if name == DOC_FORMATS:
        return _formats_from_records(t(T_FORMATS))
    if name == DOC_SIZES:
        return {"charts": [{k: r[k] for k in SIZE_KEYS} for r in t(T_SIZES) if r["chart"]]}
    if name == DOC_SCORES:
        return {"scores": [{k: r[k] for k in SCORE_KEYS} for r in t(T_SCORES) if r["pseudo"] or r["score"]]}
    raise StorageError(f"Document de configuration inconnu : {name}")


def _type_rows(rules: Mapping, mapping: Mapping, collections: Mapping) -> list[list[str]]:
    """Onglet Types de produits : une ligne par règle, dans l'ordre de détection, avec son Type Shopify et ses
    collections ; puis les codes qui n'ont qu'un Type Shopify ou des collections (sans règle), pour ne rien perdre."""
    by_type = collections.get("by_type_key", {}) or {}
    mapping = {k: v for k, v in mapping.items() if not str(k).startswith("_")}
    rows: list[list[str]] = []
    done: set[str] = set()

    def linked(key: str) -> list[str]:  # Type Shopify et collections : sur la première ligne du code seulement
        if key in done:
            return ["", ""]
        done.add(key)
        return [str(mapping.get(key) or ""), LIST_SEP.join(_as_list(by_type.get(key)))]

    for r in rules.get("product_types", []):
        key = str(r.get("type_key", ""))
        rows.append([str(r.get("label", "") or ""), key, LIST_SEP.join(r.get("keywords", [])), r.get("kind") or "other",
                     str(r.get("size_chart", "") or ""), *linked(key)])
    for key in [*mapping, *by_type]:
        if key not in done:
            rows.append(["", key, "", "", "", *linked(key)])
    return rows


def _brand_rows(rules: Optional[Mapping], collections: Mapping) -> list[list[str]]:
    """Onglet Marques : les marques cherchées (liste brands) avec leurs collections, puis les marques qui n'ont que des
    collections (fixées par un modèle : « non »). Même rapprochement que fiches_config.brands_from_docs."""
    by_brand = collections.get("by_brand", {}) or {}
    rows: list[list[str]] = []
    used: set[str] = set()
    for b in (rules or {}).get("brands", []):
        key = b if b in by_brand and b not in used else next(
            (k for k in by_brand if k.lower() == b.lower() and k not in used), "")
        if key:
            used.add(key)
        rows.append([b, LIST_SEP.join(_as_list(by_brand.get(key))) if key else "", ""])
    for k, v in by_brand.items():
        if k not in used:  # sans document des règles (onglet construit seul) : cherchée ou non, inconnu
            rows.append([k, LIST_SEP.join(_as_list(v)), "non" if rules is not None else ""])
    return rows


def _sheet(tab: str, records: list[list[str]]) -> Rows:
    """En-tête français + lignes, en texte, sans cellules vides de fin (comme les renvoie l'API Google)."""
    out: Rows = [list(SHEET_COLUMNS[tab].values())]
    for row in records:
        row = [str(c) for c in row]
        while row and row[-1] == "":
            row.pop()
        out.append(row)
    return out


def docs_to_sheets(docs: Mapping[str, Mapping]) -> dict[str, Rows]:
    """Onglets des documents fournis. Un onglet partagé (Types de produits, Marques) est construit avec tous les
    documents fournis qui l'alimentent ; un document absent laisse ses colonnes vides."""
    unknown = [d for d in docs if d not in DOC_SHEETS]
    if unknown:
        raise StorageError(f"Document de configuration inconnu : {unknown[0]}")
    rules, mapping, coll = docs.get(DOC_RULES), docs.get(DOC_MAPPING), docs.get(DOC_COLLECTIONS)
    out: dict[str, Rows] = {}
    if rules is not None or mapping is not None or coll is not None:
        out[T_TYPES] = _sheet(T_TYPES, _type_rows(rules or {}, mapping or {}, coll or {}))
    if rules is not None or coll is not None:
        out[T_BRANDS] = _sheet(T_BRANDS, _brand_rows(rules, coll or {}))
    if rules is not None:
        out[T_COLORS] = _sheet(T_COLORS, _color_rows(rules))
        out[T_SETTINGS] = _sheet(T_SETTINGS, [
            [SETTING_LABELS["title_ignore"], LIST_SEP.join(rules.get("title_ignore", []))],
            [SETTING_LABELS["sized_numeric_kinds"], LIST_SEP.join(rules.get("sized_numeric_kinds", ["apparel"]))],
            [SETTING_LABELS["own_identifiers"], LIST_SEP.join(rules.get("own_identifiers", DEFAULT_OWN_IDENTIFIERS))],
            [SETTING_LABELS["color_labels"], LIST_SEP.join(rules.get("color_labels", DEFAULT_COLOR_LABELS))],
            [SETTING_LABELS["color_tag"], "oui" if rules.get("color_tag", True) else "non"],
        ])
    if coll is not None:
        out[T_COLLECTIONS] = _sheet(T_COLLECTIONS, [[c] for c in coll.get("allowed", [])])
    if DOC_FORMATS in docs:
        out[T_FORMATS] = _sheet(T_FORMATS, [_format_cells(f) for f in docs[DOC_FORMATS].get("formats", [])])
    if DOC_SIZES in docs:
        out[T_SIZES] = _sheet(T_SIZES, [[str(r.get(k, "")) for k in SIZE_KEYS] for r in docs[DOC_SIZES].get("charts", [])])
    if DOC_SCORES in docs:
        out[T_SCORES] = _sheet(T_SCORES, [[str(r.get(k, "")) for k in SCORE_KEYS] for r in docs[DOC_SCORES].get("scores", [])])
    return out


def doc_to_sheets(name: str, data: Mapping) -> dict[str, Rows]:
    """Éclate un document de config en onglets (en-tête + lignes, tout en texte). Seul, un document laisse vides les
    colonnes des onglets partagés qui viennent d'un autre (SheetsStore.save les complète avec le Sheet)."""
    if name not in DOC_SHEETS:
        raise StorageError(f"Document de configuration inconnu : {name}")
    return {s: rows for s, rows in docs_to_sheets({name: data}).items() if s in DOC_SHEETS[name]}


def linked_docs(name: str) -> list[str]:
    """Documents qui partagent un onglet avec `name` (lui compris) : à réécrire ensemble."""
    tabs = set(DOC_SHEETS[name])
    return [d for d, sheets in DOC_SHEETS.items() if tabs & set(sheets)]


# ----------------------------- Ancien format -----------------------------
def _legacy_sheets_to_doc(name: str, sheets: Mapping[str, Rows]) -> dict:
    """Reconstruit un document de config à partir des onglets de l'ancien format."""
    t = lambda s: read_table(list(sheets.get(s) or []), s)  # noqa: E731
    if name == DOC_RULES:
        types = [
            {
                "keywords": [k.lower() for k in _split(r["keywords"])],
                "type_key": r["type_key"],
                "kind": r["kind"] or "other",
                "label": r["label"],
                **({"size_chart": r["size_chart"]} if r["size_chart"] else {}),
            }
            for r in t("product_types")
            if r["type_key"]
        ]
        settings = {r["key"]: r["value"] for r in t("settings")}
        return {
            "brands": [r["brand"] for r in t("brands") if r["brand"]],
            "colors": [r["color"] for r in t("colors") if r["color"]],
            "product_types": types,
            "sized_numeric_kinds": _split(settings.get("sized_numeric_kinds", "apparel")),
            "own_identifiers": _split(settings.get("own_identifiers", ", ".join(DEFAULT_OWN_IDENTIFIERS))),
            "title_ignore": [r["word"] for r in t("title_ignore") if r["word"]],
        }
    if name == DOC_MAPPING:
        return {r["type_key"]: r["product_type"] for r in t("type_mapping") if r["type_key"]}
    if name == DOC_COLLECTIONS:
        return {
            "allowed": [r["collection"] for r in t("collections_allowed") if r["collection"]],
            "by_type_key": _grouped(t("collections_by_type"), "type_key"),
            "by_brand": _grouped(t("collections_by_brand"), "brand"),
        }
    if name == DOC_FORMATS:
        return _formats_from_records(t("supplier_formats"))
    if name == DOC_SIZES:
        return {"charts": [{k: r[k] for k in SIZE_KEYS} for r in t("size_conversions") if r["chart"]]}
    if name == DOC_SCORES:
        return {"scores": [{k: r[k] for k in SCORE_KEYS} for r in t("scores") if r["pseudo"] or r["score"]]}
    raise StorageError(f"Document de configuration inconnu : {name}")


def _legacy_doc_to_sheets(name: str, data: Mapping) -> dict[str, Rows]:
    """Onglets de l'ancien format : seuls les records y sont encore écrits (Sheet pas encore migré) ; sert aussi aux
    tests et à la migration pour fabriquer un Sheet à l'ancien format."""
    def sheet(name_: str, records: list[list[str]]) -> Rows:
        optional = LEGACY_SHEET_OPTIONAL.get(name_, [])
        for row in records if optional else []:  # cellules facultatives vides de fin retirées
            while len(row) > len(LEGACY_SHEET_SCHEMAS[name_]) and row[-1] == "":
                row.pop()
        return [[*LEGACY_SHEET_SCHEMAS[name_], *optional], *records]

    if name == DOC_RULES:
        return {
            "brands": sheet("brands", [[b] for b in data.get("brands", [])]),
            "colors": sheet("colors", [[c] for c in data.get("colors", [])]),
            "product_types": sheet(
                "product_types",
                [[", ".join(r.get("keywords", [])), r.get("type_key", ""), r.get("kind", ""), r.get("label", ""),
                  r.get("size_chart", "")]
                 for r in data.get("product_types", [])],
            ),
            "settings": sheet("settings", [
                ["sized_numeric_kinds", ", ".join(data.get("sized_numeric_kinds", ["apparel"]))],
                ["own_identifiers", ", ".join(data.get("own_identifiers", DEFAULT_OWN_IDENTIFIERS))],
            ]),
            "title_ignore": sheet("title_ignore", [[w] for w in data.get("title_ignore", [])]),
        }
    if name == DOC_MAPPING:
        return {"type_mapping": sheet("type_mapping", [[k, str(v or "")] for k, v in data.items() if not k.startswith("_")])}
    if name == DOC_COLLECTIONS:
        return {
            "collections_allowed": sheet("collections_allowed", [[c] for c in data.get("allowed", [])]),
            "collections_by_type": sheet("collections_by_type", _ungrouped(data.get("by_type_key", {}))),
            "collections_by_brand": sheet("collections_by_brand", _ungrouped(data.get("by_brand", {}))),
        }
    if name == DOC_FORMATS:
        return {"supplier_formats": sheet("supplier_formats", [_format_cells(f) for f in data.get("formats", [])])}
    if name == DOC_SIZES:
        return {"size_conversions": sheet("size_conversions", [[str(r.get(k, "")) for k in SIZE_KEYS] for r in data.get("charts", [])])}
    if name == DOC_SCORES:
        return {"scores": sheet("scores", [[str(r.get(k, "")) for k in SCORE_KEYS] for r in data.get("scores", [])])}
    raise StorageError(f"Document de configuration inconnu : {name}")


# ============================ Backend Google Sheets ============================
class SheetsGateway(Protocol):
    description: str
    url: Optional[str]

    def read_all(self, names: list[str]) -> dict[str, Optional[Rows]]: ...  # None = onglet absent
    def write(self, name: str, rows: Rows) -> None: ...  # crée l'onglet si besoin, remplace le contenu


class SheetsStore:
    """Config stockée dans un Google Sheet, avec cache mémoire (TTL) pour économiser le quota d'API.

    - Un seul appel de lecture groupé pour tous les onglets (des deux formats).
    - Format détecté à chaque lecture (`format`) : actuel, ancien (lecture seule) ou Sheet vide.
    - Onglets absents/vides : créés et pré-remplis depuis `seed` (config locale), jamais dans un Sheet à l'ancien format.
    - À l'enregistrement, seuls les onglets modifiés sont réécrits.
    - Dernier enregistrement gagnant (pas de verrou multi-utilisateur).
    """

    def __init__(
        self,
        gateway: SheetsGateway,
        seed: Optional[ConfigStore] = None,
        ttl: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._gw, self._seed, self._ttl, self._clock = gateway, seed, ttl, clock
        self._data: Optional[dict[str, Rows]] = None
        self._loaded_at = 0.0
        self._lock = threading.RLock()
        self.description = gateway.description
        self.url = gateway.url
        self.format: Optional[str] = None  # FORMAT_NEW / FORMAT_OLD, connu après la première lecture

    def _fetch(self) -> dict[str, Rows]:
        log.info("Lecture de la config depuis Google Sheets (cache vide ou expiré)…")
        names = [*ALL_SHEETS, *LEGACY_SHEETS]
        data = self._gw.read_all(names)
        fmt = detect_format(data)
        if fmt == FORMAT_OLD:
            # Ancien format : rien n'est créé (les nouveaux onglets, pré-remplis depuis config/, masqueraient le Sheet)
            log.warning("Sheet à l'ancien format : configuration en lecture seule tant qu'il n'est pas migré "
                        "(python -m stockage.migration --sheet)")
        else:
            missing = [s for s in ALL_SHEETS if not data.get(s)]
            if missing:
                log.warning("Onglets absents ou vides : %s → création et pré-remplissage depuis la config locale", missing)
                self._seed_sheets(missing)
                data = self._gw.read_all(names)
            fmt = FORMAT_NEW
            legacy = [s for s in LEGACY_SHEETS if data.get(s)]
            if legacy:
                log.warning("Anciens onglets encore présents, ignorés : %s", legacy)
        self.format = fmt
        shown = ALL_SHEETS if fmt == FORMAT_NEW else LEGACY_SHEETS
        log.info("Config chargée (format %s) : %s", fmt, {s: max(len(data.get(s) or []) - 1, 0) for s in shown})
        return {s: data.get(s) or [] for s in names}

    def _seed_sheets(self, missing: list[str]) -> None:
        docs: dict[str, dict] = {}
        for doc, sheets in DOC_SHEETS.items():
            if not any(s in missing for s in sheets):
                continue
            try:
                # Records : toujours un onglet neuf (les parties jouées en local ne sont pas recopiées)
                docs[doc] = self._seed.load(doc) if self._seed and doc != DOC_SCORES else {}
            except (OSError, ValueError) as exc:
                log.warning("Graine locale illisible pour %s (%s) : onglets créés vides", doc, exc)
                docs[doc] = {}
        rows = docs_to_sheets(docs)
        for s in missing:
            log.info("Initialisation de l'onglet « %s » (%d ligne(s))", s, len(rows[s]) - 1)
            try:
                self._gw.write(s, rows[s])
            except StorageError as exc:
                if s != T_SCORES:
                    raise
                # Onglet des records non créé (Sheet en lecture seule…) : toléré, la config se charge quand même
                log.warning("Onglet « %s » non créé (records indisponibles) : %s", s, exc)

    def _bundle(self) -> dict[str, Rows]:
        with self._lock:
            if self._data is None or self._clock() - self._loaded_at > self._ttl:
                self._data = self._fetch()
                self._loaded_at = self._clock()
            return self._data

    def load(self, name: str) -> dict:
        return sheets_to_doc(name, self._bundle())

    def save(self, name: str, data: dict) -> None:
        with self._lock:
            bundle = self._bundle()
            if self.format == FORMAT_OLD:
                if name != DOC_SCORES:
                    raise StorageError(OLD_FORMAT_MESSAGE)
                new = _legacy_doc_to_sheets(name, data)  # records : seul onglet encore écrit avant la migration
            else:
                # Onglets partagés : les autres documents qui les alimentent sont relus du Sheet (cache)
                docs = {d: sheets_to_doc(d, bundle) for d in linked_docs(name) if d != name}
                docs[name] = data
                new = {s: rows for s, rows in docs_to_sheets(docs).items() if s in DOC_SHEETS[name]}
            for sheet, rows in new.items():
                if _norm(rows) != _norm(bundle.get(sheet, [])):
                    log.info("Enregistrement de l'onglet « %s » (%d ligne(s))", sheet, len(rows) - 1)
                    self._gw.write(sheet, rows)
                    bundle[sheet] = rows
                else:
                    log.debug("Onglet « %s » inchangé : aucune écriture", sheet)

    def refresh(self) -> None:
        log.info("Cache de configuration vidé (rechargement demandé)")
        with self._lock:
            self._data = None


# ============================ Aides au diagnostic (pures) ============================
@dataclass
class ResolvedSettings:
    """Ce que build_store a trouvé comme paramètres, et d'où ça vient."""

    forced_local: bool = False
    info: Optional[dict] = None
    info_source: str = "absent"
    sheet: Optional[str] = None
    sheet_source: str = "absent"
    problems: list[str] = field(default_factory=list)


def resolve_settings(secrets: Mapping, env: Mapping[str, str]) -> ResolvedSettings:
    r = ResolvedSettings()
    if env.get("CONFIG_BACKEND", "").strip().lower() == "json":
        r.forced_local = True
        return r
    if secrets.get("gcp_service_account"):
        r.info, r.info_source = dict(secrets["gcp_service_account"]), "secrets Streamlit [gcp_service_account]"
    elif env.get("GOOGLE_SERVICE_ACCOUNT_JSON"):
        try:
            r.info, r.info_source = json.loads(env["GOOGLE_SERVICE_ACCOUNT_JSON"]), "variable GOOGLE_SERVICE_ACCOUNT_JSON"
        except json.JSONDecodeError as exc:
            r.problems.append(f"GOOGLE_SERVICE_ACCOUNT_JSON n'est pas un JSON valide (ligne {exc.lineno}, col {exc.colno}) : {exc.msg}")
    cfg = secrets.get("config_sheet") or {}
    if cfg.get("spreadsheet"):
        r.sheet, r.sheet_source = str(cfg["spreadsheet"]), "secrets Streamlit [config_sheet] spreadsheet"
    elif env.get("CONFIG_SHEET_ID"):
        r.sheet, r.sheet_source = env["CONFIG_SHEET_ID"], "variable CONFIG_SHEET_ID"
    elif "config_sheet" in secrets and not cfg.get("spreadsheet"):
        r.problems.append("La section [config_sheet] existe mais la clé « spreadsheet » est absente ou vide.")
    return r


def extract_spreadsheet_id(ref: str) -> str:
    """Accepte une URL complète ou un ID brut ; lève StorageError si inexploitable."""
    ref = ref.strip().strip("\"'")
    if ref.startswith("http"):
        m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)", ref)
        if not m:
            raise StorageError(
                "L'URL du Sheet n'a pas la forme https://docs.google.com/spreadsheets/d/<ID>/… "
                "(copiez l'URL depuis la barre d'adresse du Sheet ouvert)."
            )
        return m.group(1)
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,}", ref):
        raise StorageError(f"« {ref[:40]} » ne ressemble ni à une URL de Google Sheet ni à un ID (44 caractères environ).")
    return ref


def normalize_service_account(info: Mapping) -> tuple[dict, list[str]]:
    """Corrige les défauts classiques de la clé collée dans les secrets ; retourne (info, notes)."""
    fixed = {k: (v.strip() if isinstance(v, str) else v) for k, v in dict(info).items()}
    notes: list[str] = []
    key = fixed.get("private_key")
    if isinstance(key, str) and "\\n" in key and "\n" not in key:
        fixed["private_key"] = key.replace("\\n", "\n")
        notes.append("private_key : séquences « \\n » littérales converties en vrais retours à la ligne (corrigé automatiquement).")
    return fixed, notes


def describe_service_account(info: Mapping) -> dict[str, Any]:
    """Résumé SANS secret du compte de service (sûr à afficher/journaliser)."""
    key = info.get("private_key")
    key_desc: Any = "absente"
    if isinstance(key, str):
        key_desc = {
            "longueur": len(key),
            "commence_par_BEGIN_PRIVATE_KEY": key.strip().startswith("-----BEGIN PRIVATE KEY-----"),
            "finit_par_END_PRIVATE_KEY": key.strip().endswith("-----END PRIVATE KEY-----"),
            "retours_ligne_reels": key.count("\n"),
            "sequences_backslash_n_litterales": key.count("\\n"),
        }
    return {
        "type": info.get("type"),
        "project_id": info.get("project_id"),
        "client_email": info.get("client_email"),
        "private_key_id": (str(info.get("private_key_id"))[:6] + "…") if info.get("private_key_id") else None,
        "token_uri": info.get("token_uri"),
        "private_key": key_desc,
    }


def explain_google_error(exc: BaseException, project_id: str = "?", email: str = "le compte de service") -> str:
    """Traduit une exception Google/réseau en « Type: message → piste de résolution »."""
    name = type(exc).__name__
    text = str(exc)
    low = text.lower()
    response = getattr(exc, "response", None)
    code = getattr(response, "status_code", None) or getattr(exc, "code", None)
    reasons = ""
    try:
        reasons = json.dumps(response.json().get("error", {}).get("details", []))
    except Exception:  # noqa: BLE001
        pass
    blob = f"{low} {reasons.lower()}"
    short = f"{name}: {text[:300]}"

    if "service_disabled" in blob or "accessnotconfigured" in blob or "has not been used in project" in blob or "is disabled" in blob:
        hint = (f"L'API Google Sheets n'est PAS activée dans le projet « {project_id} ». Activez-la : "
                f"https://console.developers.google.com/apis/api/sheets.googleapis.com/overview?project={project_id} "
                "(attendez ~1 minute après l'activation).")
    elif "failed_precondition" in blob or "not supported for this document" in blob:
        hint = "Ce fichier n'est pas un Google Sheet natif (probablement un .xlsx importé dans Drive). Ouvrez-le puis « Fichier → Enregistrer en tant que Google Sheets »."
    elif code == 403 or "permission" in blob or "caller does not have" in blob:
        hint = f"Accès refusé : partagez le Sheet avec {email} avec le rôle « Éditeur » (bouton Partager du Sheet)."
    elif code == 404 or "not found" in blob:
        hint = "Sheet introuvable : l'ID/URL est faux, ou le Sheet est dans un Drive partagé non accessible au compte de service."
    elif code == 429 or "quota" in blob or "rate limit" in blob:
        hint = "Quota Google atteint (≈60 lectures/min) : patientez une minute puis cliquez sur « Recharger »."
    elif "invalid_grant" in blob and ("signature" in blob or "jwt" in blob):
        hint = "Signature JWT refusée : la clé a été supprimée/révoquée dans Google Cloud, ou private_key est corrompue. Générez une NOUVELLE clé JSON."
    elif "invalid_grant" in blob or "token must be a short-lived" in blob or "invalid jwt" in blob:
        hint = "Jeton refusé : horloge de la machine décalée (synchronisez l'heure) ou clé révoquée."
    elif "invalid_scope" in blob or "unauthorized_client" in blob:
        hint = "Autorisation (scope) refusée pour ce compte de service."
    elif any(k in blob for k in ("pem", "could not deserialize", "unable to load", "asn1", "invalid private key", "no key could be detected")):
        hint = ("private_key illisible : recopiez la valeur EXACTE du champ « private_key » du JSON "
                "(avec -----BEGIN PRIVATE KEY----- … -----END PRIVATE KEY-----). Dans secrets.toml, gardez les « \\n » entre guillemets doubles.")
    elif any(k in name.lower() for k in ("connection", "timeout", "proxy", "transport", "ssl")) or "name or service not known" in blob or "max retries" in blob:
        hint = "Problème réseau : pas d'accès à *.googleapis.com (pare-feu, proxy, VPN, DNS). Testez depuis cette machine : https://sheets.googleapis.com"
    else:
        hint = "Cause non reconnue : consultez le détail technique et le journal (onglet « Journal d'exécution »)."
    return f"{short}  →  {hint}"


# ============================ Accès réel Google Sheets ============================
class GSpreadGateway:
    """Accès réel à Google Sheets via un compte de service (gspread). Journalise chaque étape."""

    def __init__(self, service_account_info: Mapping, spreadsheet: str):
        try:
            import gspread
        except ImportError as exc:
            raise StorageError("Module « gspread » manquant : pip install gspread") from exc
        self._gspread = gspread
        info, notes = normalize_service_account(service_account_info)
        for note in notes:
            log.warning(note)
        self.email = str(info.get("client_email", "le compte de service"))
        self.project_id = str(info.get("project_id", "?"))
        sheet_id = extract_spreadsheet_id(spreadsheet)
        log.info("Connexion à Google Sheets · version gspread %s", getattr(gspread, "__version__", "?"))
        log.info("Compte de service : %s", describe_service_account(info))
        log.info("Sheet cible (ID) : %s", sheet_id)

        with self._step("création des identifiants (lecture de la clé privée)"):
            client = gspread.service_account_from_dict(info, scopes=SCOPES)
        with self._step("ouverture du Sheet (obtention du jeton OAuth puis lecture des métadonnées)"):
            self._sh = client.open_by_key(sheet_id)
        self.description = f"Google Sheet « {self._sh.title} »"
        self.url = self._sh.url
        log.info("Connecté : %s · %s", self.description, self.url)

    @contextmanager
    def _step(self, action: str) -> Iterator[None]:
        """Chronomètre une étape, journalise et convertit toute erreur en StorageError explicite."""
        log.debug("→ %s…", action)
        t0 = time.perf_counter()
        try:
            yield
        except StorageError:
            raise
        except Exception as exc:  # noqa: BLE001 - on enrichit puis on relance proprement
            ms = int((time.perf_counter() - t0) * 1000)
            message = explain_google_error(exc, self.project_id if hasattr(self, "project_id") else "?", self.email if hasattr(self, "email") else "le compte de service")
            log.error("✗ ÉCHEC pendant : %s (%d ms) — %s", action, ms, message, exc_info=True)
            raise StorageError(f"Échec pendant « {action} » — {message}") from exc
        else:
            log.debug("✓ %s (%d ms)", action, int((time.perf_counter() - t0) * 1000))

    def read_all(self, names: list[str]) -> dict[str, Optional[Rows]]:
        with self._step("lecture groupée des onglets"):
            existing = {ws.title for ws in self._sh.worksheets()}
            log.debug("Onglets présents dans le Sheet : %s", sorted(existing))
            present = [n for n in names if n in existing]
            result: dict[str, Optional[Rows]] = {n: None for n in names}
            if present:
                response = self._sh.values_batch_get([f"'{n}'" for n in present])
                for n, value_range in zip(present, response.get("valueRanges", [])):
                    result[n] = value_range.get("values", [])
            return result

    def write(self, name: str, rows: Rows) -> None:
        g = self._gspread
        with self._step(f"écriture de l'onglet « {name} »"):
            try:
                ws = self._sh.worksheet(name)
                created = False
            except g.exceptions.WorksheetNotFound:
                log.info("Création de l'onglet « %s »", name)
                ws = self._sh.add_worksheet(title=name, rows=max(len(rows) + 50, 100), cols=max(len(rows[0]), 4))
                created = True
            if ws.row_count < len(rows) + 1:
                ws.resize(rows=len(rows) + 50)
            ws.update(values=rows, range_name="A1", raw=True)  # mise à jour d'abord (jamais d'onglet vide)
            if ws.row_count > len(rows):
                ws.batch_clear([f"A{len(rows) + 1}:Z{ws.row_count}"])  # puis purge des lignes en trop
            if created:
                ws.freeze(rows=1)
                ws.format("1:1", {"textFormat": {"bold": True}})
                if name in DROPDOWNS:
                    self._dropdowns(ws, name, rows[0])

    def _dropdowns(self, ws, name: str, header: list[str]) -> None:
        """Listes déroulantes de l'onglet (Variantes, Système…) : confort d'édition, non bloquantes ; échec sans conséquence."""
        requests = []
        for key, values in DROPDOWNS[name].items():
            label = SHEET_COLUMNS[name][key]
            if label not in header:
                continue
            col = header.index(label)
            requests.append({"setDataValidation": {
                "range": {"sheetId": ws.id, "startRowIndex": 1, "endRowIndex": 1000, "startColumnIndex": col, "endColumnIndex": col + 1},
                "rule": {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": v} for v in values]},
                         "showCustomUi": True, "strict": False},
            }})
        try:
            if requests:
                self._sh.batch_update({"requests": requests})
        except Exception as exc:  # noqa: BLE001
            log.warning("Listes déroulantes de « %s » non créées (sans conséquence) : %s", name, exc)

    def titles(self) -> list[str]:
        """Noms des onglets présents, dans l'ordre du Sheet (migration)."""
        with self._step("liste des onglets"):
            return [ws.title for ws in self._sh.worksheets()]

    def rename(self, old: str, new: str) -> None:
        """Renomme un onglet (migration : archivage « ANCIEN · … », retour arrière)."""
        with self._step(f"renommage de l'onglet « {old} » en « {new} »"):
            self._sh.worksheet(old).update_title(new)


# ============================ Fabrique ============================
def build_store(secrets: Mapping, env: Mapping[str, str], local: ConfigStore) -> ConfigStore:
    """Choisit le backend. Google Sheets si identifiants + Sheet sont fournis, sinon JSON local.

    Sources (dans cet ordre) :
      - secrets Streamlit : [gcp_service_account] (clé JSON du compte de service) et [config_sheet] spreadsheet = "<ID ou URL>"
      - variables d'environnement : GOOGLE_SERVICE_ACCOUNT_JSON (contenu JSON) et CONFIG_SHEET_ID
      - CONFIG_BACKEND=json force le mode local.
    Lève StorageError si Google Sheets est configuré mais inutilisable.
    """
    r = resolve_settings(secrets, env)
    log.info(
        "Choix du backend de config · forcé local=%s · compte de service=%s · sheet=%s",
        r.forced_local, r.info_source, r.sheet_source,
    )
    if r.forced_local:
        log.info("CONFIG_BACKEND=json : fichiers JSON locaux")
        return local
    if r.problems:
        raise StorageError(" ".join(r.problems))
    if not r.info and not r.sheet:
        log.info("Google Sheets non configuré (ni secrets ni variables d'environnement) : mode fichiers JSON locaux")
        return local
    if not r.info or not r.sheet:
        missing = "le compte de service (gcp_service_account / GOOGLE_SERVICE_ACCOUNT_JSON)" if not r.info else "l'ID/URL du Sheet ([config_sheet] spreadsheet / CONFIG_SHEET_ID)"
        raise StorageError(f"Configuration Google Sheets incomplète : il manque {missing}.")
    return SheetsStore(GSpreadGateway(r.info, r.sheet), seed=local)
