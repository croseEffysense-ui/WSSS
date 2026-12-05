"""Analyse complète d'un PDF : essaie toutes les méthodes de lecture, retient la plus cohérente et garde
la trace de tout (texte, positions, formats testés) pour le mode debug.

Les factures tableur (CSV, XLSX) passent par analyze_file -> analyze_tabular (converter/tabular_reader.py) ; leurs
lectures sont des « modèles par en-têtes » comme celles des PDF : toute la suite de la chaîne est commune.

Méthodes, de la plus spécifique à la plus générale :
1. modèles par en-têtes enregistrés (un par fournisseur, reconnu grâce à son texte `match`) ;
2. en-têtes de tableau reconnus automatiquement (« Quantité », « Prix Net »…) ;
3. formats « colonnes de fin de ligne » (références AAA-BBB-1234, méthode historique).
Module sans Streamlit : testable isolément.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import Optional

from .formats import (
    FIELD_LABELS, SOURCE_EXTENSIONS, SOURCE_LABELS, SOURCE_PDF, TABLE_FIELDS, normalize_label,
    source_of_file, supplier_in_text, template_source,
)
from .models import LineItem
from .pdf_parser import PdfExtractionError, extract_text, extract_text_plumber, parse_text
from .table_parser import Line, ParseOptions, TableTrace, extract_pages, pages_text, parse_pages

AUTO = "🔍 Détection automatique"
AUTO_TABLE = "📋 Tableau (en-têtes reconnus automatiquement)"
METHOD_TEMPLATE = "Modèle par en-têtes"
METHOD_AUTO_TABLE = "En-têtes reconnus automatiquement"
METHOD_TAIL = "Colonnes de fin de ligne"
_METHOD_RANK = {METHOD_TEMPLATE: 2, METHOD_AUTO_TABLE: 1, METHOD_TAIL: 0}
# Total d'unités annoncé par la facture : « Total units: 50 », « Nombre total de produits : 31 », « Quantité totale : 12 »
DECLARED_UNITS_RE = re.compile(
    r"(?:total\s+(?:units?|unit[ée]s|pi[eè]ces|quantit[ée]s?|qt[ée]s?|articles|pairs|paires)"
    r"|nombre\s+(?:total\s+)?de\s+(?:produits|pi[eè]ces|articles|paires)"
    r"|quantit[ée]\s+totale(?:\s+livr[ée]e)?)\s*:?\s*(\d{1,6})(?![\d.,])",
    re.I,
)


# Lignes de frais portées par la facture (« Delivery Charge Non UK Over £425 ») : jamais des produits Shopify
NON_PRODUCT_RE = re.compile(
    r"^\s*(?:"
    r"(?:delivery|shipping|shipment|carriage|freight|postage|handling)\s+(?:charges?|costs?|fees?|&\s*handling|and\s+handling)\b"  # « Delivery Charge … »
    r"|(?:delivery|shipping|shipment|carriage|freight|postage|handling|transport|livraison)\s*$"  # le mot seul : « Shipment »
    r"|frais\s+(?:de\s+)?(?:port|livraison|transport|exp[ée]dition)\b|port\s+et\s+emballage\b"
    r")",
    re.I,
)


def split_non_product_lines(items: list[LineItem]) -> tuple[list[LineItem], list[LineItem]]:
    """(lignes produits, lignes de frais retirées) : les frais sont gardés à part pour le contrôle du total imprimé."""
    kept = [i for i in items if not NON_PRODUCT_RE.match(i.description or "")]
    return kept, [i for i in items if NON_PRODUCT_RE.match(i.description or "")]


def declared_units(text: str) -> Optional[int]:
    """Total d'unités écrit sur la facture (le dernier trouvé), ou None s'il n'y en a pas."""
    found = DECLARED_UNITS_RE.findall(text or "")
    return int(found[-1]) if found else None


@dataclass
class Candidate:
    """Résultat d'une méthode de lecture."""

    name: str
    method: str
    items: list[LineItem] = field(default_factory=list)
    trace: Optional[TableTrace] = None
    columns: list[str] = field(default_factory=list)  # formats « fin de ligne »
    supplier_match: bool = False  # le texte `match` du modèle figure dans le PDF
    fees: list[LineItem] = field(default_factory=list)  # lignes de frais retirées (port, livraison…), hors CSV
    # fichier tableur : (niveau, colonnes ajoutées, colonnes disparues) par rapport au modèle (tabular_reader.signature_level)
    signature: tuple = ()

    @property
    def ok(self) -> int:
        return sum(1 for i in self.items if not i.warnings)

    @property
    def score(self) -> tuple[int, int, int, int]:
        """Fournisseur reconnu > lignes sans alerte > méthode la plus fiable > nombre de lignes.

        Un modèle dont le fournisseur n'est pas reconnu passe après la lecture automatique : à résultat égal,
        une facture Vans ne doit pas être présentée comme lue « avec le modèle Adidas ».
        """
        rank = _METHOD_RANK[self.method] if self.method != METHOD_TEMPLATE or self.supplier_match else 0
        return int(self.supplier_match), self.ok, rank, len(self.items)

    def describe(self) -> str:
        if self.method == METHOD_TAIL:
            return " → ".join(FIELD_LABELS[c] for c in self.columns)
        cols = self.trace.columns if self.trace else []
        return ", ".join(f"{TABLE_FIELDS[c.field]} = « {c.label} »" for c in cols if c.field) or "aucune colonne reconnue"


@dataclass
class Analysis:
    text: str = ""
    text_source: str = ""
    pages: list[list[Line]] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)
    chosen: Optional[Candidate] = None
    error: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def items(self) -> list[LineItem]:
        return self.chosen.items if self.chosen else []

    @property
    def declared_units(self) -> Optional[int]:
        """Total d'unités annoncé par la facture (pour le rapprochement avec les unités lues)."""
        return declared_units(self.text)

    @property
    def fees(self) -> list[LineItem]:
        """Lignes de frais retirées de la lecture retenue (jamais dans le CSV ; comptées dans le contrôle du total)."""
        return self.chosen.fees if self.chosen else []

    @property
    def table_trace(self) -> Optional[TableTrace]:
        """Trace par colonnes la plus utile au debug : celle du format retenu, sinon la détection automatique."""
        if self.chosen and self.chosen.trace:
            return self.chosen.trace
        auto = next((c for c in self.candidates if c.method == METHOD_AUTO_TABLE), None)
        return auto.trace if auto else None


def best_candidate(candidates: list[Candidate]) -> Optional[Candidate]:
    """Lecture retenue par la détection automatique : meilleur score parmi celles qui ont trouvé des articles
    (à score égal, la première : pour un fournisseur, sa version actuelle, rangée avant les anciennes)."""
    pool = [c for c in candidates if c.items]
    return max(pool, key=lambda c: c.score) if pool else None


def best_version(candidates: list[Candidate], versions: tuple[str, ...]) -> Optional[Candidate]:
    """Meilleure lecture parmi les versions d'un même modèle (`versions` : version actuelle d'abord) ; None si aucune
    n'a trouvé d'article. À lecture égale, la version la plus récente."""
    by_name = {c.name: c for c in candidates}
    return best_candidate([by_name[v] for v in versions if v in by_name])


def analyze(
    pdf_bytes: bytes,
    choice: str = AUTO,
    profiles: Optional[dict[str, list[str]]] = None,
    templates: Optional[dict[str, dict]] = None,
    versions: tuple[str, ...] = (),
) -> Analysis:
    """Lit le PDF avec toutes les méthodes disponibles. Ne lève pas d'exception : voir `Analysis.error`.

    `versions` : clés des versions du modèle choisi (version actuelle d'abord) ; la lecture retenue est alors la meilleure
    de ces versions (choix « Automatique » de la version). Vide : le modèle `choice` exactement."""
    profiles, templates = profiles or {}, templates or {}
    a = Analysis()
    try:
        a.pages = extract_pages(pdf_bytes)
    except PdfExtractionError as exc:
        a.notes.append(f"Positions des mots indisponibles (lecture par colonnes impossible) : {exc}")
    fallback = pages_text(a.pages).strip()
    # mots en faux gras = caractères imprimés en double et dédoublonnés par extract_pages
    fake_bold = sum(1 for page in a.pages for line in page for w in line.words if w.bold)
    try:
        if fake_bold:
            # faux gras : pypdf répète les mots imprimés 2 fois (« Total units:Total units: 5252 ») ; pdfplumber dédoublonne
            a.text, a.text_source = extract_text_plumber(pdf_bytes), "pdfplumber (faux gras dédoublonné)"
            a.notes.append(f"Faux gras : {fake_bold} mot(s) imprimé(s) en double, lus une seule fois.")
        else:
            a.text, a.text_source = extract_text(io.BytesIO(pdf_bytes)), "pypdf (mode mise en page)"
        if len(fallback) > 2 * len(a.text.replace(" ", "")):  # pypdf passe parfois à côté de presque tout le texte
            a.text, a.text_source = fallback, "pdfplumber (pypdf n'a lu qu'une petite partie du texte)"
    except PdfExtractionError as exc:
        if not fallback:
            a.error = str(exc)
            return a
        a.text, a.text_source = fallback, "pdfplumber (pypdf n'a pas trouvé de texte)"
        a.notes.append(f"pypdf : {exc}")

    norm_text = normalize_label(a.text)
    if a.pages:
        for name, tpl in templates.items():
            items, trace = parse_pages(a.pages, tpl["table"], ParseOptions.from_template(tpl))
            match = bool(tpl.get("match")) and supplier_in_text(tpl["match"], a.text)
            a.candidates.append(Candidate(name, METHOD_TEMPLATE, items, trace, supplier_match=match))
        items, trace = parse_pages(a.pages)
        a.candidates.append(Candidate(AUTO_TABLE, METHOD_AUTO_TABLE, items, trace))
    for name, columns in profiles.items():
        a.candidates.append(Candidate(name, METHOD_TAIL, parse_text(a.text, columns), columns=columns))

    skipped: list[str] = []
    for c in a.candidates:
        c.items, c.fees = split_non_product_lines(c.items)
        skipped = skipped or [i.description for i in c.fees]
    if skipped:
        a.notes.append(f"{len(skipped)} ligne(s) de frais ignorée(s) (pas des produits) : " + " ; ".join(skipped))

    return _choose(a, choice, versions)


def _choose(a: Analysis, choice: str, versions: tuple[str, ...]) -> Analysis:
    """Lecture retenue : la meilleure (détection automatique), celle du modèle choisi ou la meilleure de ses versions."""
    if choice == AUTO:
        a.chosen = best_candidate(a.candidates)
        if a.chosen is None:
            a.error = (
                "Aucun article détecté : ni tableau avec en-têtes (Référence, Quantité…) reconnu, ni référence de la "
                "forme AAA-BBB-1234. Activez 🐞 Mode debug (Paramètres Shopify → Avancé) pour voir ce que contient la facture "
                "et enregistrer un modèle pour ce fournisseur."
            )
        return a
    a.chosen = best_version(a.candidates, versions) if choice in versions else None
    a.chosen = a.chosen or next((c for c in a.candidates if c.name == choice), None)
    if a.chosen is None:
        a.error = f"Le modèle « {choice} » n'existe plus : choisissez-en un autre."
    elif not a.chosen.items:  # l'écran d'analyse le repère (chosen sans articles) pour proposer une nouvelle version
        a.error = "Aucun article lu avec ce modèle : la facture ne correspond pas à sa mise en page."
    return a


# ----------------------------- Factures tableur (CSV, XLSX) -----------------------------
def analyze_file(
    data: bytes,
    file_name: str,
    choice: str = AUTO,
    profiles: Optional[dict[str, list[str]]] = None,
    templates: Optional[dict[str, dict]] = None,
    versions: tuple[str, ...] = (),
) -> Analysis:
    """Analyse d'un fichier déposé, quel que soit son type : PDF -> analyze (inchangée), CSV / XLSX -> analyze_tabular.

    Seuls les modèles du même type de fichier sont essayés ; un modèle d'un autre type donne un message clair.
    """
    templates = templates or {}
    source = source_of_file(file_name)
    if source is None:
        exts = ", ".join(f".{e}" for exts in SOURCE_EXTENSIONS.values() for e in exts)
        return Analysis(error=f"Type de fichier non accepté : {exts} seulement.")
    if choice in templates and template_source(templates[choice]) != source:
        kind = SOURCE_LABELS[template_source(templates[choice])]
        return Analysis(error=f"Le modèle « {choice} » lit les factures {kind} : ce fichier est un {SOURCE_LABELS[source]}. "
                              "Choisissez le type de facture correspondant, ou un autre modèle.")
    same = {k: t for k, t in templates.items() if template_source(t) == source}
    versions = tuple(v for v in versions if v in same)
    if source == SOURCE_PDF:
        return analyze(data, choice, profiles, same, versions)
    return analyze_tabular(data, file_name, choice, same, versions)


def analyze_tabular(
    data: bytes, file_name: str, choice: str = AUTO, templates: Optional[dict[str, dict]] = None, versions: tuple[str, ...] = (),
) -> Analysis:
    """Lit un CSV / XLSX avec chaque modèle tableur, puis avec les en-têtes reconnus automatiquement. Ne lève pas
    d'exception : voir `Analysis.error`. Fournisseur reconnu = mêmes en-têtes que le modèle, ou son identifiant
    (n° de TVA…) présent dans le fichier."""
    from .tabular_reader import (  # import tardif : openpyxl n'est chargé que pour les tableurs
        SIGNATURE_SAME, TabularError, TabularOptions, comments, find_header_row, guess_mapping, parse_rows, read_table,
        signature_level,
    )

    a = Analysis(text_source="fichier tableur")
    tables: dict[tuple[str, str], object] = {}

    def table(sheet: str = "", sep: str = ""):
        if (sheet, sep) not in tables:
            tables[(sheet, sep)] = read_table(file_name, data, sheet, sep)
        return tables[(sheet, sep)]

    try:
        default = table()
    except TabularError as exc:
        a.error = str(exc)
        return a
    a.text = default.text
    a.notes += default.notes
    if default.separator:
        a.notes.append(f"CSV lu avec le séparateur « {default.separator} » ({default.encoding}).")
    for name, tpl in (templates or {}).items():
        opts = TabularOptions.from_template(tpl)
        try:
            tab = table(opts.sheet, opts.csv_sep)
        except TabularError as exc:
            a.notes.append(f"Modèle « {name} » : {exc}")
            a.candidates.append(Candidate(name, METHOD_TEMPLATE))
            continue
        header = find_header_row(tab.rows, tpl["table"], opts.header_row)
        items, trace = parse_rows(tab, tpl["table"], opts, header)
        signature = signature_level(tpl.get("headers") or [], tab.headers(header), tpl["table"]) if header is not None else ()
        match = (bool(signature) and signature[0] == SIGNATURE_SAME and bool(tpl.get("headers"))) or (
            bool(tpl.get("match")) and supplier_in_text(tpl["match"], tab.text))
        a.candidates.append(Candidate(name, METHOD_TEMPLATE, items, trace, supplier_match=match, signature=signature))
    header = find_header_row(default.rows)
    if header is not None:  # lecture générique : champs devinés d'après les libellés des en-têtes
        mapping = guess_mapping(default.headers(header), default.rows[header + 1 :])
        if "qty" in mapping or "sizes" in mapping:
            items, trace = parse_rows(default, mapping, None, header)
            a.candidates.append(Candidate(AUTO_TABLE, METHOD_AUTO_TABLE, items, trace))

    skipped: list[str] = []
    for c in a.candidates:
        c.items, c.fees = split_non_product_lines(c.items)
        skipped = skipped or [i.description for i in c.fees]
    if skipped:
        a.notes.append(f"{len(skipped)} ligne(s) de frais ignorée(s) (pas des produits) : " + " ; ".join(skipped))
    a = _choose(a, choice, versions)
    if a.chosen is not None and a.chosen.trace is not None:
        a.notes += [f"💬 Commentaire du fichier : {text}" for text in comments(a.chosen.trace)]
        if a.chosen.trace.problem:
            a.notes.append(a.chosen.trace.problem)
    if a.error and a.chosen is None and choice == AUTO:
        a.error = ("Aucun article détecté dans ce fichier : aucun modèle CSV/XLSX ne le lit et ses en-têtes (Référence, "
                   "Quantité…) ne sont pas reconnus. Créez un modèle CSV/XLSX pour ce fournisseur depuis l'accueil (➕).")
    return a
