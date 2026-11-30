"""Formats de factures par fournisseur.

Deux sortes de formats, enregistrés dans le même document (supplier_formats) :
- « colonnes de fin de ligne » : un nom + la liste ordonnée des colonnes numériques lues de gauche à droite
  à la fin de chaque ligne article (factures simples dont les références ont la forme AAA-BBB-1234) ;
- « modèle par en-têtes » : un nom + {champ: libellé de l'en-tête de colonne sur la facture}
  (ex. Qté = « Quantité Totale », PU Net = « Prix Net »), lu par position (voir table_parser.py).
  Fonctionne quel que soit le nombre de colonnes de la facture. `match` = texte présent sur les factures
  de ce fournisseur (nom, n° de TVA…) pour que la détection automatique le reconnaisse.
Module pur (ni Streamlit ni autre module du projet) : utilisable par le stockage, la config, l'UI et les tests.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Optional

from .sizes import SIZE_SYSTEMS

# clé interne (attribut de LineItem) -> libellé affiché
FIELD_LABELS: dict[str, str] = {
    "qty": "Qté",
    "unit_price_gross": "PU HT (brut)",
    "unit_price_net": "PU Net",
    "total": "Total",
    "public_price": "Prix public TTC",
}
MAX_COLUMNS = len(FIELD_LABELS)

# champs d'un modèle par en-têtes (clé interne -> libellé affiché)
TABLE_FIELDS: dict[str, str] = {
    "sku": "SKU / Référence",
    "description": "Description",
    **FIELD_LABELS,
    # répartition par taille « 40 / 1  42 / 2 » (ou une seule taille par ligne) : une ligne par taille
    "sizes": "Tailles / Quantités",
    "barcode": "Code-barres (EAN)",  # colonne dédiée ; sinon un EAN est cherché dans la désignation
}
# champs dont l'en-tête peut réunir plusieurs colonnes : « Produit + Couleur », « Article + Couleur » (SKU recollé par un tiret)
MULTI_COLUMN_FIELDS = ("description", "sku")

# Options facultatives d'un modèle par en-têtes (vide = comportement automatique, celui des modèles existants)
SIZE_LAYOUTS: dict[str, str] = {
    "": "automatique",
    "grid": "grille Taille / Quantité sous l'article (avec ou sans libellés : « XXS XS S M » puis les quantités)",
    "pairs": "paires « taille / qté » dans une colonne",
    "column": "une taille par ligne dans une colonne",
    "none": "pas de tailles",
}
DECIMALS: dict[str, str] = {"": "automatique", ",": "virgule (1.234,56)", ".": "point (1,234.56)"}
LIST_OPTIONS = ("ignore_lines", "page_break_labels")  # listes de textes (« ; » dans le Google Sheet)
ITEM_LAYOUTS: dict[str, str] = {
    "": "une ligne par article (référence et quantité sur la même ligne)",
    "stacked": "article sur plusieurs lignes : la référence, puis les quantités et prix sur une ligne suivante",
}
TEXT_OPTIONS = ("size_layout", "sku_prefix", "decimal", "total_label", "units_label", "item_layout")
REFERENCE_KEYS: dict[str, str] = {"lines": "lignes", "units": "unités", "total": "total"}
# champs absents des éditeurs de Paramètres : reportés tels quels quand ces éditeurs enregistrent
HIDDEN_FIELDS = ("logo", *TEXT_OPTIONS, *LIST_OPTIONS, "reference")

# Variantes acceptées quand le format est saisi à la main (ex. dans Google Sheets)
_ALIASES: dict[str, str] = {
    "qty": "qty", "qte": "qty", "quantite": "qty", "quantity": "qty",
    "unit price gross": "unit_price_gross", "pu ht": "unit_price_gross", "pu ht brut": "unit_price_gross",
    "pu brut": "unit_price_gross",
    "unit price net": "unit_price_net", "pu net": "unit_price_net", "pu": "unit_price_net",
    "prix net": "unit_price_net",
    "total": "total", "total ht": "total", "montant": "total",
    "public price": "public_price", "prix public": "public_price", "prix public ttc": "public_price",
}
_TABLE_ALIASES: dict[str, str] = {
    **_ALIASES,
    "sku": "sku", "sku reference": "sku", "reference": "sku", "ref": "sku",
    "description": "description", "designation": "description",
    "sizes": "sizes", "tailles quantites": "sizes", "taille quantite": "sizes", "tailles": "sizes", "taille": "sizes",
    "barcode": "barcode", "code barres ean": "barcode", "code barres": "barcode", "code barre": "barcode", "ean": "barcode",
    "gencod": "barcode",
}


def normalize_label(text: str) -> str:
    """Minuscules, sans accents ni ponctuation : « PU HT (brut) » -> « pu ht brut »."""
    s = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


_normalize = normalize_label


def _squash(text: str) -> str:
    """Lettres et chiffres seulement, en minuscules : « GB137  5548 50 » -> « gb137554850 »."""
    return re.sub(r"[^a-z0-9]+", "", unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode().lower())


_FR_VAT_RE = re.compile(r"^fr[0-9a-z]{2}(\d{9})$")


def supplier_in_text(match: str, text: str) -> bool:
    """Le texte identifiant d'un fournisseur (nom, domaine, n° de TVA…) figure-t-il dans ce document ?

    Tolérant à la mise en page des PDF : ponctuation et espaces irréguliers ignorés (« GB137  5548 50 ») ; un n° de TVA
    coupé sur deux lignes (« FR 55 » … « 403 419 393 ») est retrouvé par son SIREN (les 9 derniers chiffres d'une TVA française).
    """
    key = _squash(match)
    if not key:
        return False
    if normalize_label(match) in normalize_label(text):
        return True
    squashed = _squash(text)
    is_identifier = len(key) >= 8 and any(c.isdigit() for c in key)  # n° de TVA, SIREN… ; pas un nom (« adidas France »)
    if is_identifier and key in squashed:
        return True
    fr = _FR_VAT_RE.match(key)
    return bool(fr and fr.group(1) in squashed)


def field_key(text: str) -> Optional[str]:
    """Clé interne d'une colonne à partir de sa clé, de son libellé ou d'un alias ; None si inconnue."""
    return _ALIASES.get(_normalize(text))


def table_field_key(text: str) -> Optional[str]:
    """Comme field_key, en acceptant aussi SKU / Référence et Description."""
    return _TABLE_ALIASES.get(_normalize(text))


def columns_from_text(text: str) -> list[str]:
    """« Qté, PU Net, Total » -> ['qty', 'unit_price_net', 'total'].

    Les jetons non reconnus sont conservés tels quels (en minuscules) pour que la validation puisse les signaler
    au lieu de les perdre silencieusement.
    """
    out: list[str] = []
    for token in str(text or "").split(","):
        token = token.strip()
        if token:
            out.append(field_key(token) or token.lower())
    return out


def columns_to_text(columns: list[str]) -> str:
    """['qty', 'total'] -> « Qté, Total » (lisible dans un tableur)."""
    return ", ".join(FIELD_LABELS.get(c, c) for c in columns)


def table_from_text(text: str) -> dict[str, str]:
    """« Qté = Quantité Totale ; PU Net = Prix Net » -> {'qty': 'Quantité Totale', 'unit_price_net': 'Prix Net'}.

    Les champs non reconnus sont conservés tels quels pour être signalés par la validation.
    """
    out: dict[str, str] = {}
    for part in str(text or "").split(";"):
        key, sep, label = part.partition("=")
        if sep and key.strip() and label.strip():
            out[table_field_key(key) or key.strip().lower()] = label.strip()
    return out


def table_to_text(table: dict[str, str]) -> str:
    """{'qty': 'Quantité Totale'} -> « Qté = Quantité Totale » (lisible et modifiable dans un tableur)."""
    return " ; ".join(f"{TABLE_FIELDS.get(k, k)} = {v}" for k, v in table.items() if str(v).strip())


def validate_format(name: str, columns: list[str]) -> list[str]:
    """Erreurs d'un format « colonnes de fin de ligne » (liste vide = valide)."""
    errors: list[str] = []
    if not name.strip():
        errors.append("nom du fournisseur requis")
    if not columns:
        errors.append("au moins une colonne requise")
        return errors
    unknown = [c for c in columns if c not in FIELD_LABELS]
    if unknown:
        errors.append(f"colonne(s) inconnue(s) : {', '.join(unknown)} (permises : {', '.join(FIELD_LABELS.values())})")
    dupes = sorted({c for c in columns if columns.count(c) > 1})
    if dupes:
        errors.append(f"colonne(s) en double : {', '.join(FIELD_LABELS.get(c, c) for c in dupes)}")
    if "qty" not in columns:
        errors.append("la colonne « Qté » est indispensable")
    return errors


def validate_table(name: str, table: dict[str, str]) -> list[str]:
    """Erreurs d'un modèle par en-têtes (liste vide = valide)."""
    errors: list[str] = []
    if not name.strip():
        errors.append("nom du fournisseur requis")
    unknown = [k for k in table if k not in TABLE_FIELDS]
    if unknown:
        errors.append(f"champ(s) inconnu(s) : {', '.join(unknown)} (permis : {', '.join(TABLE_FIELDS.values())})")
    has = lambda k: bool(str(table.get(k, "")).strip())  # noqa: E731
    if has("qty"):
        if not (has("sku") or has("description")):
            errors.append("indiquez l'en-tête de la colonne « SKU / Référence » (ou au moins « Description »)")
    elif not (has("sku") and any(has(k) for k in ("unit_price_gross", "unit_price_net", "total", "public_price"))):
        # sans colonne Qté, les quantités sont lues dans une grille « Taille: / Quantité: » sous chaque article
        errors.append(
            "indiquez l'en-tête de la colonne « Qté » (ou, si les quantités sont dans une grille Taille / Quantité "
            "sous chaque article, au moins « SKU / Référence » et un prix)"
        )
    labels = [normalize_label(v) for v in table.values() if str(v).strip()]
    dupes = sorted({v for v in labels if labels.count(v) > 1})
    if dupes:
        errors.append(f"même en-tête utilisé pour plusieurs champs : {', '.join(dupes)}")
    return errors


def formats_from_doc(doc: dict) -> tuple[dict[str, list[str]], dict[str, dict], list[str]]:
    """Document de config -> (formats « fin de ligne » {nom: colonnes}, modèles par en-têtes {nom: modèle}, problèmes).

    Un modèle = {"table": {champ: libellé d'en-tête}, "match": texte qui identifie le fournisseur}.
    Les formats invalides sont ignorés (et signalés) plutôt que de bloquer toute l'application.
    """
    profiles: dict[str, list[str]] = {}
    templates: dict[str, dict] = {}
    problems: list[str] = []
    seen: set[str] = set()
    for n, entry in enumerate(doc.get("formats", []), start=1):
        name = str(entry.get("name") or "").strip()
        label = f"« {name} »" if name else f"n°{n}"
        table = {str(k): str(v) for k, v in (entry.get("table") or {}).items() if str(v).strip()}
        if table:
            errors = validate_table(name, table)
            system = str(entry.get("size_system") or "").strip().upper()
            if system and system not in SIZE_SYSTEMS:
                errors.append(f"système de tailles « {system} » inconnu (permis : vide = FR/EU, {', '.join(SIZE_SYSTEMS)})")
            errors += validate_options(entry)
        else:
            columns = [str(c) for c in entry.get("columns", [])]
            errors = validate_format(name, columns)
        if not errors and name.lower() in seen:
            errors.append("nom en double")
        if errors:
            problems.append(f"Format {label} ignoré : {' ; '.join(errors)}")
            continue
        seen.add(name.lower())
        if table:
            templates[name] = {
                "table": table,
                "match": str(entry.get("match") or "").strip(),
                "size_system": str(entry.get("size_system") or "").strip().upper(),  # vide = tailles déjà FR/EU
                "size_chart": str(entry.get("size_chart") or "").strip(),  # tableau par défaut (type de produit inconnu)
                # si la désignation ne contient ni marque ni type reconnus (fournisseur = la marque, fournisseur de chaussures…)
                "default_vendor": str(entry.get("default_vendor") or "").strip(),
                "default_type": str(entry.get("default_type") or "").strip(),
                **template_options(entry),  # options facultatives : présentes seulement si renseignées
            }
        else:
            profiles[name] = columns
    return profiles, templates, problems


def profiles_from_doc(doc: dict) -> tuple[dict[str, list[str]], list[str]]:
    """Formats « colonnes de fin de ligne » utilisables + problèmes rencontrés (tous formats confondus)."""
    profiles, _, problems = formats_from_doc(doc)
    return profiles, problems


def upsert_template(
    doc: dict, name: str, table: dict[str, str], match: str = "", notes: str = "", size_system: str = "", size_chart: str = "",
    default_vendor: str = "", default_type: str = "", options: Optional[dict] = None,
) -> dict:
    """Ajoute (ou remplace, même nom sans tenir compte de la casse) un modèle par en-têtes ; retourne le nouveau doc.

    `options` = options facultatives (size_layout, ignore_lines…, voir template_options) ; le logo existant est conservé.
    """
    entry = {"name": name.strip(), "table": {k: v for k, v in table.items() if str(v).strip()}, "match": match.strip()}
    entry.update({k: v.strip() for k, v in (("size_system", size_system.upper()), ("size_chart", size_chart),
                                           ("default_vendor", default_vendor), ("default_type", default_type)) if v.strip()})
    entry.update(template_options(options or {}))
    entry["notes"] = notes
    formats = [f for f in doc.get("formats", []) if str(f.get("name", "")).strip().lower() != name.strip().lower()]
    return {**doc, "formats": keep_logos(doc.get("formats", []), [*formats, entry])}


def keep_logos(old_formats: list[dict], new_formats: list[dict]) -> list[dict]:
    """Reporte le champ `logo` des anciens formats sur les nouveaux de même nom (casse ignorée).

    Les éditeurs de formats reconstruisent chaque entrée sans le logo : sans ce report, il serait effacé à l'enregistrement.
    """
    return keep_hidden_fields(old_formats, new_formats, ("logo",))


def keep_hidden_fields(old_formats: list[dict], new_formats: list[dict], keys: tuple[str, ...] = HIDDEN_FIELDS) -> list[dict]:
    """Reporte les champs `keys` des anciens formats sur les nouveaux de même nom quand ils y manquent (casse ignorée).

    Les éditeurs de Paramètres n'affichent ni le logo ni les options avancées : sans ce report, ils seraient effacés.
    """
    old = {str(f.get("name", "")).strip().lower(): f for f in old_formats}
    out = []
    for f in new_formats:
        prev = old.get(str(f.get("name", "")).strip().lower(), {})
        missing = {k: prev[k] for k in keys if _filled(prev.get(k)) and not _filled(f.get(k))}
        out.append({**f, **missing} if missing else f)
    return out


def _filled(value) -> bool:
    return bool(value) if isinstance(value, (list, dict)) else bool(str(value or "").strip())


# ----------------------------- Options facultatives d'un modèle -----------------------------
def _text_list(value) -> list[str]:
    """Liste de textes : liste JSON, ou texte séparé par « ; » (Google Sheet)."""
    items = value if isinstance(value, list) else str(value or "").split(";")
    return [str(v).strip() for v in items if str(v).strip()]


def reference_from_text(text) -> dict:
    """« lignes = 6 ; unités = 7 ; total = 322.34 » (ou dict) -> {"lines": 6, "units": 7, "total": 322.34}."""
    if isinstance(text, dict):
        raw = {k: text.get(k) for k in REFERENCE_KEYS if k in text}
    else:
        labels = {normalize_label(v): k for k, v in REFERENCE_KEYS.items()}
        raw = {}
        for part in str(text or "").split(";"):
            key, sep, value = part.partition("=")
            if sep and normalize_label(key) in labels:
                raw[labels[normalize_label(key)]] = value.strip()
    out: dict = {}
    for k, v in raw.items():
        try:
            out[k] = float(str(v).replace(",", ".")) if k == "total" else int(str(v))
        except ValueError:
            continue  # valeur illisible : ignorée (information de diagnostic seulement)
    return out


def reference_to_text(reference: dict) -> str:
    """{"lines": 6, "units": 7, "total": 322.34} -> « lignes = 6 ; unités = 7 ; total = 322.34 »."""
    return " ; ".join(f"{REFERENCE_KEYS[k]} = {reference[k]}" for k in REFERENCE_KEYS if k in (reference or {}))


def template_options(entry: dict) -> dict:
    """Options facultatives renseignées d'un format ; clés absentes si vides : les modèles existants restent identiques.

    size_layout : disposition des tailles (SIZE_LAYOUTS) ; sku_prefix : libellé devant la référence dans la désignation
    (« Art.-Nr. ») ; decimal : séparateur décimal ; total_label / units_label : libellés du total HT et du total d'unités
    imprimés ; ignore_lines : textes des lignes du tableau à ignorer ; page_break_labels : lignes de report de page qui ne
    ferment pas le tableau ; reference : lignes, unités et total de la facture exemple (diagnostic).
    """
    out: dict = {}
    for key in TEXT_OPTIONS:
        value = str(entry.get(key) or "").strip()
        if value:
            out[key] = value.lower() if key in ("size_layout", "item_layout") else value
    for key in LIST_OPTIONS:
        values = _text_list(entry.get(key))
        if values:
            out[key] = values
    reference = reference_from_text(entry.get("reference"))
    if reference:
        out["reference"] = reference
    return out


def validate_options(entry: dict) -> list[str]:
    """Erreurs des options facultatives d'un modèle (liste vide = valides)."""
    opts = template_options(entry)
    errors: list[str] = []
    if opts.get("size_layout", "") not in SIZE_LAYOUTS:
        errors.append(f"disposition des tailles « {opts['size_layout']} » inconnue (permises : vide, {', '.join(k for k in SIZE_LAYOUTS if k)})")
    if opts.get("item_layout", "") not in ITEM_LAYOUTS:
        errors.append(f"disposition des articles « {opts['item_layout']} » inconnue (permises : vide, stacked)")
    if opts.get("decimal", "") not in DECIMALS:
        errors.append(f"séparateur décimal « {opts['decimal']} » inconnu (permis : vide, « , » ou « . »)")
    if opts.get("size_layout") in ("pairs", "column") and not str((entry.get("table") or {}).get("sizes") or "").strip():
        errors.append("tailles en colonne : indiquez l'en-tête de la colonne « Tailles / Quantités »")
    return errors
