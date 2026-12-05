"""Conversion des tailles étrangères (US, UK…) en tailles françaises.

Un « tableau de correspondance » = un nom (ex. « Chaussures »), un système d'origine (ex. « US »)
et des lignes taille d'origine -> taille FR. Chaque type de produit (product_rules) peut désigner son tableau
(`size_chart`) ; un modèle fournisseur peut en donner un par défaut et dire dans quel système sont ses tailles.
Les tailles en lettres (XS, S, M, L, XL…) sont internationales : jamais converties.
Module pur (ni Streamlit ni autre module du projet) : utilisable par le stockage, la config, l'UI et les tests.
"""
from __future__ import annotations

import re
from typing import Optional

DOC_SIZES = "size_conversions.json"
NO_CONVERSION = ""  # tailles déjà françaises / européennes
SIZE_SYSTEMS = ["US", "UK"]

LETTER_SIZE_RE = re.compile(r"^(\d?X{0,3}S|M|\d?X{0,3}L|XS/S|S/M|M/L|L/XL|XL/XXL|TU|OS|ONE SIZE|U)$", re.I)
_SYSTEM_MARK_RE = re.compile(r"\b(US|UK|EU|FR)\b", re.I)
_FRACTIONS = {"1/2": 0.5, "1/3": 1 / 3, "2/3": 2 / 3, "1/4": 0.25, "3/4": 0.75, "1/8": 0.125, "3/8": 0.375, "5/8": 0.625, "7/8": 0.875}

Charts = dict[tuple[str, str], dict[str, str]]  # (tableau en minuscules, système) -> {taille normalisée: taille FR}


def size_key(value: str) -> str:
    """Forme comparable d'une taille : « US 9,5 » -> « 9.5 », « 9 1/2 » -> « 9.5 », « W30 » -> « 30 », « 7 1/8 » -> « 7.125 »."""
    s = _SYSTEM_MARK_RE.sub(" ", str(value)).upper().replace(",", ".").strip()
    s = re.sub(r"^W\s*(?=\d)", "", s)  # tour de taille « W30 »
    s = re.sub(r"\s*/\s*L?\d+$", "", s) if re.match(r"^\d{2}\s*/\s*L?\d{2}$", s) else s  # « 30/32 » (W/L) -> 30
    m = re.match(r"^(\d+(?:\.\d+)?)(?:\s+(\d/\d))?$", s)
    if m:
        return f"{float(m.group(1)) + _FRACTIONS.get(m.group(2) or '', 0):g}"
    return re.sub(r"\s+", " ", s)


def marked_system(value: str) -> Optional[str]:
    """Système écrit dans la taille elle-même : « US 9 » -> « US », « 42 EU » -> « » (déjà européenne), sinon None."""
    m = _SYSTEM_MARK_RE.search(str(value))
    if not m:
        return None
    mark = m.group(1).upper()
    return NO_CONVERSION if mark in {"EU", "FR"} else mark


def charts_from_doc(doc: dict) -> Charts:
    charts: Charts = {}
    for row in doc.get("charts", []):
        chart, system = str(row.get("chart", "")).strip(), str(row.get("system", "")).strip().upper()
        src, dst = str(row.get("from", "")).strip(), str(row.get("to", "")).strip()
        if chart and system and src and dst:
            charts.setdefault((chart.lower(), system), {})[size_key(src)] = dst
    return charts


def chart_names(doc: dict) -> list[str]:
    """Noms des tableaux (ordre d'apparition, sans doublon)."""
    seen: dict[str, str] = {}
    for row in doc.get("charts", []):
        name = str(row.get("chart", "")).strip()
        if name and name.lower() not in seen:
            seen[name.lower()] = name
    return list(seen.values())


def convert_size(value: str, system: str, chart: str, charts: Charts) -> tuple[str, Optional[str]]:
    """(taille FR, alerte éventuelle). `system` = système du document ; une marque « US 9 » / « 42 EU » dans la taille prime."""
    raw = str(value or "").strip()
    if not raw:
        return raw, None
    system = (marked_system(raw) if marked_system(raw) is not None else system or NO_CONVERSION).upper()
    if system == NO_CONVERSION or LETTER_SIZE_RE.match(_SYSTEM_MARK_RE.sub("", raw).strip()):
        return _SYSTEM_MARK_RE.sub("", raw).strip() or raw, None
    if not chart:
        return raw, f"Taille {system} « {raw} » non convertie : aucun tableau de tailles pour ce type de produit"
    table = charts.get((chart.lower(), system))
    if table is None:
        return raw, f"Taille {system} « {raw} » non convertie : le tableau « {chart} » n'a pas de lignes {system}"
    converted = table.get(size_key(raw))
    if converted is None:
        return raw, f"Taille {system} « {raw} » absente du tableau « {chart} » : ajoutez-la (🛠️ Configuration → Tailles)"
    return converted, None


# ----------------------------- Taille écrite dans la désignation -----------------------------
# Motifs prédéfinis (option `size_pattern` d'un modèle) : clé -> (libellé pour l'utilisateur, expression régulière dont
# le groupe 1 est la taille). Choisis à l'écran 4 « Tailles » de l'assistant ; la taille trouvée est retirée du nom.
_NUM = r"\d{1,2}(?:[.,]5)?"
SIZE_PATTERNS: dict[str, tuple[str, str]] = {
    "letter_code": ("« M07 », « M08.5 » → taille 7, 8.5 (lettre M ou W collée à la pointure)",
                    rf"(?<![A-Za-z0-9])[MW]0?({_NUM})(?![A-Za-z0-9.,])"),
    "us_mark": ("« US 9 », « US9.5 » → taille 9, 9.5", rf"(?<![A-Za-z0-9])US\s?({_NUM})(?![\d.,])"),
    "uk_mark": ("« UK 8 », « UK8.5 » → taille 8, 8.5", rf"(?<![A-Za-z0-9])UK\s?({_NUM})(?![\d.,])"),
    "eu_mark": ("« EU 42 », « 42 EU » → taille 42",
                r"(?<![A-Za-z0-9])(?:EUR?\s?(\d{2}(?:[.,]5)?)(?![\d.,])|(\d{2}(?:[.,]5)?)\s?EUR?(?![A-Za-z0-9]))"),
    "size_label": ("« Size: M », « Taille : 42 » → taille M, 42",
                   r"(?<![A-Za-z0-9])(?:size|taille|pointure)\s*:?\s*([A-Za-z0-9][A-Za-z0-9.,/]{0,5})(?![A-Za-z0-9])"),
    "last_segment": ("dernier morceau après un tiret : « … - XL », « … - 42 » → taille XL, 42",
                     r"\s-\s(\d?X{0,3}[SML]|XXS|XS|\d{1,2}(?:[.,]5)?)\s*$"),
}
SIZE_PATTERN_MIN_SHARE = 0.8  # part des désignations où le motif trouve UNE taille pour être proposé automatiquement


def size_pattern_label(key: str) -> str:
    return SIZE_PATTERNS[key][0] if key in SIZE_PATTERNS else "aucun (taille non lue dans le nom)"


def _clean_name(text: str) -> str:
    """Nom sans la taille retirée : séparateurs doublés ou orphelins nettoyés (« Black -  - Cream » -> « Black - Cream »)."""
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"(\s-\s*)+-\s", " - ", text)
    return re.sub(r"^[\s\-/]+|[\s\-/]+$", "", text).strip()


def size_from_text(text: str, pattern: str) -> tuple[str, str, Optional[str]]:
    """(taille, nom sans la taille, problème) d'après un motif prédéfini (SIZE_PATTERNS).

    Exactement une taille trouvée : retirée du nom (« 1 PM - Black - M07 - Cream » -> (« 7 », « 1 PM - Black - Cream »)).
    Aucune : (« », nom inchangé, None). Plusieurs : (« », nom inchangé, « Taille ambiguë … ») : rien n'est deviné."""
    if pattern not in SIZE_PATTERNS:
        return "", text, None
    if pattern == BOARD_PATTERN:  # « 7.50 X 28.25 » : la largeur, bornes de planche vérifiées (jamais « 32x34 » d'un jean)
        width, _, rest, problem = board_dimension(text or "")
        return (width, _clean_name(rest), None) if width else ("", text, problem)
    found = list(re.finditer(SIZE_PATTERNS[pattern][1], text or "", re.I))
    if not found:
        return "", text, None
    if len(found) > 1:
        return "", text, f"Taille ambiguë : {len(found)} tailles dans le nom ({', '.join(m.group(0).strip(' -') for m in found)}) : vérifiez-la"
    m = found[0]
    size = next(g for g in m.groups() if g).replace(",", ".")
    size = re.sub(r"^0+(?=\d)", "", size).upper()
    return size, _clean_name(text[: m.start()] + " " + text[m.end():]), None


def suggest_size_pattern(descriptions: list[str]) -> str:
    """Motif qui trouve exactement une taille dans au moins 80 % des désignations (le premier dans l'ordre de
    SIZE_PATTERNS) ; vide si aucun. Seulement une proposition : l'utilisateur la confirme à l'écran 4."""
    texts = [d for d in descriptions if str(d or "").strip()]
    if not texts:
        return ""
    for key in (k for k in SIZE_PATTERNS if k != BOARD_PATTERN):  # planche : toujours un choix explicite
        hits = sum(1 for d in texts if size_from_text(d, key)[0])
        if hits >= SIZE_PATTERN_MIN_SHARE * len(texts):
            return key
    return ""


def preview_sizes(descriptions: list[str], pattern: str, system: str, chart: str, charts: Charts,
                  limit: int = 6) -> list[dict[str, str]]:
    """Aperçu pour l'écran 4 : désignation lue -> taille lue -> taille FR (tableau choisi) -> nom sans la taille."""
    rows = []
    for d in list(dict.fromkeys(descriptions))[:limit]:
        size, name, problem = size_from_text(d, pattern)
        fr, warn = convert_size(size, system, chart, charts) if size else ("", None)
        rows.append({"Désignation sur la facture": d, "Taille lue": size or ("⚠️ ambiguë" if problem else "—"),
                     "Taille FR": (fr if not warn else f"⚠️ {fr} (non convertie)") if size else "—",
                     "Nom sans la taille": name})
    return rows


# ----------------------------- Dimension de planche -----------------------------
# « 8.125 X 31.7 », « 8.79x29.05 », « 8.25" x 32" », « 31.7 × 8,125 » : largeur et longueur en pouces. Reconnue seulement
# si un nombre est une largeur plausible et l'autre une longueur plausible (« 32x34 » d'un jean, « 2 X 10 » : ignorés).
BOARD_WIDTH_RANGE = (5.0, 12.0)  # pouces : mini-cruiser … longboard
BOARD_LENGTH_RANGE = (20.0, 50.0)
_DIM_NUM = r"\d{1,2}(?:[.,]\d{1,3})?"
_INCH = r"(?:\"|''|”|″|in)?"
BOARD_DIMENSION_RE = re.compile(
    rf"(?<![A-Za-z0-9.,])({_DIM_NUM})\s*{_INCH}\s*[xX×]\s*({_DIM_NUM})\s*{_INCH}(?![A-Za-z0-9.,])")


def _in_range(value: str, bounds: tuple[float, float]) -> bool:
    return bounds[0] <= float(value.replace(",", ".")) <= bounds[1]


def board_dimension(text: str) -> tuple[str, str, str, Optional[str]]:
    """(largeur, longueur, texte sans la dimension, problème) ; largeur et longueur telles qu'écrites (« , » -> « . »).

    Une seule dimension : retirée du texte. Aucune : (« », « », texte inchangé, None). Plusieurs : rien n'est choisi,
    texte inchangé et problème « dimension ambiguë »."""
    found = []
    for m in BOARD_DIMENSION_RE.finditer(text or ""):
        a, b = m.group(1), m.group(2)
        if _in_range(a, BOARD_WIDTH_RANGE) and _in_range(b, BOARD_LENGTH_RANGE):
            found.append((a, b, m))
        elif _in_range(b, BOARD_WIDTH_RANGE) and _in_range(a, BOARD_LENGTH_RANGE):  # ordre inversé : « 31.7 X 8.125 »
            found.append((b, a, m))
    if not found:
        return "", "", text, None
    if len(found) > 1:
        return "", "", text, (f"Dimension de planche ambiguë : {len(found)} dimensions dans la désignation "
                              f"({', '.join(m.group(0).strip() for *_, m in found)}) : saisissez la largeur dans la colonne Taille à l'étape 2.")
    width, length, m = found[0]
    rest = re.sub(r"\s{2,}", " ", text[: m.start()] + " " + text[m.end():]).strip()
    return width.replace(",", "."), length.replace(",", "."), rest, None


# Motif « planche » de l'écran 4 : largeur lue dans la dimension de la désignation, dimension retirée du nom
BOARD_PATTERN = "board"
SIZE_PATTERNS[BOARD_PATTERN] = ("« 7.50 X 28.25 » → largeur 7.50 (planches, skates complets)", BOARD_DIMENSION_RE.pattern)


def board_width_ok(value: str) -> bool:
    """Largeur saisie ou lue plausible (« 8.25 », « 8,79 », « 8.25" ») ?"""
    m = re.match(rf"^({_DIM_NUM})\s*{_INCH}$", str(value or "").strip())
    return bool(m) and _in_range(m.group(1), BOARD_WIDTH_RANGE)


def validate_charts(rows: list[dict]) -> list[str]:
    """Erreurs du tableau de correspondances (liste vide = valide)."""
    errors: list[str] = []
    seen: set[tuple[str, str, str]] = set()
    for n, r in enumerate(rows, start=1):
        chart, system = str(r.get("chart", "")).strip(), str(r.get("system", "")).strip().upper()
        src, dst = str(r.get("from", "")).strip(), str(r.get("to", "")).strip()
        if not (chart and system and src and dst):
            errors.append(f"Ligne {n} : tableau, système, taille d'origine et taille FR sont requis")
            continue
        if system not in SIZE_SYSTEMS:
            errors.append(f"Ligne {n} : système « {system} » inconnu (permis : {', '.join(SIZE_SYSTEMS)})")
        key = (chart.lower(), system, size_key(src))
        if key in seen:
            errors.append(f"Ligne {n} : taille {system} « {src} » en double dans « {chart} »")
        seen.add(key)
    return errors
