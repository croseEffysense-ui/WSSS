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
from dataclasses import dataclass, field
from typing import Optional

from .sizes import SIZE_PATTERNS, SIZE_SYSTEMS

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
    # une seule taille par ligne (« M », « 42 ») : jamais lue comme « taille / qté » (« 10/12 » reste une taille)
    "size": "Taille (une par ligne)",
    "color": "Couleur",  # couleur de l'article : prioritaire sur la couleur trouvée dans la désignation
}
# champs qui s'excluent : une colonne « Taille » simple OU une répartition « Tailles / Quantités »
EXCLUSIVE_FIELDS = (("size", "sizes"),)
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
# Type de fichier lu par un modèle (option `source`) : vide = PDF (tous les modèles existants), « tableur » = CSV / XLSX
SOURCE_PDF, SOURCE_TABULAR = "pdf", "tableur"
SOURCE_LABELS: dict[str, str] = {SOURCE_PDF: "PDF", SOURCE_TABULAR: "CSV/XLSX"}
SOURCE_EXTENSIONS: dict[str, tuple[str, ...]] = {SOURCE_PDF: ("pdf",), SOURCE_TABULAR: ("csv", "xlsx")}
_TABULAR_WORDS = {"tableur", "csv", "xlsx", "csv xlsx", "excel"}
# listes de textes (« ; » dans le Google Sheet) ; forced_checks : ancien forçage des contrôles (supprimé), conservé en
# lecture pour les modèles existants (aller-retour du Sheet sans perte), jamais écrit ni utilisé par l'application ;
# single_word : en-têtes des colonnes qui n'ont qu'un mot par ligne (« CLR ») : le texte suivant va à la colonne voisine
LIST_OPTIONS = ("ignore_lines", "page_break_labels", "forced_checks", "single_word",
                "headers")  # headers : en-têtes du fichier tableur exemple (signature qui reconnaît le fournisseur)
ITEM_LAYOUTS: dict[str, str] = {
    "": "une ligne par article (référence et quantité sur la même ligne)",
    "stacked": "article sur plusieurs lignes : la référence, puis les quantités et prix sur une ligne suivante",
}
TEXT_OPTIONS = ("size_layout", "sku_prefix", "decimal", "total_label", "units_label", "item_layout",
                "size_pattern",  # size_pattern : taille écrite dans la désignation (sizes.SIZE_PATTERNS)
                # modèles tableur : type de fichier, feuille XLSX, n° de la ligne d'en-tête, séparateur CSV
                "source", "sheet", "header_row", "csv_sep")
# options des modèles tableur : colonnes rangées en fin d'onglet dans le Sheet (les colonnes existantes ne bougent pas)
TABULAR_OPTIONS = ("source", "sheet", "header_row", "csv_sep", "headers")
CSV_SEPARATORS: dict[str, str] = {"": "automatique", ";": "point-virgule ;", ",": "virgule ,", "tab": "tabulation"}
REFERENCE_KEYS: dict[str, str] = {"lines": "lignes", "units": "unités", "total": "total"}
# Versions d'un modèle : une ligne par version, même nom de fournisseur. Absents = version 1, non archivée.
# version : n° (1, 2, 3…) ; version_label : libellé libre (« factures depuis mars 2026 ») ; created : date de création ;
# archived : version masquée (ni proposée, ni utilisée par la détection), jamais supprimée.
VERSION_FIELDS = ("version", "version_label", "created", "archived")
VERSION_SEP = " · v"  # clé d'une ancienne version : « Carhartt WIP · v1 » ; la version actuelle garde le nom seul
_YES = {"oui", "yes", "true", "vrai", "x", "1"}
# champs absents des éditeurs de Paramètres : reportés tels quels quand ces éditeurs enregistrent
HIDDEN_FIELDS = ("logo", *TEXT_OPTIONS, *LIST_OPTIONS, "reference", "created")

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
    # « taille » seul reste « Tailles / Quantités » (modèles existants) ; la taille simple a son libellé complet
    "size": "size", "taille une par ligne": "size", "taille unique par ligne": "size",
    "color": "color", "couleur": "color", "couleurs": "color", "coloris": "color", "colour": "color",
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


def template_source(template: Optional[dict]) -> str:
    """Type de fichier d'un modèle : SOURCE_TABULAR si `source` vaut « tableur » (ou « CSV », « XLSX »…), sinon SOURCE_PDF."""
    return SOURCE_TABULAR if normalize_label((template or {}).get("source") or "") in _TABULAR_WORDS else SOURCE_PDF


def source_of_file(file_name: str) -> Optional[str]:
    """Type d'un fichier déposé d'après son extension (« facture.XLSX » -> SOURCE_TABULAR) ; None si non accepté."""
    ext = str(file_name or "").rsplit(".", 1)[-1].lower() if "." in str(file_name or "") else ""
    return next((s for s, exts in SOURCE_EXTENSIONS.items() if ext in exts), None)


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
    for a, b in EXCLUSIVE_FIELDS:
        if has(a) and has(b):
            errors.append(f"« {TABLE_FIELDS[a]} » et « {TABLE_FIELDS[b]} » ne vont pas ensemble : gardez-en un seul "
                          "(une taille par ligne, ou plusieurs tailles et quantités par article)")
    return errors


def formats_from_doc(doc: dict) -> tuple[dict[str, list[str]], dict[str, dict], list[str]]:
    """Document de config -> (formats « fin de ligne » {nom: colonnes}, modèles par en-têtes {nom: modèle}, problèmes).

    Un modèle = {"table": {champ: libellé d'en-tête}, "match": texte qui identifie le fournisseur}.
    Les formats invalides sont ignorés (et signalés) plutôt que de bloquer toute l'application.
    """
    profiles: dict[str, list[str]] = {}
    versions: dict[str, list[tuple[int, str, dict]]] = {}  # fournisseur (minuscules) -> [(n° de version, nom, modèle)]
    problems: list[str] = []
    seen: set[str] = set()  # noms des formats « colonnes »
    seen_versions: set[tuple[str, int]] = set()  # (fournisseur, version) des modèles par en-têtes
    for n, entry in enumerate(doc.get("formats", []), start=1):
        name = str(entry.get("name") or "").strip()
        label = f"« {name} »" if name else f"n°{n}"
        table = {str(k): str(v) for k, v in (entry.get("table") or {}).items() if str(v).strip()}
        version = entry_version(entry)
        if table:
            errors = validate_table(name, table)
            system = str(entry.get("size_system") or "").strip().upper()
            if system and system not in SIZE_SYSTEMS:
                errors.append(f"système de tailles « {system} » inconnu (permis : vide = FR/EU, {', '.join(SIZE_SYSTEMS)})")
            errors += validate_options(entry)
            if not version:
                errors.append(f"n° de version « {entry.get('version')} » illisible (un nombre entier : 1, 2, 3…)")
            if not errors and (name.lower() in seen or (name.lower(), version) in seen_versions):
                errors.append("nom en double" if version == 1 else f"version {version} en double")
        else:
            columns = [str(c) for c in entry.get("columns", [])]
            errors = validate_format(name, columns)
            if not errors and (name.lower() in seen or any(s == name.lower() for s, _ in seen_versions)):
                errors.append("nom en double")
        if errors:
            label += f" (version {version})" if table and version > 1 else ""
            problems.append(f"Format {label} ignoré : {' ; '.join(errors)}")
            continue
        if table:
            seen_versions.add((name.lower(), version))
            if is_archived(entry):
                continue  # version archivée : conservée dans la config, absente de l'application
            versions.setdefault(name.lower(), []).append((version, name, {
                "table": table,
                "match": str(entry.get("match") or "").strip(),
                "size_system": str(entry.get("size_system") or "").strip().upper(),  # vide = tailles déjà FR/EU
                "size_chart": str(entry.get("size_chart") or "").strip(),  # tableau par défaut (type de produit inconnu)
                # si la désignation ne contient ni marque ni type reconnus (fournisseur = la marque, fournisseur de chaussures…)
                "default_vendor": str(entry.get("default_vendor") or "").strip(),
                "default_type": str(entry.get("default_type") or "").strip(),
                **template_options(entry),  # options facultatives : présentes seulement si renseignées
                **{k: str(entry[k]).strip() for k in ("version_label", "created") if str(entry.get(k) or "").strip()},
            }))
        else:
            seen.add(name.lower())
            profiles[name] = columns
    # Clés : la version actuelle (n° le plus élevé non archivé) garde le nom du fournisseur, les anciennes deviennent
    # « Nom · v1 »… Ordre : version actuelle d'abord, puis les plus récentes (à lecture égale, la détection garde la première).
    # Fournisseur avec des versions PDF et tableur : la version actuelle de chaque type est la plus récente de ce type ;
    # le nom seul reste à la version PDF actuelle (clés des modèles PDF inchangées), le tableur actuel devient « Nom · vN ».
    templates: dict[str, dict] = {}
    for rows in versions.values():
        rows.sort(key=lambda r: -r[0])
        supplier = rows[0][1]
        sources = [template_source(tpl) for _, _, tpl in rows]
        bare = sources.index(SOURCE_PDF) if SOURCE_PDF in sources else 0
        mixed = len(set(sources)) > 1
        # ordre : nom seul d'abord (la détection garde la première à lecture égale), puis les plus récentes
        for i in [bare, *(j for j in range(len(rows)) if j != bare)]:
            version, _, tpl = rows[i]
            current = sources.index(sources[i]) == i  # la plus récente de son type
            templates[supplier if i == bare else version_key(supplier, version)] = {
                **tpl, "supplier": supplier, "version": version, **({"current": True} if mixed and current else {}),
            }
    return profiles, templates, problems


def profiles_from_doc(doc: dict) -> tuple[dict[str, list[str]], list[str]]:
    """Formats « colonnes de fin de ligne » utilisables + problèmes rencontrés (tous formats confondus)."""
    profiles, _, problems = formats_from_doc(doc)
    return profiles, problems


def upsert_template(
    doc: dict, name: str, table: dict[str, str], match: str = "", notes: str = "", size_system: str = "", size_chart: str = "",
    default_vendor: str = "", default_type: str = "", options: Optional[dict] = None,
    version: Optional[int] = None, version_label: str = "", created: str = "",
) -> dict:
    """Ajoute (ou remplace) un modèle par en-têtes ; retourne le nouveau doc.

    `version` : n° de la version à remplacer ou à créer (voir next_version) ; None = la version actuelle (n° le plus élevé
    non archivé), ou la version 1 d'un nouveau fournisseur. Les autres versions du fournisseur ne sont jamais touchées.
    `options` = options facultatives (size_layout, ignore_lines…, voir template_options) ; le logo existant est conservé,
    ainsi que le libellé et la date d'une version remplacée (sauf s'ils sont donnés).
    """
    key = name.strip().lower()
    if version is None:
        version = current_version(doc, name) or 1
    entry = {"name": name.strip(), "table": {k: v for k, v in table.items() if str(v).strip()}, "match": match.strip()}
    entry.update({k: v.strip() for k, v in (("size_system", size_system.upper()), ("size_chart", size_chart),
                                           ("default_vendor", default_vendor), ("default_type", default_type)) if v.strip()})
    entry.update(template_options(options or {}))
    if version > 1:
        entry["version"] = version
    entry.update({k: v.strip() for k, v in (("version_label", version_label), ("created", created)) if v.strip()})
    entry["notes"] = notes
    old = doc.get("formats", [])
    same = lambda f: str(f.get("name", "")).strip().lower() == key and entry_version(f) == version  # noqa: E731
    prev = next((f for f in old if same(f)), {})
    entry.update({k: prev[k] for k in ("version_label", "created") if _filled(prev.get(k)) and not _filled(entry.get(k))})
    formats = [entry if same(f) else f for f in old] if prev else [*old, entry]  # la version remplacée garde sa place
    return {**doc, "formats": keep_logos(old, formats)}


# ----------------------------- Versions d'un modèle -----------------------------
def entry_version(entry: dict) -> int:
    """N° de version d'une ligne de modèle : 1 si absent ; 0 si illisible (« deux »). Accepte 2, « 2 », « v2 »."""
    raw = entry.get("version")
    if raw is None or str(raw).strip() == "":
        return 1
    if isinstance(raw, bool):
        return 0
    if isinstance(raw, (int, float)):
        return int(raw) if raw >= 1 and int(raw) == raw else 0
    m = re.fullmatch(r"v?\s*(\d+)(?:\.0+)?", str(raw).strip().lower())
    return int(m.group(1)) if m and int(m.group(1)) >= 1 else 0


def is_archived(entry: dict) -> bool:
    """Version archivée ? (true, « oui », « x »…)."""
    raw = entry.get("archived")
    return raw is True or str(raw or "").strip().lower() in _YES


def version_key(supplier: str, version: int) -> str:
    """Clé d'une ANCIENNE version dans les modèles chargés : « Carhartt WIP · v1 »."""
    return f"{supplier}{VERSION_SEP}{version}"


def _rows_of(doc: dict, name: str) -> list[dict]:
    key = str(name).strip().lower()
    return [f for f in doc.get("formats", []) if str(f.get("name", "")).strip().lower() == key and f.get("table")]


def current_version(doc: dict, name: str, source: Optional[str] = None) -> int:
    """N° de la version actuelle d'un fournisseur (le plus élevé non archivé) ; 0 s'il n'en a aucune.
    `source` : seulement parmi les versions de ce type de fichier (SOURCE_PDF / SOURCE_TABULAR)."""
    rows = [f for f in _rows_of(doc, name) if not is_archived(f) and (source is None or template_source(f) == source)]
    return max((entry_version(f) for f in rows), default=0)


def next_version(doc: dict, name: str) -> int:
    """N° d'une nouvelle version : le plus élevé existant (archivées comprises) + 1 ; 1 pour un nouveau fournisseur."""
    return max((entry_version(f) for f in _rows_of(doc, name)), default=0) + 1


def archive_version(doc: dict, name: str, version: int) -> dict:
    """Marque une version archivée (rien n'est supprimé) ; ValueError si elle n'existe pas."""
    key, found = str(name).strip().lower(), False
    formats = []
    for f in doc.get("formats", []):
        if str(f.get("name", "")).strip().lower() == key and f.get("table") and entry_version(f) == version:
            f, found = {**f, "archived": True}, True
        formats.append(f)
    if not found:
        raise ValueError(f"version {version} du modèle « {name} » introuvable")
    return {**doc, "formats": formats}


def supplier_versions(templates: dict[str, dict]) -> dict[str, list[str]]:
    """{fournisseur: [clés de ses versions utilisables, version actuelle d'abord]} (une seule clé sans versions)."""
    out: dict[str, list[str]] = {}
    for key, tpl in templates.items():
        out.setdefault(tpl.get("supplier", key), []).append(key)
    return out


def supplier_sources(templates: dict[str, dict], supplier: str) -> list[str]:
    """Types de fichier lus par les versions d'un fournisseur, PDF d'abord ([] s'il n'a aucun modèle par en-têtes)."""
    found = {template_source(t) for k, t in templates.items() if t.get("supplier", k) == supplier}
    return [s for s in SOURCE_LABELS if s in found]


def source_versions(templates: dict[str, dict], keys: list[str], source: str) -> list[str]:
    """Clés des versions `keys` qui lisent ce type de fichier (ordre conservé : version actuelle d'abord)."""
    return [k for k in keys if template_source(templates.get(k)) == source]


def current_key(templates: dict[str, dict], supplier: str, source: str) -> str:
    """Clé de la version actuelle d'un fournisseur pour un type de fichier (le nom seul s'il n'a qu'un type)."""
    keys = source_versions(templates, supplier_versions(templates).get(supplier, []), source)
    return next((k for k in keys if templates[k].get("current")), keys[0] if keys else supplier)


# ----------------------------- Fichier déposé sur la carte d'un fournisseur -----------------------------
DROP_READ, DROP_MISMATCH, DROP_CREATE, DROP_UNSUPPORTED = "lire", "autre_type", "creer", "refus"
# champs d'une version repris pour créer le premier modèle d'un autre type de fichier : ils décrivent le fournisseur,
# pas la mise en page (colonnes, options de lecture PDF, total, notes : propres à chaque type, jamais repris)
IDENTITY_FIELDS = ("match", "default_vendor", "default_type", "size_system", "size_chart", "sku_prefix")


@dataclass(frozen=True)
class DropPlan:
    """Que faire du fichier déposé sur l'écran d'un fournisseur (calculé sans Streamlit, voir drop_plan)."""

    source: str  # type du fichier déposé (SOURCE_PDF / SOURCE_TABULAR), "" si non accepté
    action: str  # DROP_READ, DROP_MISMATCH, DROP_CREATE ou DROP_UNSUPPORTED
    model: str = ""  # lire : version actuelle de ce type ; créer : version dont l'identité est reprise
    message: str = ""
    seed: dict = field(default_factory=dict)  # créer : champs repris (IDENTITY_FIELDS renseignés)


def identity_fields(template: Optional[dict]) -> dict:
    """Champs d'une version repris par le premier modèle d'un autre type du même fournisseur (vides écartés)."""
    t = template or {}
    return {k: t[k] for k in IDENTITY_FIELDS if _filled(t.get(k))}


def drop_plan(templates: dict[str, dict], supplier: str, file_name: str, shown: str = "") -> DropPlan:
    """Fichier déposé sur l'écran du fournisseur `supplier`, type de facture affiché `shown` :
    - le fournisseur a un modèle de ce type et c'est le type affiché : lecture normale ;
    - il en a un, mais un autre type est affiché (changé à la main) : le fichier est gardé, retour proposé ;
    - il n'en a pas : création proposée, identité reprise de sa version actuelle (PDF d'abord).
    Le type affiché suit l'extension à chaque dépôt (interface) : seul un changement manuel donne « autre type »."""
    source = source_of_file(file_name) or ""
    if not source:
        return DropPlan("", DROP_UNSUPPORTED, message=f"« {file_name} » n'est ni un PDF, ni un CSV, ni un XLSX.")
    sources = supplier_sources(templates, supplier)
    label = SOURCE_LABELS[source]
    if not sources:  # ancien format « colonnes de fin de ligne » : PDF seulement, nom réservé
        if source == SOURCE_PDF:
            return DropPlan(source, DROP_READ, supplier)
        return DropPlan(source, DROP_UNSUPPORTED, message=f"Le format « {supplier} » ne lit que des PDF. Pour ce fichier "
                                                          f"{label}, créez un modèle depuis l'accueil (➕ CSV/XLSX).")
    if source in sources:
        if (shown or source) == source:
            return DropPlan(source, DROP_READ, current_key(templates, supplier, source))
        return DropPlan(source, DROP_MISMATCH, current_key(templates, supplier, source),
                        f"Le fichier déposé ({file_name}) est un {label} : les modèles {SOURCE_LABELS.get(shown, shown)} "
                        "ne peuvent pas le lire.")
    base = current_key(templates, supplier, sources[0])
    seed = identity_fields(templates.get(base))
    if source == SOURCE_TABULAR:  # un fichier CSV/XLSX n'a pas de n° de TVA : il est reconnu par ses colonnes
        seed.pop("match", None)
    return DropPlan(source, DROP_CREATE, base, f"{supplier} n'a pas encore de modèle {label}.", seed)


def attach_choices(templates: dict[str, dict]) -> list[str]:
    """Fournisseurs (modèles par en-têtes) auxquels rattacher un fichier inconnu, par ordre alphabétique."""
    return sorted(supplier_versions(templates), key=lambda s: normalize_label(s))


def version_caption(template: dict, current: bool = False) -> str:
    """« v2 — factures depuis mars 2026 · créée le 2026-11-30 (actuelle) »."""
    details = [d for d in (template.get("version_label", ""), f"créée le {template['created']}" if template.get("created") else "") if d]
    return f"v{template.get('version', 1)}" + (f" — {' · '.join(details)}" if details else "") + (" (actuelle)" if current else "")


def keep_logos(old_formats: list[dict], new_formats: list[dict]) -> list[dict]:
    """Reporte le champ `logo` des anciens formats sur les nouveaux de même nom (casse ignorée).

    Les éditeurs de formats reconstruisent chaque entrée sans le logo : sans ce report, il serait effacé à l'enregistrement.
    """
    return keep_hidden_fields(old_formats, new_formats, ("logo",))


def keep_hidden_fields(old_formats: list[dict], new_formats: list[dict], keys: tuple[str, ...] = HIDDEN_FIELDS) -> list[dict]:
    """Reporte les champs `keys` des anciens formats sur les nouveaux de même nom et même version quand ils y manquent
    (casse ignorée). Le logo, commun au fournisseur, est repris de n'importe laquelle de ses versions.

    Les éditeurs de Paramètres n'affichent ni le logo ni les options avancées : sans ce report, ils seraient effacés.
    """
    name_of = lambda f: str(f.get("name", "")).strip().lower()  # noqa: E731
    old = {(name_of(f), entry_version(f)): f for f in old_formats}
    logos = {name_of(f): f["logo"] for f in old_formats if _filled(f.get("logo"))}
    out = []
    for f in new_formats:
        prev = old.get((name_of(f), entry_version(f)), {})
        missing = {k: prev[k] for k in keys if _filled(prev.get(k)) and not _filled(f.get(k))}
        if "logo" in keys and not _filled(f.get("logo")) and "logo" not in missing and name_of(f) in logos:
            missing["logo"] = logos[name_of(f)]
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
    (« Art.-Nr. ») ; size_pattern : taille écrite dans la désignation (« M07 », voir sizes.SIZE_PATTERNS) ;
    decimal : séparateur décimal ; total_label / units_label : libellés du total HT et du total d'unités
    imprimés ; ignore_lines : textes des lignes du tableau à ignorer ; page_break_labels : lignes de report de page qui ne
    ferment pas le tableau ; reference : lignes, unités et total de la facture exemple (diagnostic).
    """
    out: dict = {}
    for key in TEXT_OPTIONS:
        value = str(entry.get(key) or "").strip()
        if key == "source" and value and normalize_label(value) in ({"pdf"} | _TABULAR_WORDS):
            value = SOURCE_TABULAR if template_source(entry) == SOURCE_TABULAR else ""  # PDF : rien d'écrit (modèles existants)
        elif key == "header_row" and re.fullmatch(r"\d+(?:\.0+)?", value):
            value = str(int(float(value)))  # « 3.0 » lu dans le Sheet -> « 3 »
        if value:
            out[key] = value.lower() if key in ("size_layout", "item_layout", "size_pattern") else value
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
    if opts.get("size_pattern", "") and opts["size_pattern"] not in SIZE_PATTERNS:
        errors.append(f"motif de taille « {opts['size_pattern']} » inconnu (permis : vide, {', '.join(SIZE_PATTERNS)})")
    if opts.get("decimal", "") not in DECIMALS:
        errors.append(f"séparateur décimal « {opts['decimal']} » inconnu (permis : vide, « , » ou « . »)")
    if opts.get("source", SOURCE_TABULAR) != SOURCE_TABULAR:
        errors.append(f"type de fichier « {opts['source']} » inconnu (permis : vide = PDF, « tableur » = CSV/XLSX)")
    if opts.get("header_row") and not (opts["header_row"].isdigit() and int(opts["header_row"]) >= 1):
        errors.append(f"ligne d'en-tête « {opts['header_row']} » illisible (un n° de ligne : 1, 2, 3…)")
    if opts.get("csv_sep", "") not in CSV_SEPARATORS:
        errors.append(f"séparateur CSV « {opts['csv_sep']} » inconnu (permis : vide, « ; », « , » ou « tab »)")
    if opts.get("size_layout") in ("pairs", "column") and not str((entry.get("table") or {}).get("sizes") or "").strip():
        errors.append("tailles en colonne : indiquez l'en-tête de la colonne « Tailles / Quantités »")
    headers = {t for f, label in (entry.get("table") or {}).items() for t in
               (normalize_label(p) for p in (str(label).split("+") if f in MULTI_COLUMN_FIELDS else [str(label)])) if t}
    for label in opts.get("single_word", []):
        if normalize_label(label) not in headers:
            errors.append(f"colonne d'un seul mot « {label} » : ce n'est pas un en-tête du modèle")
    return errors
