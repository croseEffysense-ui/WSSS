"""Extraction « par colonnes » : s'appuie sur la position (x, y) de chaque mot du PDF et sur la ligne
d'en-tête du tableau (« Quantité », « Prix Net »…) pour savoir quel nombre va dans quel champ.

Fonctionne quel que soit le nombre de colonnes de la facture : les colonnes inutiles (Remise, TVA,
Taille…) sont simplement ignorées, et les en-têtes sur plusieurs lignes (« Prix / Catalogue ») sont recollés.
Deux usages :
- automatique : les en-têtes sont reconnus grâce à des libellés courants (HEADER_SYNONYMS) ;
- modèle fournisseur : {champ: libellé d'en-tête} enregistré dans la config, pour les libellés exotiques.
Chaque décision (ligne d'en-tête, article, suite de description, pied de tableau…) est tracée pour le mode debug.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field, replace
from statistics import median
from typing import Optional

from .formats import MULTI_COLUMN_FIELDS, TABLE_FIELDS, normalize_label
from .models import LineItem
from .pdf_parser import PdfExtractionError, dedupe_page
from .sizes import size_from_text

NUMERIC_FIELDS = ("qty", "unit_price_gross", "unit_price_net", "total", "public_price")

# Libellés d'en-tête reconnus en mode automatique (regex sur le libellé normalisé : minuscules, sans accents
# ni ponctuation). Pour chaque champ, du plus spécifique au plus général : le premier motif qui trouve une
# colonne gagne (ex. « Qté liv » est préféré à « Qté cde », « Montant Net » à « Montant Total »).
HEADER_SYNONYMS: dict[str, list[str]] = {
    "sku": [
        r"^(numero d |no |n )?article$",
        r"^(code|ref|reference|sku|style code|code article|item|item code|article no|art no|no article)\b",
        r"\b(ref|reference|sku)\b",
        r"^style( number| no| nr| n)?$",  # factures américaines : « STYLE / NUMBER » sur 2 lignes
    ],
    "qty": [
        r"^(qte|qty|quantite|quantity|qt)\b.*\b(liv|livree|facturee|shipped|delivered|invoiced)\b",
        r"^(total |units? |pcs |pieces )?(shipped|delivered|livre|livree|livrees)$",  # « TOTAL / SHIPPED »
        r"^(qte|qty|quantite|quantity|qt)( totale| total)?$",
        r"^(qte|qty|quantite|quantity|qt|pcs|units?)\b",
    ],
    "unit_price_net": [r"^(prix|pu|p u|unit price|price)\b.*\bnet\b", r"^net price\b"],
    "public_price": [r"\b(prix public|ppc|pvc|ppi|rrp|msrp|retail|prix de vente)\b"],
    "total": [
        r"^(montant|total|mont)\b.*\b(net|ht)\b",
        r"^mont\b.*\bcharg",
        r"^(montant|total|amount|line total|total ligne|net amount)$",
        r"^(extended|ext)( amount| price| total| value)?$",  # « EXTENDED / AMOUNT »
    ],
    "unit_price_gross": [
        r"^(prix|pu|p u|unit price|price|tarif)\b.*\b(catalogue|brut|ht|tarif|pc|unitaire|ha)\b",
        r"^(prix|price|pu|tarif)$",
        r"^(unit price|unit cost|price each|prix unitaire)$",  # « UNIT / PRICE »
        r"^prix\b",
    ],
    "description": [r"^(description|designation|libelle|desc)\b", r"^(produit|product|nom|name)\b"],
    "sizes": [r"^(taille|size|pointure)s?\b.*\b(quantite|qte|qty|quantity)", r"^(tailles?|sizes?|pointures?)$"],
}

NUMBER_RE = re.compile(r"^[€$£]?-?\d+(?:[ .,]\d{3})*(?:[.,]\d+)?-?%?€?$")
BARCODE_RE = re.compile(r"^(\d{8}|\d{12,14})$")  # EAN-8, UPC-12, EAN-13, GTIN-14
SKU_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{2,}$")
SKU_PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]*$")  # morceau suivant d'une référence en plusieurs colonnes
INLINE_SKU_RE = re.compile(r"^(sku|ref|r[ée]f|r[ée]f[ée]rence|art|article|item|code)[.:]?$", re.I)
FOOTER_RE = re.compile(
    r"^(sous[- ]?total|total|montant total|montant ht|net [aà] payer|subtotal|tva|vat|report|a reporter)\b", re.I
)
# « 3913 / 1 », « 42/2 », « M / 3 » : une taille, une barre, une quantité entière
SIZE_PAIR_RE = re.compile(r"(?<!\S)([A-Za-z0-9][A-Za-z0-9.,½⅓⅔+]*)\s*/\s*(\d{1,4})(?=\s|$)")
# grille sous l'article (ex. Encore) : « Taille:  5  5.5  6 » puis « Quantité:  2  2  1 », alignées colonne par colonne
GRID_SIZE_LABEL_RE = re.compile(r"^(tailles?|sizes?|pointures?)\s*:$", re.I)
GRID_QTY_LABEL_RE = re.compile(r"^(quantit[ée]s?|qt[ée]s?|qty|quantity)\s*:$", re.I)
FRACTION_SIZE_RE = re.compile(r"^([1-5]\d)(13|23)$")  # pointures Adidas : 3913 = 39 1/3, 4223 = 42 2/3
# grille SANS libellés (ex. Obey, option size_layout = "grid") : une ligne de tailles « XXS XS S M L XL » ou « O/S »,
# puis une ligne de quantités alignées sous chaque taille
SIZE_TOKEN_RE = re.compile(
    r"^(?:\d?X{0,4}[SML]|XXS|O/?S|OSFA|TU|UNI|ONE|[SML](?:/[SML]+)+(?:/XL)?|(?:\d?X{0,3}L)/(?:\d?X{0,3}L)|\d{1,2}(?:[.,]5)?)$",
    re.I,
)
ONE_SIZE_RE = re.compile(r"^(O/?S|OSFA|TU|UNI|ONE)$", re.I)  # taille unique : pas de variante de taille
GRID_ALIGN_TOL = 12  # points : écart maximal entre une quantité et la taille au-dessus d'elle
# prix public écrit sur une ligne à part, sous l'article : « MSRP: 16,00 »
PUBLIC_PRICE_LABEL_RE = re.compile(r"^(msrp|srp|rrp|pvc|ppc|ppi|retail)[.:]?$", re.I)
NOISE_RE = re.compile(
    r"(intrastat|intra\.\d|origine\s*:|country of origin|hs code|commande client|num[ée]ro de livraison|votre r[ée]f|"
    r"no\.?\s*cmmde|\bno\.?\s+(commande|d'envoi)\b|date de livraison|^page\b|^\d+\s*/\s*\d+$)",
    re.I,
)

# Titres de pied de facture (cellule entière, sans accents ni ponctuation) : le tableau des articles est terminé
FOOTER_TITLE_RE = re.compile(
    r"(payment (information|details|terms)|bank(ing)? details|coordonnees bancaires|informations? de paiement|"
    r"(tax|vat) summary|recapitulatif (tva|des taxes)|terms (and )?conditions|conditions generales( de vente)?|"
    r"notes|remarks|remarques|ship to|bill to|invoice to|adresse de livraison|adresse de facturation)"
)
# ligne d'information « Libellé: valeur » (1 à 5 mots sans chiffres, puis « : ») ; répétée -> jamais un article
INFO_LINE_RE = re.compile(r"^([^\W\d_][^\W\d_.'/&-]*(?:[ .'/&-]+[^\W\d_]+){0,4})\s*:\s*\S")
INFO_LINE_MIN_REPEAT = 3
OVERFLOW_GAP = 1.5  # en largeurs de caractère : écart maximal entre deux mots d'une désignation qui déborde
# frontière entre deux colonnes de texte lue sur les données, quand le texte n'est pas sous son en-tête (ex. Obey : code
# couleur sous « CLR », désignations alignées à x≈114, loin à gauche de leur en-tête « DESCRIPTION » à x≈232)
FRONTIER_TOL = 1.5  # points : débuts de mots « alignés » ; et écart minimal entre les fins des mots qui les précèdent
FRONTIER_MIN_LINES = 3  # lignes article minimum où le début aligné est retrouvé
FRONTIER_MIN_SHARE = 0.5  # et part minimale des lignes article qui ont du texte dans la colonne

ROLE_OUTSIDE = "hors tableau"
ROLE_HEADER = "en-tête"
ROLE_ITEM = "article"
ROLE_CONT = "suite d'article"
ROLE_FOOTER = "pied de tableau"
ROLE_IGNORED = "ignorée"
ROLE_GROUP = "regroupement"  # sous-total d'un groupe d'articles (référence parente, Qté et Total = sommes du groupe)


# ----------------------------- Structures -----------------------------
@dataclass
class Word:
    text: str
    x0: float
    x1: float
    top: float
    bottom: float
    bold: bool = False  # imprimé en faux gras (caractères en double, dédoublonnés à la lecture)

    @property
    def xc(self) -> float:
        return (self.x0 + self.x1) / 2


@dataclass
class Line:
    page: int
    words: list[Word]

    @property
    def top(self) -> float:
        return min(w.top for w in self.words)

    @property
    def bottom(self) -> float:
        return max(w.bottom for w in self.words)

    @property
    def height(self) -> float:
        return median(w.bottom - w.top for w in self.words)

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)


@dataclass
class Column:
    label: str
    x0: float
    x1: float
    field: Optional[str] = None
    lo: float = float("-inf")  # zone horizontale du texte de la colonne (mi-chemin avec les voisines)
    hi: float = float("inf")

    @property
    def center(self) -> float:
        return (self.x0 + self.x1) / 2

    def holds(self, w: Word) -> bool:
        return self.lo <= w.xc < self.hi

    def distance(self, w: Word) -> float:
        """Écart d'un nombre à l'en-tête : aligné à droite OU centré (les deux usages existent)."""
        return min(abs(w.x1 - self.x1), abs(w.xc - self.center))


@dataclass
class LineTrace:
    page: int
    y: float
    text: str
    role: str
    detail: str = ""


@dataclass(frozen=True)
class ParseOptions:
    """Options facultatives d'un modèle fournisseur (valeurs par défaut = lecture automatique, inchangée)."""

    size_layout: str = ""  # "" auto | "grid" | "pairs" | "column" | "none" (voir formats.SIZE_LAYOUTS)
    sku_prefix: str = ""  # libellé devant la référence dans la désignation : « Art.-Nr. »
    decimal: str = ""  # "" auto | "," | "."
    ignore_lines: tuple[str, ...] = ()  # lignes du tableau contenant l'un de ces textes : ignorées
    page_break_labels: tuple[str, ...] = ()  # « À reporter » : ligne ignorée SANS fermer le tableau
    item_layout: str = ""  # "" : référence et quantité sur la même ligne | "stacked" : quantités sur une ligne suivante
    size_pattern: str = ""  # taille écrite dans la désignation (« M07 ») : clé de sizes.SIZE_PATTERNS ; "" = non lue
    single_word: tuple[str, ...] = ()  # en-têtes des colonnes d'un seul mot par ligne (« CLR ») : la suite va à la voisine

    @classmethod
    def from_template(cls, template: Optional[dict]) -> "ParseOptions":
        t = template or {}
        return cls(
            size_layout=str(t.get("size_layout") or ""),
            sku_prefix=str(t.get("sku_prefix") or ""),
            decimal=str(t.get("decimal") or ""),
            ignore_lines=tuple(t.get("ignore_lines") or ()),
            page_break_labels=tuple(t.get("page_break_labels") or ()),
            item_layout=str(t.get("item_layout") or ""),
            size_pattern=str(t.get("size_pattern") or ""),
            single_word=tuple(t.get("single_word") or ()),
        )


DEFAULT_OPTIONS = ParseOptions()


def contains_any(text: str, needles: tuple[str, ...]) -> Optional[str]:
    """Premier texte de `needles` contenu dans `text` (comparaison sans casse, accents ni ponctuation), ou None."""
    hay = f" {normalize_label(text)} "
    return next((n for n in needles if normalize_label(n) and f" {normalize_label(n)} " in hay), None)


@dataclass
class TableTrace:
    """Tout ce qu'il faut pour comprendre une extraction (affiché en mode debug)."""

    columns: list[Column] = field(default_factory=list)
    lines: list[LineTrace] = field(default_factory=list)
    cells: list[dict[str, str]] = field(default_factory=list)  # par article : colonne -> texte lu sur la ligne
    problem: str = ""
    # lignes de regroupement ignorées : {sku, qty, total, children, page, bold} (voir _group_rows)
    groups: list[dict] = field(default_factory=list)
    # frontières entre colonnes lues sur les données (voir learn_zones), en langage simple
    frontiers: list[str] = field(default_factory=list)


# ----------------------------- Lecture du PDF -----------------------------
def extract_pages(pdf_bytes: bytes, stats: Optional[dict] = None) -> list[list[Line]]:
    """PDF -> pages -> lignes de mots positionnés (pdfplumber).

    Les caractères imprimés 2 fois (faux gras, voir pdf_parser.dedupe_chars) sont dédoublonnés et leurs mots marqués
    `bold`. `stats` (facultatif) reçoit « fake_bold » : nombre de caractères en double retirés (0 : PDF inchangé)."""
    try:
        import pdfplumber
    except ImportError as exc:  # pragma: no cover - dépendance déclarée dans requirements.txt
        raise PdfExtractionError("Module « pdfplumber » manquant : pip install pdfplumber") from exc
    pages: list[list[Line]] = []
    removed_total = 0
    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            for n, page in enumerate(pdf.pages, start=1):
                clean, removed, bold = dedupe_page(page)
                removed_total += removed
                if not removed:  # cas général : lecture strictement identique à celle d'avant le dédoublonnage
                    raw = page.extract_words(x_tolerance=1.5, y_tolerance=2, keep_blank_chars=False)
                    words = [Word(w["text"], w["x0"], w["x1"], w["top"], w["bottom"]) for w in raw if w["text"].strip()]
                else:
                    raw = clean.extract_words(x_tolerance=1.5, y_tolerance=2, keep_blank_chars=False, return_chars=True)
                    words = [Word(w["text"], w["x0"], w["x1"], w["top"], w["bottom"],
                                  bold=2 * sum(id(c) in bold for c in w["chars"]) > len(w["chars"]))
                             for w in raw if w["text"].strip()]
                pages.append(group_lines(words, n))
    except Exception as exc:  # noqa: BLE001 - pdfminer lève des exceptions très variées
        raise PdfExtractionError(f"Lecture des positions impossible : {type(exc).__name__}: {exc}") from exc
    if stats is not None:
        stats["fake_bold"] = removed_total
    return pages


def pages_text(pages: list[list[Line]]) -> str:
    """Texte brut reconstitué à partir des lignes positionnées (repli quand pypdf ne trouve rien)."""
    return "\n".join(line.text for lines in pages for line in lines)


def group_lines(words: list[Word], page: int) -> list[Line]:
    """Regroupe les mots qui se chevauchent verticalement (tolère les décalages de police d'une même ligne)."""
    lines: list[Line] = []
    for w in sorted(words, key=lambda w: (w.top, w.x0)):
        h = max(w.bottom - w.top, 1.0)
        if lines:
            cur = lines[-1]
            overlap = min(cur.bottom, w.bottom) - max(cur.top, w.top)
            if overlap >= 0.5 * min(h, cur.height):
                cur.words.append(w)
                continue
        lines.append(Line(page, [w]))
    for line in lines:
        line.words.sort(key=lambda w: w.x0)
    return lines


def cells(line: Line) -> list[Column]:
    """Fusionne les mots séparés d'à peine plus d'un espace : « Prix Net » = une cellule, « Net   Montant » = deux."""
    chars = sum(len(w.text) for w in line.words)
    char_w = sum(w.x1 - w.x0 for w in line.words) / max(chars, 1)
    out: list[Column] = []
    for w in line.words:
        if out and w.x0 - out[-1].x1 <= 1.3 * char_w:
            last = out[-1]
            last.label, last.x1 = f"{last.label} {w.text}", max(last.x1, w.x1)
        else:
            out.append(Column(w.text, w.x0, w.x1))
    return out


# ----------------------------- En-tête du tableau -----------------------------
def assign_fields(columns: list[Column], mapping: Optional[dict[str, str]] = None) -> None:
    """Associe un champ à chaque colonne, soit d'après un modèle {champ: libellé}, soit d'après HEADER_SYNONYMS."""
    for c in columns:
        c.field = None
    if mapping:
        # « Produit + Couleur » : la description peut réunir plusieurs colonnes
        targets = [(fld, t) for fld, label in mapping.items() for t in mapping_targets(fld, label)]
        found: set[tuple[str, str]] = set()
        # libellés identiques d'abord, puis approchants : « Prix » ne doit pas capter la colonne « Prix Net »
        for exact in (True, False):
            for fld, target in targets:
                if (fld, target) in found:
                    continue
                for c in columns:
                    lab = normalize_label(c.label)
                    if c.field is None and (lab == target if exact else (target in lab or lab in target)):
                        c.field = fld
                        found.add((fld, target))
                        break
        return
    for fld, patterns in HEADER_SYNONYMS.items():
        for pattern in patterns:
            hit = next((c for c in columns if c.field is None and re.search(pattern, normalize_label(c.label))), None)
            if hit is not None:
                hit.field = fld
                break


def mapping_targets(fld: str, label: str) -> list[str]:
    """Libellés normalisés visés par un champ du modèle (plusieurs pour « Description = Produit + Couleur »
    ou « SKU = Article + Couleur »)."""
    parts = label.split("+") if fld in MULTI_COLUMN_FIELDS else [label]
    return [t for t in (normalize_label(p) for p in parts) if t]


def set_zones(columns: list[Column]) -> None:
    columns.sort(key=lambda c: c.x0)
    for i, c in enumerate(columns):
        c.lo = (columns[i - 1].x1 + c.x0) / 2 if i else float("-inf")
        c.hi = (c.x1 + columns[i + 1].x0) / 2 if i + 1 < len(columns) else float("inf")
        if c.field == "description":  # la désignation (alignée à gauche) déborde à droite jusqu'à la colonne suivante
            c.hi = columns[i + 1].x0 if i + 1 < len(columns) else float("inf")


def _aligned_start(seconds: list[tuple[float, float]], lines: int) -> Optional[float]:
    """Début de colonne révélé par les données : le x le plus à gauche où des mots commencent alignés (à FRONTIER_TOL
    près) sur assez de lignes, alors que les mots qui les précèdent finissent à des endroits différents (codes de
    longueurs différentes : « PCBL » | « KTN » puis la désignation toujours à x≈114). Des mots qui suivent un code de
    longueur fixe (« 001 Black », « 002 White ») ne révèlent rien : même colonne ou non, on ne peut pas le savoir."""
    for x in sorted({x0 for x0, _ in seconds}):
        group = [prev for x0, prev in seconds if x <= x0 <= x + FRONTIER_TOL]
        if (len(group) >= FRONTIER_MIN_LINES and len(group) >= FRONTIER_MIN_SHARE * lines
                and max(group) - min(group) >= FRONTIER_TOL):
            return x
    return None


def learn_zones(columns: list[Column], lines: list[Line], single_word: tuple[str, ...] = ()) -> list[str]:
    """Rapproche la frontière entre deux colonnes de TEXTE voisines quand les données ne sont pas sous leur en-tête
    (modifie `columns`) ; retourne les frontières déplacées, en langage simple. Lue sur les lignes article `lines` :
    - automatique : le début aligné de la colonne de droite (_aligned_start), à droite du libellé de celle de gauche ;
    - colonnes d'un seul mot (option du modèle, par en-tête) : la colonne s'arrête au 2e mot le plus à gauche, même
      avec un seul article.
    La frontière ne fait que reculer vers la gauche par rapport à la mi-distance entre en-têtes ; les colonnes
    chiffrées ne bougent jamais. Sans début aligné ni option, les zones restent celles de set_zones."""
    wanted = {normalize_label(s) for s in single_word if normalize_label(s)}
    notes: list[str] = []
    ordered = sorted(columns, key=lambda c: c.x0)
    for a, b in zip(ordered, ordered[1:]):
        if a.field in NUMERIC_FIELDS or b.field in NUMERIC_FIELDS:
            continue
        seconds: list[tuple[float, float]] = []  # (début d'un mot de texte de la zone de a, fin du mot qui le précède)
        after_first: list[float] = []  # débuts des mots de la zone de a après le 1er (nombres compris : code « 001 »)
        filled = 0
        for ln in lines:
            zone = [w for w in ln.words if a.holds(w)]
            text = [w for w in zone if parse_amount(w.text) is None]
            filled += bool(text)
            seconds += [(w.x0, prev.x1) for prev, w in zip(text, text[1:])]
            after_first += [w.x0 for w in zone[1:]]
        frontier = _aligned_start([(x0, prev) for x0, prev in seconds if x0 > a.x1], filled)
        how = "début des textes aligné"
        if normalize_label(a.label) in wanted and after_first:
            first = min(after_first)
            if frontier is None or first < frontier:
                frontier, how = first, "un seul mot par ligne"
        if frontier is not None and frontier < a.hi:
            a.hi = b.lo = frontier
            notes.append(f"« {a.label} » s'arrête à x≈{frontier:.0f}, « {b.label} » commence là ({how})")
    return notes


def merge_header(lines: list[Line]) -> list[Column]:
    """Recolle un en-tête sur plusieurs lignes : « Prix » au-dessus de « Catalogue » -> « Prix Catalogue »."""
    columns: list[Column] = []
    for line in lines:
        for cell in cells(line):
            hit = next((c for c in columns if cell.x0 < c.x1 and c.x0 < cell.x1), None)
            if hit:
                hit.label, hit.x0, hit.x1 = f"{hit.label} {cell.label}", min(hit.x0, cell.x0), max(hit.x1, cell.x1)
            else:
                columns.append(cell)
    return sorted(columns, key=lambda c: c.x0)


PRICE_FIELDS = {"unit_price_gross", "unit_price_net", "total", "public_price"}


def _header_score(columns: list[Column]) -> int:
    """Nombre de champs reconnus ; 0 si l'essentiel manque.

    En-tête valable : Qté + référence ou désignation, ou bien (quantités dans une grille « Taille: / Quantité: »
    sous chaque article, ex. Encore) référence + au moins un prix. Un en-tête avec Qté passe toujours devant.
    """
    fields = {c.field for c in columns if c.field}
    if "qty" in fields and fields & {"sku", "description"}:
        return 10 + len(fields)
    if "sku" in fields and fields & PRICE_FIELDS and len(fields) >= 3:
        return len(fields)
    return 0


def _digits_in_known_labels(line: Line, known: set[str]) -> bool:
    """Tous les morceaux chiffrés de la ligne sont des libellés exacts du modèle (jamais vrai sans modèle)."""
    with_digits = [c for c in cells(line) if re.search(r"\d", c.label)]
    return bool(known) and bool(with_digits) and all(normalize_label(c.label) in known for c in with_digits)


def find_header(lines: list[Line], mapping: Optional[dict[str, str]] = None) -> Optional[tuple[int, int, list[Column]]]:
    """Cherche le bloc de 1 à 3 lignes (sans chiffres, rapprochées) qui ressemble le plus à un en-tête de tableau.

    Retourne (index de début, index de fin exclu, colonnes avec champs et zones) ou None.
    """
    best: Optional[tuple[tuple[int, int, int], int, int, list[Column]]] = None
    targets = {k: mapping_targets(k, v) for k, v in (mapping or {}).items()}
    known = {t for ts in targets.values() for t in ts}
    for i in range(len(lines)):
        for size in (1, 2, 3):
            block = lines[i : i + size]
            # une ligne avec des chiffres n'est un en-tête que si ces chiffres sont dans un libellé du modèle (« TVA 20 % »)
            if len(block) < size or any(re.search(r"\d", ln.text) and not _digits_in_known_labels(ln, known) for ln in block):
                break
            if size > 1 and block[-1].top - block[-2].bottom > 1.2 * block[-2].height:
                break
            columns = merge_header(block)
            assign_fields(columns, mapping)
            score = _header_score(columns)
            # à égalité, le bloc dont les libellés collent exactement au modèle (en-tête complet), puis le plus court
            exact = sum(1 for c in columns if c.field and normalize_label(c.label) in targets.get(c.field, []))
            if score and (best is None or (score, exact, -size) > best[0]):
                best = ((score, exact, -size), i, i + size, columns)
    if best is None:
        return None
    _, start, end, columns = best
    set_zones(columns)
    return start, end, columns


# ----------------------------- Lignes de données -----------------------------
def parse_amount(token: str, decimal: str = "") -> Optional[float]:
    """« 1.050,30 » -> 1050.3 ; « €2223.76 » -> 2223.76 ; « 28,01- » -> -28.01 ; « 20,00% » -> 20.0.

    `decimal` (« , » ou « . ») lève l'ambiguïté de « 1,234 » / « 1.234 » quand le modèle le précise ; l'autre
    séparateur est alors celui des milliers. Vide = détection automatique.
    """
    t = token.strip().replace(" ", "").replace(" ", "")
    if not NUMBER_RE.match(t):
        return None
    t = t.strip("€$£%")
    neg = t.endswith("-") or t.startswith("-")
    t = t.strip("-")
    if decimal in (",", "."):
        t = t.replace("." if decimal == "," else ",", "").replace(decimal, ".")
    elif "," in t and "." in t:  # le dernier séparateur est la décimale
        dec = "," if t.rfind(",") > t.rfind(".") else "."
        t = t.replace("." if dec == "," else ",", "").replace(dec, ".")
    elif "," in t:
        t = t.replace(",", ".") if t.count(",") == 1 else t.replace(",", "")
    elif t.count(".") > 1:  # 1.234.567
        t = t.replace(".", "")
    try:
        value = float(t)
    except ValueError:
        return None
    return -value if neg else value


def by_field(columns: list[Column]) -> dict[str, Column]:
    return {c.field: c for c in columns if c.field}


def is_number_word(w: Word) -> bool:
    return parse_amount(w.text) is not None and not BARCODE_RE.match(w.text)


def column_of(columns: list[Column], w: Word) -> Optional[Column]:
    """Colonne d'un mot (règle de découpage, robuste au texte qui déborde) :
    - un nombre va à la colonne la plus proche, alignement à droite ou centré (même règle que _numeric) quand c'est une
      colonne chiffrée (Qté, prix, total) ;
    - un mot de texte ne va jamais dans une colonne chiffrée : sous l'en-tête « Qty », la fin d'une désignation
      (« / Natural Black ») reste à la colonne de texte à sa gauche ;
    - sinon, la colonne dont la zone le contient (règle d'avant)."""
    holders = [c for c in columns if c.holds(w)]
    if is_number_word(w):
        nearest = min(columns, key=lambda c: c.distance(w), default=None)
        if nearest is not None and nearest.field in NUMERIC_FIELDS:
            return nearest
        return holders[0] if holders else None
    text = [c for c in holders if c.field not in NUMERIC_FIELDS]
    if text:
        return text[0]
    if holders:  # texte sous une colonne chiffrée : à la colonne de texte la plus proche à sa gauche
        left = [c for c in columns if c.field not in NUMERIC_FIELDS and c.x0 <= w.x0]
        return max(left, key=lambda c: c.x0, default=None)
    return None


def _sku_in_column(line: Line, col: Column) -> Optional[Word]:
    """Référence sous une colonne : 1er mot avec un chiffre (pas un code-barres), sinon code en majuscules seul."""
    zone = [w for w in line.words if col.holds(w) and SKU_TOKEN_RE.match(w.text) and not w.text.endswith(":")]
    with_digit = [w for w in zone if any(ch.isdigit() for ch in w.text) and not BARCODE_RE.match(w.text)]
    if with_digit:
        return with_digit[0]
    if len(zone) == 1 and zone[0].text.isupper() and len(zone[0].text) >= 4:
        return zone[0]
    return None


def _sku_columns(columns: list[Column]) -> list[Column]:
    return sorted((c for c in columns if c.field == "sku"), key=lambda c: c.x0)


def _sku_parts(line: Line, columns: list[Column]) -> list[Word]:
    """« SKU = Article + Couleur » : un morceau par colonne, de gauche à droite (morceaux absents omis).

    Le 1er morceau suit la règle d'une référence ; les suivants sont le 1er code de leur colonne (« BLK », « 001 »)."""
    cols = _sku_columns(columns)
    parts = [_sku_in_column(line, cols[0])] if cols else []
    for col in cols[1:]:
        parts.append(next((w for w in line.words if col.holds(w) and SKU_PART_RE.match(w.text)), None))
    return [w for w in parts if w is not None]


def _prefix_sku(line: Line, prefix: str) -> Optional[tuple[Word, list[Word]]]:
    """Référence juste après le libellé du modèle (« Art.-Nr. 12345 », sur un ou plusieurs mots) : (référence, mots du libellé)."""
    labels = [normalize_label(p) for p in prefix.split()]
    k = len(labels)
    for i in range(len(line.words) - k):
        if [normalize_label(w.text) for w in line.words[i : i + k]] == labels:
            token = line.words[i + k]
            if SKU_TOKEN_RE.match(token.text) and any(ch.isdigit() for ch in token.text):
                return token, line.words[i : i + k]
    return None


def _sku_word(line: Line, fields: dict[str, Column], columns: Optional[list[Column]] = None, prefix: str = "") -> Optional[Word]:
    """Référence : sous la colonne SKU (1er mot avec un chiffre, sinon code en majuscules seul),
    ou bien juste après un libellé « SKU: », « Réf. »… dans la désignation (ex. VPM).

    Avec un modèle : `prefix` = libellé propre au fournisseur ; plusieurs colonnes SKU (« Article + Couleur ») :
    le 1er morceau suffit à reconnaître une ligne article (la référence complète est recollée dans _build_items)."""
    sku_cols = _sku_columns(columns) if columns is not None else []
    if len(sku_cols) > 1:  # la 1re colonne (« Article ») est obligatoire : la couleur seule n'est pas une référence
        first = _sku_in_column(line, sku_cols[0])
        if first is not None:
            return first
    elif fields.get("sku") is not None:
        word = _sku_in_column(line, fields["sku"])
        if word is not None:
            return word
    if prefix.strip():
        found = _prefix_sku(line, prefix)
        if found:
            return found[0]
    for label, token in zip(line.words, line.words[1:]):
        if INLINE_SKU_RE.match(label.text) and SKU_TOKEN_RE.match(token.text) and any(ch.isdigit() for ch in token.text):
            return token
    return None


def decode_size(code: str) -> str:
    """Code de taille de la facture -> taille lisible : « 3913 » -> « 39 1/3 », « 4223 » -> « 42 2/3 », sinon inchangé."""
    m = FRACTION_SIZE_RE.match(code)
    return f"{m.group(1)} {'1/3' if m.group(2) == '13' else '2/3'}" if m else code


def _size_pairs(line: Line, columns: list[Column]) -> list[tuple[str, int, list[Word]]]:
    """Paires (code taille, quantité, mots) de la colonne « Tailles / Quantités ».

    La répartition déborde souvent largement de son en-tête (elle commence sous « Quantité Totale ») :
    on la cherche entre les centres des colonnes voisines.
    """
    col = by_field(columns).get("sizes")
    if col is None:
        return []
    i = columns.index(col)
    lo = columns[i - 1].center if i else float("-inf")
    hi = columns[i + 1].center if i + 1 < len(columns) else float("inf")
    text, spans = "", []
    for w in line.words:
        if lo <= w.xc < hi:
            spans.append((len(text), len(text) + len(w.text), w))
            text += w.text + " "
    return [
        (m.group(1), int(m.group(2)), [w for s, e, w in spans if s < m.end() and e > m.start()])
        for m in SIZE_PAIR_RE.finditer(text)
    ]


def grid_row(line: Line) -> Optional[tuple[str, list[Word]]]:
    """Ligne d'une grille de tailles : ("sizes" | "qty", mots des valeurs après le libellé) ou None."""
    for i, w in enumerate(line.words):
        values = line.words[i + 1 :]
        if values and GRID_SIZE_LABEL_RE.match(w.text):
            return "sizes", values
        if values and GRID_QTY_LABEL_RE.match(w.text) and all(parse_amount(v.text) is not None for v in values):
            return "qty", values
    return None


def _grid_pairs(lines: list[Line]) -> list[tuple[str, int, list[Word]]]:
    """Grille « Taille: / Quantité: » -> paires (taille, quantité) : chaque quantité va à la taille au-dessus d'elle."""
    sizes: list[Word] = []
    out: list[tuple[str, int, list[Word]]] = []
    for ln in lines:
        row = grid_row(ln)
        if row and row[0] == "sizes":
            sizes = row[1]
        elif row and row[0] == "qty" and sizes:
            for q in row[1]:
                value = parse_amount(q.text)
                if value and value > 0:
                    size = min(sizes, key=lambda s: abs(s.xc - q.xc))
                    out.append((size.text, int(value), [size, q]))
            sizes = []
    return out


def size_row(line: Line) -> bool:
    """Ligne de tailles sans libellé : uniquement des tailles (« XXS XS S M L XL », « O/S », « 39 40 41 »)."""
    return bool(line.words) and all(SIZE_TOKEN_RE.match(w.text) for w in line.words)


def _unlabeled_grid(ordered: list[Line], columns: list[Column]) -> tuple[list[tuple[str, int, list[Word]]], list[Line], set[int]]:
    """Grille sans libellés : une ligne de tailles, puis la ligne suivante dont les nombres sont alignés sous ces tailles
    (à gauche des colonnes chiffrées : « _ 1 2 2   5  40,00  200,00 »). Retourne (paires, lignes de tailles, mots utilisés).
    Taille unique (« O/S ») : pas de paire, l'article garde sa quantité totale sans taille."""
    numeric = [c for c in columns if c.field in NUMERIC_FIELDS]
    limit = min((c.lo if c.lo != float("-inf") else c.x0 for c in numeric), default=float("inf"))
    pairs: list[tuple[str, int, list[Word]]] = []
    size_lines: list[Line] = []
    consumed: set[int] = set()
    for sizes, qtys in zip(ordered, ordered[1:]):
        if not size_row(sizes) or size_row(qtys):
            continue
        found = []
        for q in qtys.words:
            value = parse_amount(q.text)
            if value is None or value <= 0 or not float(value).is_integer() or q.xc >= limit:
                continue
            s = min(sizes.words, key=lambda s: abs(s.xc - q.xc))
            if abs(s.xc - q.xc) <= GRID_ALIGN_TOL or s.x0 - 3 <= q.xc <= s.x1 + 3:  # centrée, ou sous une taille large
                found.append((s.text, int(value), [s, q]))
        if not found:
            continue
        size_lines.append(sizes)
        consumed |= {id(w) for w in sizes.words} | {id(w) for _, _, words in found for w in words}
        if not all(ONE_SIZE_RE.match(s.text) for s in sizes.words):
            pairs += found
    return pairs, size_lines, consumed


def _size_words(line: Line, columns: list[Column]) -> set[int]:
    return {id(w) for _, _, words in _size_pairs(line, columns) for w in words}


def _numeric(line: Line, fld: str, columns: list[Column], skip: Optional[set[int]] = None) -> Optional[Word]:
    """Nombre de la ligne rangé sous la colonne `fld` : chaque nombre va à l'en-tête le plus proche,
    et si plusieurs nombres tombent sous la même colonne, le plus proche gagne. Les mots de la répartition
    par taille (« 40 / 1 ») ne sont jamais pris pour une quantité ou un prix."""
    skip = _size_words(line, columns) if skip is None else skip
    best: Optional[tuple[float, Word]] = None
    for w in line.words:
        if id(w) in skip or parse_amount(w.text) is None or BARCODE_RE.match(w.text):
            continue
        col = min(columns, key=lambda c: c.distance(w))
        if col.field == fld and (best is None or col.distance(w) < best[0]):
            best = (col.distance(w), w)
    return best[1] if best else None


def _is_footer(line: Line) -> bool:
    """Fin du tableau : un total (« Sous-total », « Total units »…) ou un titre de pied de facture seul dans sa cellule
    (« PAYMENT INFORMATION », « Bank details », « Terms & conditions »…)."""
    return any(FOOTER_RE.match(c.label) or FOOTER_TITLE_RE.fullmatch(normalize_label(c.label)) for c in cells(line))


def info_label(line: Line) -> str:
    """Libellé normalisé d'une ligne « Libellé: valeur » (« HS Code: 640399 » -> « hs code »), sinon vide. Jamais les
    libellés qui portent une donnée lue ailleurs (prix public, grille de tailles, référence, totaux)."""
    m = INFO_LINE_RE.match(line.text)
    if not m or len(cells(line)) != 1:  # « code EAN : | DECK OPUS » : la désignation continue dans une autre colonne
        return ""
    label = m.group(1)
    if PUBLIC_PRICE_LABEL_RE.match(label + ":") or GRID_SIZE_LABEL_RE.match(label + ":") or GRID_QTY_LABEL_RE.match(label + ":") \
            or INLINE_SKU_RE.match(label) or FOOTER_RE.match(label):
        return ""
    return normalize_label(label)


def repeated_info_labels(pages: list[list[Line]], minimum: int = INFO_LINE_MIN_REPEAT) -> set[str]:
    """Libellés de lignes « Libellé: valeur » répétés dans le document (« HS Code: », « Country of origin: »…) : ces
    lignes d'information accompagnent chaque article mais n'en font pas partie (ni article, ni désignation)."""
    counts: dict[str, int] = {}
    for lines in pages:
        for line in lines:
            key = info_label(line)
            if key:
                counts[key] = counts.get(key, 0) + 1
    return {k for k, n in counts.items() if n >= minimum}


def parse_pages(
    pages: list[list[Line]], mapping: Optional[dict[str, str]] = None, options: Optional[ParseOptions] = None,
) -> tuple[list[LineItem], TableTrace]:
    """Pages de lignes positionnées -> articles + trace détaillée.

    Une ligne « article » = une référence + une quantité. Les autres lignes du tableau sont rattachées ainsi :
    - collée sous un article -> suite de sa désignation ;
    - collée au-dessus d'un article, après un blanc -> début de sa désignation (ex. Santa Cruz, VPM) ;
    - en haut de page, avant le premier article -> suite du dernier article de la page précédente (ex. V7).
    `options` = options facultatives du modèle (ParseOptions) ; par défaut, lecture automatique inchangée.
    """
    opts = options or DEFAULT_OPTIONS
    held: Optional[tuple[Line, list[Line]]] = None  # item_layout « stacked » : référence en attente de ses quantités
    trace = TableTrace()
    columns: list[Column] = []
    rows: list[tuple[Line, list[Line]]] = []  # (ligne article, lignes de suite)
    inside = False
    traces: dict[int, LineTrace] = {}
    info_labels = repeated_info_labels(pages)  # « HS Code: », « Country of origin: »… : jamais articles ni désignation

    def mark(ln: Line, role: str, detail: str) -> None:
        traces[id(ln)].role, traces[id(ln)].detail = role, detail

    def flush(pending: list[Line], page_top: bool) -> None:
        # une quantité sans référence = ligne de regroupement / sous-total (ex. VPM « 1 PM - Red LTR » + « 6 336.00 ») :
        # ce n'est pas la suite de l'article de la page précédente
        group_row = "qty" in by_field(columns) and any(_numeric(ln, "qty", columns) for ln in pending)
        for ln in pending:
            if group_row:
                mark(ln, ROLE_IGNORED, "ligne de regroupement (quantité sans référence)")
            elif page_top and rows:
                rows[-1][1].append(ln)
                mark(ln, ROLE_CONT, f"haut de page : suite de {rows[-1][0].text.split()[0]}")
            else:
                mark(ln, ROLE_IGNORED, "isolée par des blancs, sans article collé")
        pending.clear()

    for lines in pages:
        header = find_header(lines, mapping)
        h_start, h_end = (header[0], header[1]) if header else (-1, -1)
        if header:
            columns = header[2]
            trace.columns = columns
        fields = by_field(columns)
        pending: list[Line] = []
        prev: Optional[Line] = None
        page_has_item = False
        for idx, line in enumerate(lines):
            lt = traces[id(line)] = LineTrace(line.page, round(line.top, 1), line.text, ROLE_OUTSIDE)
            trace.lines.append(lt)
            if h_start <= idx < h_end:
                lt.role = ROLE_HEADER
                lt.detail = " | ".join(f"{c.label} → {TABLE_FIELDS[c.field]}" if c.field else c.label for c in columns)
                inside, prev = True, None
                continue
            if not inside or not fields or idx < h_start:
                continue
            gap = prev is not None and line.top - prev.bottom > 0.9 * prev.height
            prev = line
            ignored = contains_any(line.text, opts.ignore_lines)
            if ignored:  # ligne écartée par le modèle (frais, sous-total, en-tête de lettre répété…)
                lt.role, lt.detail = ROLE_IGNORED, f"ignorée par le modèle (« {ignored} »)"
                continue
            if gap and pending:
                flush(pending, not page_has_item)
            grid = grid_row(line)
            if grid and rows and page_has_item:  # « Taille: 5 5.5… » / « Total ht ligne: 945€ Quantité: 2 2… »
                rows[-1][1].append(line)
                lt.role, lt.detail = ROLE_CONT, f"grille {'des tailles' if grid[0] == 'sizes' else 'des quantités'} de {rows[-1][0].text.split()[0]}"
                continue
            sku = _sku_word(line, fields, columns, opts.sku_prefix)
            if "qty" in fields:
                qty = _numeric(line, "qty", columns)
            else:  # quantités dans une grille sous l'article : la ligne article porte la référence et un prix
                qty = next((w for f in PRICE_FIELDS & set(fields) if (w := _numeric(line, f, columns))), None)
            if opts.item_layout == "stacked" and not _is_footer(line):
                # article sur plusieurs lignes (Obey) : la référence d'abord, sans quantité ; les quantités et les prix
                # sur une ligne suivante, sans référence ; entre les deux, la ligne des tailles
                if sku and not qty:
                    if held is not None:
                        mark(held[0], ROLE_IGNORED, "référence sans ligne de quantités")
                    held = (line, [])
                    lt.role, lt.detail = ROLE_ITEM, f"SKU {sku.text} · quantités sur une ligne suivante"
                    continue
                if held is not None and not sku:
                    if qty:
                        rows.append((held[0], [*held[1], line]))
                        lt.role, lt.detail = ROLE_CONT, f"quantités de {held[0].text.split()[0]} (Qté {qty.text})"
                        held, page_has_item = None, True
                        pending.clear()
                    else:
                        held[1].append(line)
                        lt.role, lt.detail = ROLE_CONT, f"ligne de {held[0].text.split()[0]} (avant ses quantités)"
                    continue
            page_break = None if (sku and qty) else contains_any(line.text, opts.page_break_labels)
            if page_break:  # « À reporter » : le tableau continue à la page suivante, même sans en-tête répété
                lt.role, lt.detail = ROLE_IGNORED, f"report de page (« {page_break} ») : le tableau continue"
                flush(pending, not page_has_item)
            elif not (sku and qty) and _is_footer(line):
                lt.role, lt.detail = ROLE_FOOTER, "fin du tableau (total / sous-total)"
                flush(pending, not page_has_item)
                inside = False
            elif NOISE_RE.search(line.text) and not _size_pairs(line, columns):  # « 4423 / 1 » n'est pas « page 1/4 »
                lt.role, lt.detail = ROLE_IGNORED, "ligne d'information (n° commande, douane, origine, page…)"
            elif not (sku and qty) and info_label(line) in info_labels:
                lt.role, lt.detail = ROLE_IGNORED, f"ligne d'information répétée (« {line.text.split(':')[0]}: »)"
            elif sku and qty:
                lt.role = ROLE_ITEM
                lt.detail = f"SKU {sku.text} · " + (f"Qté {qty.text}" if "qty" in fields else f"prix {qty.text}, quantités dans la grille")
                for ln in pending:
                    mark(ln, ROLE_CONT, f"début de désignation de {sku.text}")
                rows.append((line, list(pending)))
                pending.clear()
                page_has_item = True
            elif rows and page_has_item and not gap and not pending:
                rows[-1][1].append(line)
                lt.role, lt.detail = ROLE_CONT, f"suite de {rows[-1][0].text.split()[0]}"
            else:
                pending.append(line)
                lt.role, lt.detail = ROLE_IGNORED, "en attente : rattachée à l'article suivant s'il est collé"
        flush(pending, not page_has_item)

    if not columns:
        trace.problem = (
            "Aucune ligne d'en-tête de tableau reconnue : il faut au moins une colonne Quantité/Qté et une colonne "
            "Référence/Code/Article ou Désignation (ou un modèle fournisseur dont les libellés correspondent)."
        )
        return [], trace
    # frontières lues sur toutes les lignes article du document (les articles sont lus avec les colonnes de la
    # dernière page, qui peut n'en avoir qu'un)
    trace.frontiers = learn_zones(columns, [anchor for anchor, _ in rows], opts.single_word)
    built = [_build_items(anchor, extra, columns, trace, opts) for anchor, extra in rows]
    groups = _group_rows(rows, built, columns)
    for n, info in sorted(groups.items(), reverse=True):  # lignes de regroupement : tracées, jamais des articles
        anchor, extra = rows[n]
        trace.groups.insert(0, info)
        mark(anchor, ROLE_GROUP, f"ligne de regroupement {info['sku']}{' en gras' if info['bold'] else ''} : sous-total de "
                                 f"{info['children']} article(s), Qté {info['qty']}" + (
                                     f", Total {info['total']:.2f}" if info["total"] is not None else "") + " (sommes vérifiées)")
        for ln in extra:
            mark(ln, ROLE_GROUP, f"suite de la ligne de regroupement {info['sku']}")
        del trace.cells[n]
    items = [it for n, its in enumerate(built) if n not in groups for it in its]
    if not items:
        trace.problem = "En-tête trouvé, mais aucune ligne ne contient à la fois une référence et une quantité sous ces colonnes."
    return items, trace


def _amount_tol(total: float) -> float:
    return max(0.05, 0.005 * abs(total))


def _row_total(item: LineItem) -> Optional[float]:
    if item.total is not None:
        return item.total
    return round(item.qty * item.unit_price_net, 2) if item.unit_price_net is not None else None


def _group_rows(rows: list[tuple[Line, list[Line]]], built: list[list[LineItem]], columns: list[Column]) -> dict[int, dict]:
    """Lignes de regroupement (sous-total d'un modèle, ex. VPM « F11000 | 1 PM - Black | 13 | 702.00 ») : {n° de ligne: infos}.

    Règle (toutes les conditions) : une ligne avec référence S et quantité, SANS prix unitaire ; suivie d'au moins un
    article dont la référence commence par S (et est plus longue), la série s'arrêtant au premier article qui ne
    commence pas par S (même sur la page suivante) ; somme des Qté de la série = sa Qté ; si elle a un total, somme des
    totaux = son total (à max(0,05 € ; 0,5 %) près). Le gras ne sert que d'indice dans la trace.
    Préfixe trouvé mais sommes différentes : la ligne reste un article, avec une alerte (à corriger par l'utilisateur)."""
    fields = by_field(columns)
    # quantités dans une grille, ou aucune colonne de prix unitaire (« pas de PU » ne distinguerait rien) : pas de regroupement
    if "qty" not in fields or not {"unit_price_gross", "unit_price_net"} & set(fields):
        return {}
    groups: dict[int, dict] = {}
    for n, its in enumerate(built):
        if len(its) != 1:
            continue
        head = its[0]
        if not head.sku or head.qty <= 0 or head.unit_price_gross is not None or head.unit_price_net is not None:
            continue
        children: list[LineItem] = []
        for nxt in built[n + 1:]:
            if not nxt or not all(c.sku.startswith(head.sku) and len(c.sku) > len(head.sku) for c in nxt):
                break
            children += nxt
        if not children:
            continue
        qty = sum(c.qty for c in children)
        totals = [_row_total(c) for c in children]
        total = round(sum(t for t in totals if t is not None), 2)
        same_total = head.total is None or (None not in totals and abs(total - head.total) <= _amount_tol(head.total))
        if qty == head.qty and same_total:
            groups[n] = {"sku": head.sku, "qty": head.qty, "total": head.total, "children": len(children),
                         "page": rows[n][0].page, "bold": all(w.bold for w in rows[n][0].words)}
        else:
            details = [f"Qté {head.qty} ≠ somme {qty}"] if qty != head.qty else []
            details += [f"Total {head.total:.2f} ≠ somme {total:.2f}"] if not same_total else []
            head.warnings.append(f"Ligne de regroupement probable (sous-total de {len(children)} article(s) "
                                 f"{head.sku}…) : {', '.join(details)}")
    return groups


def _build_items(
    anchor: Line, extra: list[Line], columns: list[Column], trace: TableTrace, opts: ParseOptions = DEFAULT_OPTIONS,
) -> list[LineItem]:
    """Un article de la facture -> une ligne, ou une ligne par taille s'il a une répartition « 40 / 1  42 / 2 »
    ou une grille « Taille: / Quantité: »."""
    fields = by_field(columns)
    sku_col, size_col = fields.get("sku"), fields.get("sizes")
    desc_cols = [c for c in columns if c.field == "description"]
    ordered = sorted([anchor, *extra], key=lambda l: (l.page, l.top))
    grid_lines = [ln for ln in ordered if grid_row(ln)]
    sku_word = _sku_word(anchor, fields, columns, opts.sku_prefix)
    item = LineItem(sku=sku_word.text if sku_word else "")
    used: set[int] = {id(sku_word)}
    sku_cols = _sku_columns(columns)
    if sku_word is not None and len(sku_cols) > 1 and sku_cols[0].holds(sku_word):
        # « SKU = Article + Couleur » : morceaux imprimés recollés par un tiret (rien n'est inventé)
        parts = _sku_parts(anchor, columns)
        item.sku = "-".join(w.text for w in parts)
        used |= {id(w) for w in parts}
        if len(parts) < len(sku_cols):
            item.warnings.append(f"Référence incomplète : {len(parts)} morceau(x) sur {len(sku_cols)} colonnes")
    elif sku_word is not None and (sku_col is None or not sku_col.holds(sku_word)):  # « SKU: F1100 » dans la désignation
        found = _prefix_sku(anchor, opts.sku_prefix) if opts.sku_prefix.strip() else None
        if found and found[0] is sku_word:  # libellé du modèle, éventuellement sur plusieurs mots
            used |= {id(w) for w in found[1]}
        else:
            i = anchor.words.index(sku_word)
            used.add(id(anchor.words[i - 1]))
    # répartition par taille : selon la disposition du modèle (vide = automatique : paires, sinon grille)
    layout = opts.size_layout
    pairs = [p for ln in ordered for p in _size_pairs(ln, columns)] if layout in ("", "pairs") else []
    if not pairs and layout in ("", "grid"):
        pairs = _grid_pairs(grid_lines)
    if not pairs and layout == "grid":  # grille sans libellés « XXS XS S M » / quantités dessous (choisie par le modèle)
        pairs, size_lines, consumed = _unlabeled_grid(ordered, columns)
        grid_lines = [*grid_lines, *size_lines]
        used |= consumed
    used |= {id(w) for _, _, words in pairs for w in words}
    used |= {id(w) for ln in grid_lines if grid_row(ln) for w in grid_row(ln)[1]}

    # colonnes « Taille (une par ligne) » et « Couleur » : sur la ligne article, sinon ses lignes de suite ; jamais dans
    # la désignation. Un mot à cheval sur la désignation (qui déborde jusqu'à la colonne suivante) lui reste.
    for fld in ("size", "color"):
        col = fields.get(fld)
        if col is None:
            continue
        own = lambda ln: [w for w in ln.words if col.holds(w) and not any(d.holds(w) for d in desc_cols)]  # noqa: E731
        words = next((ws for ln in [anchor, *extra] if ln not in grid_lines and (ws := [w for w in own(ln) if id(w) not in used])), [])
        if not (fld == "size" and pairs):  # une répartition « taille / qté » trouvée malgré tout reste prioritaire
            setattr(item, fld, " ".join(w.text for w in words))
        used |= {id(w) for ln in ordered for w in own(ln)}

    for fld in NUMERIC_FIELDS:
        if fld not in fields:
            continue
        word = _numeric(anchor, fld, columns, used) or next(
            (w for ln in extra if (w := _numeric(ln, fld, columns, used))), None
        )
        if word is None:
            continue
        used.add(id(word))
        value = parse_amount(word.text, opts.decimal)
        if fld == "qty":
            if value != int(value):
                item.warnings.append(f"Quantité non entière : {word.text}")
            item.qty = int(value)
        else:
            setattr(item, fld, value)

    if "public_price" not in fields and item.public_price is None:  # « MSRP: 16,00 » sur une ligne sous l'article
        for ln in ordered:
            label, value = next(((a, b) for a, b in zip(ln.words, ln.words[1:]) if PUBLIC_PRICE_LABEL_RE.match(a.text)
                                 and id(b) not in used and parse_amount(b.text, opts.decimal) is not None), (None, None))
            if label is not None:
                item.public_price = parse_amount(value.text, opts.decimal)
                used |= {id(label), id(value)}
                break

    if size_col is not None and not pairs and layout != "none":  # colonne « Taille » simple : une taille par ligne
        size = " ".join(w.text for w in anchor.words if size_col.holds(w) and id(w) not in used)
        item.size = size
        used |= {id(w) for w in anchor.words if size_col.holds(w)}

    barcode_col = fields.get("barcode")
    if barcode_col is not None:  # colonne Code-barres du modèle : sur la ligne article, sinon ses lignes de suite
        code = next((w for ln in [anchor, *extra] for w in ln.words
                     if barcode_col.holds(w) and BARCODE_RE.match(w.text) and id(w) not in used), None)
        if code is not None:
            item.barcode = code.text
            used.add(id(code))
        used |= {id(w) for ln in ordered for w in ln.words if barcode_col.holds(w)}  # jamais dans la désignation

    desc_lines = ordered
    if opts.item_layout == "stacked":
        # article sur plusieurs lignes : la désignation s'arrête à la ligne des quantités ; ce qui suit (prix public,
        # composition, douane, mentions de bas de page…) n'en fait pas partie
        qty_line = next((ln for ln in extra if any(_numeric(ln, f, columns, set()) for f in NUMERIC_FIELDS if f in fields)), None)
        desc_lines = ordered[: ordered.index(qty_line)] if qty_line in ordered else ordered
    desc: list[str] = []
    numeric_cols = [c for c in columns if c.field in NUMERIC_FIELDS]
    text_cols = [c for c in columns if c.field not in NUMERIC_FIELDS]
    for ln in desc_lines:
        if ln in grid_lines:  # « Produits: 21  Taille: … » n'est pas de la désignation
            continue
        # sur la ligne article, la désignation déborde souvent sous l'en-tête Référence ; pas sur les lignes de suite
        ref_cols = sku_cols if len(sku_cols) > 1 else ([sku_col] if sku_col is not None else [])
        zones = [*desc_cols, *(ref_cols if ln is anchor or not desc_cols else [])]
        last: Optional[Word] = None  # dernier mot de désignation de la ligne
        gap = OVERFLOW_GAP * sum(w.x1 - w.x0 for w in ln.words) / max(sum(len(w.text) for w in ln.words), 1)
        for w in ln.words:
            if id(w) in used:
                continue
            if BARCODE_RE.match(w.text):
                item.barcode = item.barcode or w.text
            elif any(z.holds(w) for z in zones):
                desc.append(w.text)
                last = w
            elif (desc_cols and last is not None and parse_amount(w.text) is None and w.x0 - last.x1 <= gap
                  and any(c.holds(w) for c in numeric_cols) and not any(c.holds(w) for c in text_cols)):
                # désignation qui déborde sous l'en-tête d'une colonne CHIFFRÉE (« … Black / Natural » sous « Qty ») : un mot
                # de texte collé au précédent n'est jamais une quantité ni un prix (une colonne de texte, elle, garde ses mots)
                desc.append(w.text)
                last = w
    item.description = " ".join(desc)
    if opts.size_pattern and not pairs and not item.size:
        apply_size_pattern(item, opts.size_pattern)

    owner = {id(w): column_of(columns, w) for w in anchor.words}  # un mot = une seule colonne (texte jamais sous Qté)
    cells_row = {c.label: " ".join(w.text for w in anchor.words if owner[id(w)] is c) for c in columns}
    if pairs:
        cells_row["→ Tailles lues"] = ", ".join(f"{decode_size(code)} ×{q}" for code, q, _ in pairs)
    trace.cells.append(cells_row)
    check_amounts(item, bool(pairs))
    return size_variants(item, pairs)


# Fin de lecture d'un article, commune aux PDF et aux fichiers tableur (converter/tabular_reader.py)
def apply_size_pattern(item: LineItem, pattern: str) -> None:
    """Taille écrite dans la désignation (motif choisi dans le modèle) : lue, puis retirée du nom ; jamais devinée."""
    size, name, problem = size_from_text(item.description, pattern)
    if size:
        item.size, item.description = size, name
    elif problem:
        item.warnings.append(problem)


def check_amounts(item: LineItem, has_sizes: bool = False) -> None:
    """PU Net déduit s'il manque, puis alertes de quantité et de calcul (Qté × PU Net ≈ Total)."""
    tol = lambda total: max(0.05, 0.005 * abs(total))  # noqa: E731
    if item.unit_price_net is None and item.unit_price_gross is not None:  # un seul prix d'achat sur la facture
        item.unit_price_net = item.unit_price_gross
        if item.qty and item.total is not None and abs(item.qty * item.unit_price_gross - item.total) > tol(item.total):
            item.unit_price_net = round(item.total / item.qty, 2)  # remise appliquée : coût réel = Total / Qté
    if item.qty <= 0 and not has_sizes:
        item.warnings.append("Quantité absente ou nulle")
    if item.qty and item.unit_price_net is not None and item.total is not None:
        if abs(item.qty * item.unit_price_net - item.total) > tol(item.total):
            item.warnings.append("Qté × PU Net ≠ Total")


def size_variants(item: LineItem, pairs: list[tuple[str, int, list]]) -> list[LineItem]:
    """Un article -> une ligne par taille de sa répartition (taille, qté, mots lus) ; l'article seul sans répartition."""
    if not pairs:
        return [item]
    split_total = sum(q for _, q, _ in pairs)
    out = []
    for code, q, _ in pairs:
        variant = replace(
            item,
            sku=item.sku,  # SKU exact du fournisseur, partagé par les tailles (la variante = SKU + taille)
            qty=q,
            size=decode_size(code),
            total=round(q * item.unit_price_net, 2) if item.unit_price_net is not None else None,
            warnings=list(item.warnings),
        )
        if item.qty and split_total != item.qty:
            variant.warnings.append(f"Somme des tailles ({split_total}) ≠ Qté totale ({item.qty})")
        if code.count("/") >= 2:  # « S/ML/XL » : plusieurs tailles collées à l'impression
            variant.warnings.append(f"Taille ambiguë « {code} » : vérifiez-la")
        out.append(variant)
    return out

