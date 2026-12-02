"""Proposition automatique d'un modèle de facture à partir d'une facture exemple (assistant « Créer un nouveau modèle »).

100 % déterministe : positions des mots, libellés d'en-tête courants (HEADER_SYNONYMS) et arithmétique des lignes.
Principe « proposer puis mesurer » : plusieurs modèles candidats sont construits, chacun est appliqué à la facture
et mesuré avec les contrôles de quality.py (total imprimé retrouvé, unités annoncées, lignes sans alerte,
Qté × PU = Total) ; le meilleur est proposé. Candidats, du plus sûr au plus libre :
1. en-têtes reconnus par leurs libellés (lecture automatique), complétés des colonnes de texte voisines (« Couleur ») ;
2. mêmes en-têtes, colonnes chiffrées réattribuées d'après l'arithmétique (« Prix » ↔ « Prix Net », Total HT ↔ TTC) ;
3. en-têtes aux libellés inconnus : lignes d'en-tête classées d'après l'alignement des nombres en dessous,
   champs déduits des valeurs (références, quantités entières, prix, totaux, codes-barres, tailles).
Module sans Streamlit : testable isolément.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import permutations
from typing import Optional

from .analysis import DECLARED_UNITS_RE, METHOD_TEMPLATE, Analysis, Candidate, split_non_product_lines
from .formats import TABLE_FIELDS, normalize_label, supplier_in_text
from .identifiers import KIND_DOMAIN, Identifier, supplier_identifiers
from .models import LineItem
from .quality import (
    LINE_ABS_TOL, LINE_REL_TOL, PrintedTotal, amounts_close, best_total, fees, line_total, printed_totals,
)
from .table_parser import (
    BARCODE_RE, FOOTER_RE, ROLE_CONT, ROLE_FOOTER, ROLE_ITEM, SIZE_PAIR_RE, SKU_TOKEN_RE, Column, Line, ParseOptions, TableTrace,
    NUMERIC_FIELDS, assign_fields, cells, find_header, grid_row, learn_zones, merge_header, parse_amount, parse_pages,
    set_zones,
)

METHOD_LABELS = "en-têtes reconnus"
METHOD_ARITHMETIC = "en-têtes reconnus, chiffres réattribués par le calcul"
METHOD_VALUES = "déduit des valeurs sous l'en-tête"

MAX_HEADER_CANDIDATES = 5
# dispositions essayées pour chaque modèle candidat (formats.ITEM_LAYOUTS, formats.SIZE_LAYOUTS) : article sur une ou
# plusieurs lignes, grille de tailles avec ou sans libellés
LAYOUT_VARIANTS: tuple[dict, ...] = ({}, {"size_layout": "grid"}, {"item_layout": "stacked"},
                                     {"item_layout": "stacked", "size_layout": "grid"})
DATA_LINES = 60  # lignes analysées sous un en-tête pour en déduire les champs
MIN_RATIO = 0.6  # part minimale de cellules d'une colonne qui doivent avoir le profil (référence, nombre…)
ALIGN_TOL = 60  # points : écart maximal entre un nombre et le libellé de sa colonne pour compter comme aligné
MIN_FACTOR = 0.3  # remise maximale reconnue par le calcul : 70 %
PAGE_BREAK_RE = re.compile(r"\b(report|[àa] reporter|carried forward|brought forward|transport|[àa] suivre)\b", re.I)
_PERCENT_RE = re.compile(r"%")
_ALPHA_WORD_RE = re.compile(r"^[^\W\d_]{2,}$")
PAGE_NUMBER_RE = re.compile(r"\b(page|p\.?)\s*:?\s*\d+\s*(/\s*\d+)?|\b\d+\s*/\s*\d+\b", re.I)
LETTERHEAD_Y_TOL = 6  # points : une ligne d'en-tête de lettre revient à la même hauteur sur chaque page
COLOUR_LABEL_RE = re.compile(r"^(clr|col|colou?rs?|couleurs?|coloris|colori)$")  # en-tête d'une colonne Couleur (normalisé)


# ----------------------------- Structures -----------------------------
@dataclass(frozen=True)
class HeaderChoice:
    """Une ligne (ou un bloc de 1 à 3 lignes) d'en-tête possible."""

    page: int
    start: int  # index de la 1re ligne dans la page
    size: int
    text: str
    score: int = 0


@dataclass(frozen=True)
class ColumnInfo:
    """Une colonne de la facture, telle que montrée à l'utilisateur (« Prix Net | 46,05 · 39,00 · 55,00 »)."""

    label: str
    field: Optional[str]
    examples: tuple[str, ...]
    x0: float
    x1: float


@dataclass
class Evaluation:
    """Un modèle appliqué à la facture exemple, et sa mesure."""

    mapping: dict[str, str]
    options: dict
    method: str
    analysis: Analysis
    total: Optional[PrintedTotal]

    @property
    def items(self) -> list[LineItem]:
        return self.analysis.items

    @property
    def score(self) -> tuple[int, int, int, int, int]:
        """Total imprimé retrouvé > unités annoncées concordantes > lignes sans alerte > lignes cohérentes > lignes lues."""
        items = self.items
        declared = self.analysis.declared_units
        units_ok = int(declared is not None and declared == sum(i.qty for i in items))
        clean = sum(1 for i in items if not i.warnings)
        arithmetic = sum(1 for i in items if i.qty and i.unit_price_net is not None and i.total is not None
                         and amounts_close(i.qty * i.unit_price_net, i.total, LINE_ABS_TOL, LINE_REL_TOL))
        return int(self.total is not None), units_ok, clean, arithmetic, len(items)


@dataclass
class Proposal:
    """Modèle proposé pour une facture exemple, avec ce qu'il faut pour l'expliquer à l'utilisateur."""

    mapping: dict[str, str] = field(default_factory=dict)  # `table` du modèle : {champ: en-tête sur la facture}
    options: dict = field(default_factory=dict)  # options facultatives (formats.template_options)
    method: str = ""
    header: Optional[HeaderChoice] = None
    headers: list[HeaderChoice] = field(default_factory=list)  # autres en-têtes possibles, du plus probable au moins
    columns: list[ColumnInfo] = field(default_factory=list)
    evaluation: Optional[Evaluation] = None
    identifiers: list[Identifier] = field(default_factory=list)  # proposables (jamais les nôtres), TVA d'abord
    supplier_name: str = ""
    totals: list[PrintedTotal] = field(default_factory=list)
    features: list[str] = field(default_factory=list)  # ce qui a été reconnu, en langage simple
    problem: str = ""

    @property
    def items(self) -> list[LineItem]:
        return self.evaluation.items if self.evaluation else []

    @property
    def analysis(self) -> Optional[Analysis]:
        return self.evaluation.analysis if self.evaluation else None

    @property
    def match(self) -> str:
        """N° de TVA proposé (1er identifiant de type TVA), sinon vide."""
        return next((i.value for i in self.identifiers if i.kind != KIND_DOMAIN), "")


# ----------------------------- Application d'un modèle -----------------------------
def evaluate(pages: list[list[Line]], text: str, mapping: dict[str, str], options: Optional[dict] = None,
             method: str = "", name: str = "Nouveau modèle", match: str = "") -> Evaluation:
    """Applique un modèle à la facture exemple exactement comme analyze() le fera ensuite (frais retirés compris)."""
    options = options or {}
    items, trace = parse_pages(pages, mapping, ParseOptions.from_template(options))
    kept, fee_items = split_non_product_lines(items)
    supplier = bool(match) and supplier_in_text(match, text)
    candidate = Candidate(name, METHOD_TEMPLATE, kept, trace, supplier_match=supplier, fees=fee_items)
    analysis = Analysis(text=text, text_source="", pages=pages, candidates=[candidate], chosen=candidate)
    computed = sum(line_total(i) or 0.0 for i in kept) + sum(f.amount for f in fees(analysis))
    total = best_total(printed_totals(text), round(computed, 2)) if kept else None
    return Evaluation(dict(mapping), dict(options), method, analysis, total)


def mapping_from_columns(columns: list[Column]) -> dict[str, str]:
    """Colonnes avec champs -> `table` du modèle ; plusieurs colonnes du même champ réunies par « + » (de gauche à droite)."""
    out: dict[str, list[str]] = {}
    for c in sorted(columns, key=lambda c: c.x0):
        if c.field:
            out.setdefault(c.field, []).append(c.label)
    return {f: " + ".join(labels) for f, labels in out.items() if f in TABLE_FIELDS}


# ----------------------------- En-têtes -----------------------------
def _amount_words(line: Line):
    return [w for w in line.words if parse_amount(w.text) is not None and re.search(r"\d", w.text)]


def _data_lines(pages: list[list[Line]], page: int, end: int) -> list[Line]:
    """Lignes sous l'en-tête (même page puis pages suivantes), jusqu'au pied du tableau."""
    out: list[Line] = []
    for p in range(page - 1, len(pages)):
        for line in pages[p][end if p == page - 1 else 0:]:
            # « Total ht ligne: 945€ Quantité: 2 2… » (Encore) est une grille d'article, pas le pied du tableau
            footer = (any(FOOTER_RE.match(c.label) for c in cells(line)) and not grid_row(line)) or DECLARED_UNITS_RE.search(line.text)
            if out and footer and not PAGE_BREAK_RE.search(line.text):
                return out
            out.append(line)
            if len(out) >= DATA_LINES:
                return out
    return out


def _aligned(columns: list[Column], lines: list[Line]) -> int:
    """Lignes dont au moins 2 nombres tombent sous 2 colonnes DIFFÉRENTES de l'en-tête, pas trop loin de leur libellé
    (les nombres sont souvent alignés à droite, bien après la fin du libellé : tolérance large)."""
    count = 0
    for line in lines:
        hit: set[int] = set()
        for w in _amount_words(line):
            idx = min(range(len(columns)), key=lambda n: columns[n].distance(w))
            if columns[idx].distance(w) <= ALIGN_TOL:
                hit.add(idx)
        count += len(hit) >= 2
    return count


def header_choices(pages: list[list[Line]]) -> list[tuple[HeaderChoice, list[Column]]]:
    """En-têtes possibles (blocs de 1 à 3 lignes sans chiffres, au moins 3 cellules), classés par l'alignement des
    nombres des lignes suivantes, puis par le nombre de libellés courants reconnus."""
    found: list[tuple[tuple[int, int, int, int], HeaderChoice, list[Column]]] = []
    for p, lines in enumerate(pages, start=1):
        for i in range(len(lines)):
            for size in (1, 2, 3):
                block = lines[i : i + size]
                if len(block) < size or any(re.search(r"\d", ln.text) for ln in block):
                    break
                if size > 1 and block[-1].top - block[-2].bottom > 1.2 * block[-2].height:
                    break
                columns = merge_header(block)
                if len(columns) < 3:
                    continue
                assign_fields(columns)
                set_zones(columns)
                below = lines[i + size : i + size + 8]
                aligned = _aligned(columns, below)
                if aligned < 2:
                    continue
                known = sum(1 for c in columns if c.field)
                # à alignement égal : plus de libellés courants, puis l'en-tête complet sur 2-3 lignes (« Prix / Net »)
                score = (aligned, known, len(columns), -size)
                found.append((score, HeaderChoice(p, i, size, " | ".join(c.label for c in columns), aligned * 10 + known), columns))
    found.sort(key=lambda f: f[0], reverse=True)
    out: list[tuple[HeaderChoice, list[Column]]] = []
    for _, choice, columns in found:
        # un même en-tête répété sur chaque page (ou un bloc qui l'englobe) : proposé une seule fois
        if any(choice.text == c.text or (choice.page == c.page and abs(choice.start - c.start) < 3) for c, _ in out):
            continue
        out.append((choice, columns))
        if len(out) >= MAX_HEADER_CANDIDATES:
            break
    return out


# ----------------------------- Champs déduits des valeurs -----------------------------
def _cell_texts(columns: list[Column], lines: list[Line]) -> list[dict[int, str]]:
    """Texte de chaque colonne sur chaque ligne (zone horizontale de la colonne)."""
    rows = []
    for line in lines:
        row: dict[int, list[str]] = {}
        for w in line.words:
            holders = [n for n, c in enumerate(columns) if c.holds(w)]
            if parse_amount(w.text) is None:  # un mot de texte va à la colonne de texte plutôt qu'à la colonne chiffrée
                holders = [n for n in holders if columns[n].field not in NUMERIC_FIELDS] or holders
            idx = holders[0] if holders else None
            if idx is not None:
                row.setdefault(idx, []).append(w.text)
        rows.append({k: " ".join(v) for k, v in row.items()})
    return rows


def _numbers(columns: list[Column], lines: list[Line], raw: bool = False) -> list[dict]:
    """Nombres de chaque ligne rangés sous la colonne la plus proche (même règle que la lecture) : {colonne: valeur},
    ou {colonne: (valeur, texte imprimé)} avec `raw`."""
    rows = []
    for line in lines:
        row: dict = {}
        for w in _amount_words(line):
            if BARCODE_RE.match(w.text) or _PERCENT_RE.search(w.text):
                continue
            idx = min(range(len(columns)), key=lambda n: columns[n].distance(w))
            row.setdefault(idx, (parse_amount(w.text), w.text) if raw else parse_amount(w.text))
        rows.append(row)
    return rows


def _ratio(values: list[bool]) -> float:
    return sum(values) / len(values) if values else 0.0


@dataclass(frozen=True)
class Triplet:
    """Colonnes Qté, prix unitaire et total : Total = Qté × PU × k sur la plupart des lignes (k = 1 - remise constante)."""

    qty: int
    price: int
    total: int
    hits: int
    factor: float  # 1.0 : prix net ; < 1 : prix brut avec une remise de (1 - factor)


def best_triplet(columns: list[Column], lines: list[Line]) -> Optional[Triplet]:
    """Les 3 colonnes où Total = Qté × PU (× remise constante) le plus souvent. À égalité (Qté × PU = PU × Qté) :
    sans remise, puis la quantité écrite sans décimales (« 2 » plutôt que « 54.00 »), puis la plus petite des deux,
    puis la plus proche du total (« Qté liv » plutôt que « Qté cde » quand les deux sont égales)."""
    numbers = _numbers(columns, lines, raw=True)
    rows = [{k: v for k, (v, _) in r.items()} for r in numbers if len(r) >= 3]
    raws = [{k: txt for k, (_, txt) in r.items()} for r in numbers if len(r) >= 3]
    best: Optional[tuple[tuple, Triplet]] = None
    numeric = sorted({k for r in rows for k in r})
    for q, p, t in permutations(numeric, 3):
        used = [(r, raw) for r, raw in zip(rows, raws) if q in r and p in r and t in r and r[q] > 0 and r[p] > 0
                and float(r[q]).is_integer() and r[q] <= 10000]
        if not used:
            continue
        ratios = [r[t] / (r[q] * r[p]) for r, _ in used]
        factor = sorted(ratios)[len(ratios) // 2]  # remise la plus fréquente (médiane)
        if not MIN_FACTOR <= factor <= 1 + LINE_REL_TOL:
            continue
        factor = 1.0 if abs(factor - 1) <= LINE_REL_TOL else round(factor, 4)
        hits = sum(1 for k in ratios if abs(k - factor) <= max(LINE_REL_TOL, 0.006))
        plain = _ratio([bool(re.fullmatch(r"\d+", raw[q])) for _, raw in used])
        smaller = _ratio([r[q] <= r[p] for r, _ in used])
        key = (hits, factor == 1.0, round(plain, 1), round(smaller, 1), -abs(columns[t].x0 - columns[q].x0))
        if hits and (best is None or key > best[0]):
            best = (key, Triplet(q, p, t, hits, factor))
    return best[1] if best else None


def infer_fields(columns: list[Column], lines: list[Line], numeric_only: bool = False) -> None:
    """Attribue les champs d'après les valeurs (modifie `columns`) ; `numeric_only` : ne touche qu'aux colonnes chiffrées."""
    content = [ln for ln in lines if not grid_row(ln)]
    # lignes article probables : au moins 2 nombres ET du texte (une suite de tailles « 7 8 8.5 9.5 » n'en est pas une)
    rows = [ln for ln in content if len(_amount_words(ln)) >= 2 and len(_amount_words(ln)) < len(ln.words)]
    texts = _cell_texts(columns, rows)
    nums = _numbers(columns, rows)
    numeric_fields = ("qty", "unit_price_gross", "unit_price_net", "total", "public_price")
    for c in columns:
        if not numeric_only or c.field in numeric_fields:
            c.field = None

    def profile(idx: int, test, source=texts) -> float:
        vals = [r[idx] for r in source if r.get(idx)]
        return _ratio([test(v) for v in vals]) if vals else 0.0

    numeric_cols = [i for i in range(len(columns)) if sum(1 for r in nums if i in r) >= max(1, len(rows) // 2)]
    triplet = best_triplet(columns, rows)
    if triplet:
        q, p, t = triplet.qty, triplet.price, triplet.total
        # remise constante (Total = Qté × Prix × 0,95) : ce prix est le brut, la lecture calcule le net = Total / Qté
        columns[q].field, columns[t].field = "qty", "total"
        columns[p].field = "unit_price_net" if triplet.factor == 1.0 else "unit_price_gross"
        unit = {i: r[p] for i, r in enumerate(nums) if p in r}
        for idx in numeric_cols:  # autre prix : brut s'il est à gauche du net et ≥, prix public s'il est à droite et >
            c = columns[idx]
            if c.field:
                continue
            pairs = [(r[idx], unit[i]) for i, r in enumerate(nums) if idx in r and i in unit]
            if pairs and all(v >= u for v, u in pairs) and profile(idx, lambda v: "%" not in v) >= MIN_RATIO:
                c.field = ("unit_price_gross" if triplet.factor == 1.0 else None) if c.x0 < columns[p].x0 else "public_price"
        if not any(c.field == "unit_price_gross" for c in columns):
            # un seul prix d'achat : rangé en « PU HT (brut) » comme dans les modèles existants (la lecture en fait le net)
            columns[p].field = "unit_price_gross"
    elif numeric_cols and any(grid_row(ln) for ln in lines):
        # quantités dans une grille sous l'article (Encore) : prix d'achat = 1re colonne chiffrée, prix public = la suivante
        columns[numeric_cols[0]].field = "unit_price_gross"
        if len(numeric_cols) > 1:
            columns[numeric_cols[1]].field = "public_price"
    if numeric_only:
        return
    for idx, c in enumerate(columns):
        if c.field:
            continue
        if profile(idx, lambda v: bool(SIZE_PAIR_RE.search(v))) >= MIN_RATIO:
            c.field = "sizes"
        elif profile(idx, lambda v: all(BARCODE_RE.match(t) for t in v.split())) >= 0.8:
            c.field = "barcode"
    first = lambda v: v.split()[0]  # noqa: E731
    sku_like = lambda v: bool(SKU_TOKEN_RE.match(first(v))) and any(ch.isdigit() for ch in first(v)) \
        and parse_amount(first(v)) is None and not BARCODE_RE.match(first(v)) and not first(v).endswith(":")  # noqa: E731
    free = [idx for idx, c in enumerate(columns) if not c.field and idx not in numeric_cols]
    # une référence : un seul code par cellule (pas « Comanche-326 BLACK »), différent d'une ligne à l'autre (pas le n° de commande)
    single = lambda v: len(v.split()) == 1  # noqa: E731
    vals = lambda i: [r[i] for r in texts if r.get(i)]  # noqa: E731
    distinct = lambda i: len(set(vals(i))) / len(vals(i)) if vals(i) else 0.0  # noqa: E731
    candidates = [i for i in free if profile(i, sku_like) >= MIN_RATIO]
    sku = max(candidates, key=lambda i: (round(profile(i, single), 1), round(distinct(i), 1), -columns[i].x0), default=None)
    if sku is not None:
        columns[sku].field = "sku"
    # désignation : la 1re colonne de mots en partant de la gauche (suites de désignation comprises) ; les colonnes de
    # mots suivantes (« Couleur » : CHARCOAL NBCK) lui sont ajoutées ensuite par extend_description
    all_texts = _cell_texts(columns, content)
    wordy = lambda v: _ratio([bool(_ALPHA_WORD_RE.match(t)) for t in v.split()]) >= 0.5  # noqa: E731
    free = [idx for idx, c in enumerate(columns) if not c.field and idx not in numeric_cols]
    desc = max(free, key=lambda i: (profile(i, wordy, all_texts) >= 0.5, -columns[i].x0), default=None)
    if desc is not None and profile(desc, wordy, all_texts) >= 0.3:
        columns[desc].field = "description"
    elif not any(c.field == "sku" for c in columns) and free:
        columns[min(free, key=lambda i: columns[i].x0)].field = "description"  # référence lue dans la désignation (« SKU: »)


def extend_description(columns: list[Column], lines: list[Line]) -> bool:
    """Colonnes de texte sans champ, faites de mots (« Couleur » : BLACK WHITE NUBUCK ; pas « 00FXX ») : ajoutées à la
    désignation. Retourne True si une colonne a été ajoutée."""
    if not any(c.field == "description" for c in columns):
        return False
    texts = _cell_texts(columns, [ln for ln in lines if not grid_row(ln)])  # grilles de tailles : pas du texte
    added = False
    for idx, c in enumerate(columns):
        if c.field:
            continue
        # nombres seuls ignorés (suite d'une grille de tailles) ; un code (« 00FXX », « HZ02 ») disqualifie la colonne
        cells_ = [r[idx] for r in texts if r.get(idx)]
        vals = [[t for t in v.split() if parse_amount(t) is None and re.search(r"\w", t)] for v in cells_]
        vals = [v for v in vals if v]
        tokens = [t for v in vals for t in v]
        # et la majorité des cellules doivent contenir des mots (« Remise » : « 5,00 % » partout, « kg » égaré : non)
        if len(vals) >= 2 and len(vals) > 0.5 * len(cells_) and _ratio([bool(_ALPHA_WORD_RE.match(t)) for t in tokens]) >= 0.9:
            c.field, added = "description", True
    return added


# ----------------------------- Options -----------------------------
def _letterhead_key(text: str) -> str:
    """Texte d'une ligne sans son n° de page (« Facture F-468 Page 3/4 » et « … Page 2/4 » sont la même ligne)."""
    return normalize_label(PAGE_NUMBER_RE.sub(" ", text))


def _repeated_lines(pages: list[list[Line]], trace: TableTrace) -> list[str]:
    """En-tête ou pied de lettre répété : même texte, à la même hauteur, sur au moins 2 pages, et rattaché à tort à une
    désignation (rôle « suite d'article »). Les lignes de produits, elles, ne se répètent pas à la même hauteur."""
    if len(pages) < 2:
        return []
    seen: dict[tuple[str, int], set[int]] = {}
    for lines in pages:
        for line in lines:
            key = _letterhead_key(line.text)
            if len(key) >= 6:
                seen.setdefault((key, round(line.top / LETTERHEAD_Y_TOL)), set()).add(line.page)
    repeated = {k for (k, _), p in seen.items() if len(p) >= 2}
    out: list[str] = []
    for lt in trace.lines:
        key = _letterhead_key(lt.text)
        if lt.role == ROLE_CONT and key in repeated:
            # sans n° de page ni morceaux chiffrés (n° de facture, date) : le texte vaut pour les factures suivantes
            label = " ".join(t for t in PAGE_NUMBER_RE.sub(" ", lt.text).split() if not re.search(r"\d", t))
            if len(normalize_label(label)) >= 6 and label not in out:
                out.append(label)
    return out


def _page_breaks(pages: list[list[Line]], trace: TableTrace) -> list[str]:
    """Pieds de tableau de report (« À reporter ») avant la dernière page : le tableau continue."""
    last = len(pages)
    labels = []
    for lt in trace.lines:
        m = PAGE_BREAK_RE.search(lt.text)
        if lt.role == ROLE_FOOTER and lt.page < last and m and m.group(0) not in labels:
            labels.append(m.group(0))
    return labels


def _features(ev: Evaluation) -> list[str]:
    trace = ev.analysis.table_trace
    lines = trace.lines if trace else []
    out = []
    pages = sorted({lt.page for lt in lines if lt.role == "article"})
    if len(pages) > 1:
        out.append(f"Tableau sur {len(pages)} pages")
    if ev.options.get("item_layout") == "stacked":
        out.append("Chaque article sur plusieurs lignes : la référence, puis les quantités et les prix")
    sizes_read = bool(trace) and any("→ Tailles lues" in row for row in trace.cells)
    if any(lt.detail.startswith("grille") for lt in lines):
        out.append("Tailles écrites sous chaque article (grille Taille / Quantité)")
    elif sizes_read and ev.options.get("size_layout") == "grid":
        out.append("Tailles sur une ligne (« XS S M L »), quantités alignées en dessous")
    elif sizes_read:
        out.append("Tailles et quantités dans une colonne (« 40 / 1  42 / 2 »)")
    if "size" in ev.mapping:
        out.append(f"Une taille par ligne dans la colonne « {ev.mapping['size']} »")
    if "color" in ev.mapping:
        out.append(f"Couleur dans la colonne « {ev.mapping['color']} »")
    if ev.options.get("single_word"):
        out.append(f"Un seul mot par ligne dans « {' », « '.join(ev.options['single_word'])} » : la suite va à la colonne voisine")
    if trace and trace.frontiers and not ev.options.get("single_word"):
        out.append("Textes décalés sous les en-têtes : frontière lue sur les données (" + " ; ".join(trace.frontiers) + ")")
    if "public_price" not in ev.mapping and any(i.public_price is not None for i in ev.items):
        out.append("Prix de vente conseillé lu sur sa propre ligne (« MSRP: »)")
    if " + " in ev.mapping.get("sku", ""):
        out.append(f"Référence sur plusieurs colonnes ({ev.mapping['sku']}), recollée par un tiret")
    if " + " in ev.mapping.get("description", ""):
        out.append(f"Nom du produit sur plusieurs colonnes ({ev.mapping['description']})")
    if "sku" not in ev.mapping and ev.items:
        out.append("Référence lue dans la désignation (« SKU: … »)")
    if any(lt.role == "suite d'article" for lt in lines):
        out.append("Noms de produits sur plusieurs lignes")
    if ev.analysis.fees:
        out.append(f"{len(ev.analysis.fees)} ligne(s) de frais exclue(s) du CSV")
    return out


def guess_supplier_name(identifiers: list[Identifier]) -> str:
    """Nom proposé d'après le domaine e-mail du fournisseur : « backoffice@village-pm.com » -> « Village Pm »."""
    domain = next((i.value for i in identifiers if i.kind == KIND_DOMAIN), "")
    parts = [p for p in domain.split(".") if p not in ("www", "com", "fr", "co", "uk", "de", "eu", "net", "org", "es", "it")]
    return parts[0].replace("-", " ").title() if parts else ""


# ----------------------------- Proposition -----------------------------
def propose_template(pages: list[list[Line]], text: str, own: tuple[str, ...] | list[str] = ()) -> Proposal:
    """Modèle proposé pour la facture exemple (le meilleur des candidats mesurés), et de quoi l'expliquer."""
    proposal = Proposal(totals=printed_totals(text))
    proposal.identifiers = supplier_identifiers(text, own)
    proposal.supplier_name = guess_supplier_name(proposal.identifiers)
    if not any(pages):
        proposal.problem = "Aucun texte positionné dans ce PDF (scan ?) : impossible de proposer un modèle."
        return proposal

    choices = header_choices(pages)
    proposal.headers = [c for c, _ in choices]
    candidates: list[tuple[Evaluation, Optional[HeaderChoice], list[Column]]] = []

    def add(mapping: dict[str, str], method: str, header: Optional[HeaderChoice], columns: list[Column]) -> None:
        # chaque modèle est essayé avec les dispositions d'articles et de tailles connues (sans option d'abord : à
        # mesure égale, il l'emporte)
        if mapping and all(m != mapping for m in (e.mapping for e, _, _ in candidates)):
            for options in LAYOUT_VARIANTS:
                candidates.append((evaluate(pages, text, mapping, dict(options), method, match=proposal.match), header, columns))

    # 1 et 2 : en-tête reconnu par ses libellés (comme la lecture automatique)
    for p, lines in enumerate(pages, start=1):
        found = find_header(lines)
        if not found:
            continue
        start, end, columns = found
        header = HeaderChoice(p, start, end - start, " | ".join(c.label for c in columns), 100)
        data = _data_lines(pages, p, end)
        extend_description(columns, data)
        add(mapping_from_columns(columns), METHOD_LABELS, header, columns)
        fixed = [Column(c.label, c.x0, c.x1, c.field, c.lo, c.hi) for c in columns]
        infer_fields(fixed, data, numeric_only=True)
        add(mapping_from_columns(fixed), METHOD_ARITHMETIC, header, fixed)
        break
    # 3 : en-têtes classés par l'alignement des nombres, champs déduits des valeurs
    for choice, columns in choices:
        data = _data_lines(pages, choice.page, choice.start + choice.size)
        inferred = [Column(c.label, c.x0, c.x1, None, c.lo, c.hi) for c in columns]
        infer_fields(inferred, data)
        extend_description(inferred, data)
        add(mapping_from_columns(inferred), METHOD_VALUES, choice, inferred)

    if not candidates:
        proposal.problem = (
            "Aucun tableau d'articles reconnu : il faut une ligne d'en-tête (Référence, Désignation, Quantité, Prix…) "
            "avec des nombres alignés en dessous."
        )
        return proposal
    best, header, columns = max(candidates, key=lambda c: c[0].score)  # à égalité : le plus sûr (1er ajouté)

    # options proposées seulement si elles améliorent la mesure (ou la laissent égale en nettoyant les désignations)
    trace = best.analysis.table_trace or TableTrace()
    for key, values in (("page_break_labels", _page_breaks(pages, trace)), ("ignore_lines", _repeated_lines(pages, trace))):
        if values:
            trial = evaluate(pages, text, best.mapping, {**best.options, key: values}, best.method, match=proposal.match)
            if trial.score >= best.score:
                best = trial
    trial = _colour_column(pages, text, best, columns, proposal.match)
    if trial is not None:
        best, columns = trial
    trial = _sku_with_colour(pages, text, best, columns, proposal.match)
    if trial is not None:
        best, columns = trial
    trial = _single_size(pages, text, best, columns, proposal.match)
    if trial is not None:
        best, columns = trial
    if best.total is not None:
        best.options["total_label"] = best.total.label
    best.options["reference"] = {"lines": len(best.items), "units": sum(i.qty for i in best.items),
                                 **({"total": best.total.value} if best.total else {})}

    proposal.mapping, proposal.options, proposal.method, proposal.evaluation = best.mapping, best.options, best.method, best
    proposal.header = header
    proposal.columns = column_infos(columns, article_lines(pages, best.analysis.table_trace),
                                    single_word=tuple(best.options.get("single_word", ())))
    proposal.features = _features(best)
    if not best.items:
        proposal.problem = "En-tête trouvé, mais aucune ligne d'article lue : vérifiez la ligne d'en-tête et les colonnes."
    return proposal


def _clashes(items: list[LineItem]) -> int:
    """Références (avec leur taille) portées par des produits différents : « 100260093 » en blanc ET en rose."""
    seen: dict[tuple[str, str], set[str]] = {}
    for i in items:
        seen.setdefault((i.sku, i.size), set()).add(i.description)
    return sum(1 for descriptions in seen.values() if len(descriptions) > 1)


def _sku_with_colour(pages: list[list[Line]], text: str, best: Evaluation, columns: list[Column],
                     match: str) -> Optional[tuple[Evaluation, list[Column]]]:
    """Une même référence pour plusieurs coloris (« STYLE NUMBER » + « CLR ») : la colonne de codes juste à droite de la
    référence est recollée à celle-ci (« 100260093-WHBK »), si cela distingue les produits sans rien perdre."""
    if not _clashes(best.items):
        return None
    ordered = sorted(columns, key=lambda c: c.x0)
    sku = next((c for c in ordered if c.field == "sku"), None)
    if sku is None or ordered.index(sku) + 1 >= len(ordered):
        return None
    neighbour = ordered[ordered.index(sku) + 1]
    if neighbour.field not in (None, "description"):
        return None
    desc = [c for c in ordered if c.field == "description" and c is not neighbour]
    if neighbour.field == "description" and not desc:
        return None  # la seule colonne de désignation : on ne la retire pas
    fixed = [Column(c.label, c.x0, c.x1, c.field, c.lo, c.hi) for c in columns]
    for c in fixed:
        if c.label == neighbour.label and c.x0 == neighbour.x0:
            c.field = "sku"
    trial = evaluate(pages, text, mapping_from_columns(fixed), best.options, best.method, match=match)
    if len(trial.items) == len(best.items) and _clashes(trial.items) < _clashes(best.items) and trial.score >= best.score:
        return trial, fixed
    return None


def _colour_column(pages: list[list[Line]], text: str, best: Evaluation, columns: list[Column],
                   match: str) -> Optional[tuple[Evaluation, list[Column]]]:
    """Colonne titrée « Couleur » (« CLR », « Coloris »…) qui ne contient qu'un code par ligne (« PCBL », « KTN ») une
    fois sa frontière lue sur les données : proposée en « Couleur », avec l'option « un seul mot » (la désignation alignée
    juste à sa droite ne s'y mêle plus, même sur une facture de 1 ou 2 articles), si chaque article garde sa couleur et
    si la mesure ne baisse pas."""
    trace = best.analysis.table_trace
    if "color" in best.mapping or trace is None:
        return None
    col = next((c for c in sorted(columns, key=lambda c: c.x0) if COLOUR_LABEL_RE.match(normalize_label(c.label))), None)
    # uniquement quand la frontière de cette colonne a dû être lue sur les données (texte décalé sous les en-têtes)
    if col is None or not any(f.startswith(f"« {col.label} »") for f in trace.frontiers):
        return None
    others = [c for c in columns if c is not col]
    if col.field == "description" and not any(c.field == "description" for c in others):
        return None  # la seule colonne de désignation : on ne la retire pas
    if col.field == "sku" and min((c for c in columns if c.field == "sku"), key=lambda c: c.x0) is col:
        return None  # la 1re colonne de référence reste la référence
    fixed = [Column(c.label, c.x0, c.x1, "color" if c is col else c.field, c.lo, c.hi) for c in columns]
    mapping = mapping_from_columns(fixed)
    plain = evaluate(pages, text, mapping, best.options, best.method, match=match)
    if not plain.items or not all(len(i.color.split()) == 1 for i in plain.items):
        return None  # pas un code par ligne : la colonne n'est pas une colonne de codes couleur
    trial = evaluate(pages, text, mapping, {**best.options, "single_word": [col.label]}, best.method, match=match)
    same = [(i.sku, i.color, i.size, i.qty) for i in trial.items] == [(i.sku, i.color, i.size, i.qty) for i in plain.items]
    if not same or len(trial.items) != len(best.items) or trial.score < best.score:
        return None
    return trial, fixed


def _single_size(pages: list[list[Line]], text: str, best: Evaluation, columns: list[Column],
                 match: str) -> Optional[tuple[Evaluation, list[Column]]]:
    """Colonne « Taille » qui ne contient qu'une taille par ligne (aucune paire « 40 / 1 ») : proposée en « Taille (une par
    ligne) », plus claire pour l'utilisateur, si la lecture reste exactement la même (références, tailles, quantités)."""
    if "sizes" not in best.mapping or best.options.get("size_layout") in ("grid", "pairs"):
        return None
    trace = best.analysis.table_trace
    if (trace and any("→ Tailles lues" in row for row in trace.cells)) or not any(i.size for i in best.items):
        return None
    mapping = {("size" if f == "sizes" else f): label for f, label in best.mapping.items()}
    options = {k: v for k, v in best.options.items() if k != "size_layout"}  # « column » ne concerne que « Tailles / Quantités »
    trial = evaluate(pages, text, mapping, options, best.method, match=match)
    same = [(i.sku, i.size, i.qty) for i in trial.items] == [(i.sku, i.size, i.qty) for i in best.items]
    if not same or trial.score < best.score:
        return None
    return trial, [Column(c.label, c.x0, c.x1, "size" if c.field == "sizes" else c.field, c.lo, c.hi) for c in columns]


def article_lines(pages: list[list[Line]], trace: Optional[TableTrace]) -> list[Line]:
    """Lignes « article » de la lecture (pour montrer des exemples de valeurs, sans les lignes d'adresse ou de commande)."""
    keys = {(lt.page, lt.y) for lt in (trace.lines if trace else []) if lt.role == ROLE_ITEM}
    return [line for lines in pages for line in lines if (line.page, round(line.top, 1)) in keys]


def column_infos(columns: list[Column], lines: list[Line], examples: int = 3,
                 single_word: tuple[str, ...] = ()) -> list[ColumnInfo]:
    """Colonnes avec 3 exemples de valeurs lues dessous (pour que l'utilisateur reconnaisse chaque colonne), découpées
    comme à la lecture : frontières lues sur les données et colonnes d'un seul mot (learn_zones)."""
    zoned = [Column(c.label, c.x0, c.x1, c.field, c.lo, c.hi) for c in columns]  # `columns` reste intact
    learn_zones(zoned, lines, single_word)
    texts = _cell_texts(zoned, lines)
    out = []
    for idx, c in enumerate(sorted(columns, key=lambda c: c.x0)):
        orig = columns.index(c)
        vals = [r[orig] for r in texts if r.get(orig)][:examples]
        out.append(ColumnInfo(c.label, c.field, tuple(vals), c.x0, c.x1))
    return out


def header_columns_for(pages: list[list[Line]], choice: HeaderChoice) -> list[Column]:
    """Colonnes d'un en-tête choisi par l'utilisateur, champs déduits des valeurs (assistant : « l'en-tête n'est pas le bon »)."""
    block = pages[choice.page - 1][choice.start : choice.start + choice.size]
    columns = merge_header(block)
    set_zones(columns)
    data = _data_lines(pages, choice.page, choice.start + choice.size)
    infer_fields(columns, data)
    extend_description(columns, data)
    return columns



def columns_for_header(pages: list[list[Line]], choice: HeaderChoice) -> list[ColumnInfo]:
    """Colonnes (champs déduits + exemples) d'un autre en-tête choisi dans l'assistant."""
    columns = header_columns_for(pages, choice)
    data = _data_lines(pages, choice.page, choice.start + choice.size)
    rows = [ln for ln in data if len(_amount_words(ln)) >= 2 and len(_amount_words(ln)) < len(ln.words)]
    return column_infos(columns, rows or data)


def header_box(pages: list[list[Line]], choice: Optional[HeaderChoice]) -> Optional[tuple[float, float]]:
    """(haut, bas) de l'en-tête en points PDF, pour l'aperçu annoté."""
    if choice is None:
        return None
    block = pages[choice.page - 1][choice.start : choice.start + choice.size]
    return (min(ln.top for ln in block), max(ln.bottom for ln in block)) if block else None


def item_tops(trace: Optional[TableTrace], page: int) -> tuple[float, ...]:
    """Hauts des lignes article lues sur une page (soulignées dans l'aperçu)."""
    return tuple(lt.y for lt in (trace.lines if trace else []) if lt.page == page and lt.role == ROLE_ITEM)


def evaluate_pdf(pdf_bytes: bytes, mapping: dict[str, str], options: Optional[dict] = None, match: str = "") -> Evaluation:
    """Applique un modèle à une AUTRE facture du même fournisseur (validation croisée de l'assistant)."""
    from .analysis import analyze  # import local : analyze lit le PDF (pdfplumber, pypdf)

    a = analyze(pdf_bytes)
    return evaluate(a.pages, a.text, mapping, options or {}, METHOD_LABELS, match=match)
