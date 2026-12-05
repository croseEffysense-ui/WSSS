"""Lecture des factures tableur (CSV, XLSX) : fichier -> tableau de textes -> articles (LineItem).

Rejoint la chaîne des PDF au niveau des LineItem : normalisation, alertes, contrôles, étapes 2 et 3 et CSV Shopify sont
communs. Lecture déterministe et prudente :
- CSV : encodage (UTF-8 avec ou sans BOM, sinon Windows cp1252), séparateur « ; », « , » ou tabulation ;
- XLSX : choix de la feuille, valeurs enregistrées par Excel (aucune formule évaluée), cellules fusionnées ;
- ligne d'en-tête retrouvée par ses libellés (lignes de titre ou d'adresse au-dessus) ;
- lignes vides, de total, de commentaire (ni quantité ni prix) et lignes ignorées du modèle : écartées, avec la raison ;
- nombres en texte (« 62,50 », « 1 234,56 € ») ; tailles en colonnes (grille) ou une taille par ligne.
Sécurité : taille maximale, macros (.xlsm, vbaProject.bin) refusées, archive XLSX démesurée refusée. Rien n'est écrit :
le fichier reste en mémoire. Module sans Streamlit : testable isolément.
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional

from .formats import MULTI_COLUMN_FIELDS, normalize_label
from .models import LineItem
from .table_parser import (
    BARCODE_RE, FOOTER_RE, NUMERIC_FIELDS, ROLE_FOOTER, ROLE_HEADER, ROLE_IGNORED, ROLE_ITEM, SIZE_TOKEN_RE, Column,
    LineTrace, ParseOptions, TableTrace, apply_size_pattern, check_amounts, contains_any, parse_amount, size_variants,
)

MAX_FILE_BYTES = 5 * 1024 * 1024  # fichier déposé
MAX_UNZIPPED_BYTES = 50 * 1024 * 1024  # contenu décompressé d'un XLSX (protection contre les « bombes zip »)
MAX_ROWS = 20_000
MAX_COLUMNS = 200
HEADER_SEARCH_ROWS = 30  # l'en-tête est cherché dans les premières lignes
SEPARATORS = {";": ";", ",": ",", "tab": "\t"}  # valeur du modèle (formats.CSV_SEPARATORS) -> caractère
ENCODING_LABELS = {"utf-8-sig": "UTF-8", "cp1252": "Windows (cp1252)"}
# champs dont l'en-tête réunit plusieurs colonnes « A + B » : ceux des PDF, et la grille de tailles en colonnes
TABULAR_MULTI_FIELDS = (*MULTI_COLUMN_FIELDS, "sizes")
ROLE_COMMENT = "commentaire"  # ligne de texte sans quantité ni prix (« POUR ELIOT ») : jamais un article
_NUMBER_TEXT_RE = re.compile(r"^[€$£]?\s*-?[\d .,  ]+\s*[€$£%]?-?$")


class TabularError(ValueError):
    """Fichier refusé ou illisible : message en français, affiché tel quel."""


@dataclass
class Table:
    """Contenu d'une feuille (ou d'un CSV) : une liste de lignes de textes, ligne 1 du fichier = rows[0]."""

    rows: list[list[str]]
    sheet: str = ""  # feuille lue (XLSX)
    sheets: list[str] = field(default_factory=list)  # feuilles du classeur (XLSX)
    encoding: str = ""  # CSV
    separator: str = ""  # CSV : « ; », « , » ou « tab »
    notes: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        """Tout le texte du fichier (recherche du n° de TVA, total d'unités annoncé…)."""
        return "\n".join(" ".join(c for c in row if c) for row in self.rows)

    def headers(self, index: int) -> list[str]:
        return [c.strip() for c in self.rows[index]] if 0 <= index < len(self.rows) else []


# ----------------------------- Sécurité et lecture -----------------------------
def extension(name: str) -> str:
    return str(name or "").rsplit(".", 1)[-1].lower() if "." in str(name or "") else ""


def check_upload(name: str, data: bytes) -> None:
    """Refuse un fichier dangereux ou hors limites (TabularError) ; ne lit pas son contenu métier."""
    ext = extension(name)
    if ext in ("xlsm", "xltm", "xlam"):
        raise TabularError("Fichier Excel avec macros (.xlsm) refusé : enregistrez-le en « Classeur Excel (.xlsx) ».")
    if ext == "xls":
        raise TabularError("Ancien format Excel (.xls) non lu : enregistrez-le en « Classeur Excel (.xlsx) » ou en CSV.")
    if ext not in ("csv", "xlsx"):
        raise TabularError(f"Type de fichier « .{ext} » non accepté : CSV ou XLSX seulement.")
    if len(data) > MAX_FILE_BYTES:
        raise TabularError(f"Fichier trop volumineux ({len(data) / 1e6:.1f} Mo) : {MAX_FILE_BYTES // 1_000_000} Mo au maximum.")
    if ext == "xlsx":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                infos = z.infolist()
                types = z.read("[Content_Types].xml").decode("utf-8", "ignore") if "[Content_Types].xml" in z.namelist() else ""
        except (zipfile.BadZipFile, KeyError, OSError) as exc:
            raise TabularError("Ce fichier .xlsx est illisible (fichier abîmé, ou pas un vrai classeur Excel).") from exc
        if any(i.filename.lower().endswith("vbaproject.bin") for i in infos) or "macroEnabled" in types:
            raise TabularError("Classeur avec macros refusé : enregistrez-le en « Classeur Excel (.xlsx) » sans macros.")
        if sum(i.file_size for i in infos) > MAX_UNZIPPED_BYTES:
            raise TabularError("Classeur trop volumineux une fois ouvert : refusé.")


def _cell_text(value) -> str:
    """Valeur de cellule -> texte : nombres sans « .0 » inutile, dates au format ISO."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "VRAI" if value else "FAUX"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else f"{value:.10f}".rstrip("0").rstrip(".")
    if isinstance(value, (datetime, date)):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    return str(value).strip()


def _trim(rows: list[list[str]]) -> list[list[str]]:
    """Colonnes vides de droite et lignes vides de la fin retirées ; limites de taille appliquées."""
    rows = [row[:MAX_COLUMNS] for row in rows[:MAX_ROWS]]
    width = max((max((i + 1 for i, c in enumerate(r) if c), default=0) for r in rows), default=0)
    rows = [(r + [""] * width)[:width] for r in rows]
    while rows and not any(rows[-1]):
        rows.pop()
    return rows


def _decode(data: bytes) -> tuple[str, str]:
    """Texte d'un CSV et son encodage : UTF-8 (avec ou sans BOM) si valide, sinon Windows cp1252."""
    try:
        return data.decode("utf-8-sig"), "utf-8-sig"
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace"), "cp1252"


def detect_separator(text: str) -> str:
    """Séparateur d'un CSV (« ; », « , » ou « tab ») : celui qui découpe le plus de lignes en un même nombre de champs."""
    sample = [ln for ln in text.splitlines() if ln.strip()][:50]
    best, best_score = ";", (0, 0)
    for key, char in SEPARATORS.items():
        counts = [len(r) for r in csv.reader(sample, delimiter=char)]
        common = max(set(counts), key=counts.count) if counts else 1
        score = (counts.count(common) if common > 1 else 0, common)
        if score > best_score:  # à égalité, le premier : « ; » (CSV français)
            best, best_score = key, score
    return best


def _read_csv(data: bytes, sep: str = "") -> Table:
    text, encoding = _decode(data)
    key = sep if sep in SEPARATORS else detect_separator(text)
    rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), delimiter=SEPARATORS[key])]
    table = Table(_trim(rows), encoding=encoding, separator=key)
    if "�" in text:
        table.notes.append("Caractères illisibles remplacés par « � » : vérifiez les accents.")
    return table


def sheet_names(data: bytes) -> list[str]:
    """Feuilles d'un classeur XLSX, dans l'ordre du classeur."""
    from openpyxl import load_workbook  # import tardif : inutile pour les PDF

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    try:
        return list(wb.sheetnames)
    finally:
        wb.close()


def _read_xlsx(data: bytes, sheet: str = "") -> Table:
    from openpyxl import load_workbook

    # data_only : valeurs enregistrées par Excel, jamais les formules ; ni macros ni liens externes
    wb = load_workbook(io.BytesIO(data), read_only=False, data_only=True, keep_vba=False, keep_links=False)
    try:
        names = list(wb.sheetnames)
        visible = [ws for ws in wb.worksheets if ws.sheet_state == "visible"] or list(wb.worksheets)
        if sheet and sheet in names:
            ws = wb[sheet]
        else:  # première feuille visible non vide
            ws = next((w for w in visible if w.max_row > 1 or w.max_column > 1 or w.cell(1, 1).value is not None), visible[0])
        values = {}
        for ranges in list(ws.merged_cells.ranges):
            top = ws.cell(ranges.min_row, ranges.min_col).value
            # fusion horizontale (titre, en-tête) : valeur recopiée ; verticale : seulement du texte (jamais une
            # quantité ou un prix recopié sur plusieurs lignes)
            if ranges.min_row == ranges.max_row or (top is not None and not isinstance(top, (int, float))):
                for r in range(ranges.min_row, ranges.max_row + 1):
                    for c in range(ranges.min_col, ranges.max_col + 1):
                        values[(r, c)] = top
        rows = []
        for r, row in enumerate(ws.iter_rows(max_row=min(ws.max_row, MAX_ROWS), max_col=min(ws.max_column, MAX_COLUMNS)), 1):
            rows.append([_cell_text(values.get((r, c), cell.value)) for c, cell in enumerate(row, 1)])
        table = Table(_trim(rows), sheet=ws.title, sheets=names)
        if sheet and sheet not in names:
            table.notes.append(f"Feuille « {sheet} » absente du classeur : « {ws.title} » a été lue.")
        return table
    finally:
        wb.close()


def read_table(name: str, data: bytes, sheet: str = "", sep: str = "") -> Table:
    """Fichier CSV ou XLSX -> Table. TabularError si le fichier est refusé ou illisible."""
    check_upload(name, data)
    try:
        table = _read_csv(data, sep) if extension(name) == "csv" else _read_xlsx(data, sheet)
    except TabularError:
        raise
    except Exception as exc:  # noqa: BLE001 - classeur abîmé, XML invalide… : message simple, jamais de plantage
        raise TabularError(f"Fichier illisible : {exc}") from exc
    if not table.rows:
        raise TabularError(f"La feuille « {table.sheet} » est vide." if table.sheet else "Le fichier ne contient aucune donnée.")
    return table


# ----------------------------- En-tête et colonnes -----------------------------
def _is_number(text: str) -> bool:
    return bool(text) and _NUMBER_TEXT_RE.match(text) is not None and parse_amount(text) is not None


def split_labels(field_name: str, label: str) -> list[str]:
    """En-têtes d'un champ du modèle : « Produit + Couleur » -> 2 colonnes pour les champs qui le permettent."""
    parts = str(label).split("+") if field_name in TABULAR_MULTI_FIELDS else [str(label)]
    return [p.strip() for p in parts if p.strip()]


def _wanted(mapping: dict[str, str]) -> list[str]:
    return [normalize_label(p) for f, label in mapping.items() for p in split_labels(f, label) if normalize_label(p)]


def looks_like_header(row: list[str], following: list[list[str]]) -> bool:
    """Ligne d'en-tête probable : au moins 3 libellés distincts, peu de nombres, et des nombres dans les lignes dessous."""
    filled = [c for c in row if c]
    if len(filled) < 3 or len({normalize_label(c) for c in filled}) < len(filled):
        return False
    texts = [c for c in filled if not _is_number(c) or SIZE_TOKEN_RE.match(c)]
    if len(texts) < 0.8 * len(filled):
        return False
    return any(sum(_is_number(c) for c in r) >= 2 for r in following[:3])


def find_header_row(rows: list[list[str]], mapping: Optional[dict[str, str]] = None, hint: int = 0) -> Optional[int]:
    """Index (0 = ligne 1) de la ligne d'en-tête.

    Avec un modèle : la première ligne qui contient tous ses en-têtes ; sinon la ligne `hint` (n° de ligne, 1 = première)
    si elle en contient au moins la moitié ; sinon None. Sans modèle : la première ligne qui ressemble à un en-tête.
    """
    limit = min(len(rows), HEADER_SEARCH_ROWS)
    if mapping:
        wanted = set(_wanted(mapping))
        found = lambda i: len(wanted & {normalize_label(c) for c in rows[i] if c})  # noqa: E731
        full = next((i for i in range(limit) if wanted and found(i) == len(wanted)), None)
        if full is not None:
            return full
        if hint and hint - 1 < len(rows) and wanted and found(hint - 1) * 2 >= len(wanted):
            return hint - 1
        return None
    if hint and hint - 1 < len(rows):
        return hint - 1
    return next((i for i in range(limit) if looks_like_header(rows[i], rows[i + 1 :])), None)


def column_index(headers: list[str]) -> dict[str, list[int]]:
    """En-tête normalisé -> n° des colonnes qui le portent."""
    out: dict[str, list[int]] = {}
    for i, h in enumerate(headers):
        if normalize_label(h):
            out.setdefault(normalize_label(h), []).append(i)
    return out


def field_columns(headers: list[str], mapping: dict[str, str]) -> tuple[dict[str, list[int]], list[str]]:
    """(champ -> n° de ses colonnes, en-têtes du modèle absents du fichier)."""
    index = column_index(headers)
    out: dict[str, list[int]] = {}
    missing: list[str] = []
    for fld, label in mapping.items():
        for part in split_labels(fld, label):
            cols = index.get(normalize_label(part))
            if cols:
                out.setdefault(fld, []).append(cols[0])
            else:
                missing.append(part)
    return out, missing


# ----------------------------- Signature des en-têtes -----------------------------
SIGNATURE_SAME, SIGNATURE_COMPATIBLE, SIGNATURE_DIFFERENT = "same", "compatible", "different"


def header_signature(headers: list[str]) -> frozenset[str]:
    """Ensemble des en-têtes normalisés (ordre, casse, accents et ponctuation ignorés)."""
    return frozenset(normalize_label(h) for h in headers if normalize_label(h))


def signature_level(model_headers: list[str], file_headers: list[str], mapping: dict[str, str]) -> tuple[str, list[str], list[str]]:
    """Ressemblance d'un fichier avec un modèle : (niveau, colonnes ajoutées, colonnes disparues).

    same : mêmes en-têtes ; compatible : tous les en-têtes utilisés par le modèle sont présents ; different : sinon.
    """
    file_sig = header_signature(file_headers)
    model_sig = header_signature(model_headers)
    labels = {normalize_label(h): h for h in [*model_headers, *file_headers]}
    added = sorted(labels[k] for k in file_sig - model_sig) if model_sig else []
    gone = sorted(labels[k] for k in model_sig - file_sig)
    if not set(_wanted(mapping)) <= file_sig:
        return SIGNATURE_DIFFERENT, added, gone
    if model_sig and model_sig == file_sig:
        return SIGNATURE_SAME, added, gone
    return SIGNATURE_COMPATIBLE, added, gone


# ----------------------------- Lignes -> articles -----------------------------
@dataclass
class TabularOptions:
    """Réglages d'un modèle tableur (formats.template_options) + options de lecture communes (ParseOptions)."""

    sheet: str = ""
    header_row: int = 0  # n° de ligne (1 = première) ; 0 = retrouvée par les libellés
    csv_sep: str = ""
    parse: ParseOptions = field(default_factory=ParseOptions)

    @classmethod
    def from_template(cls, template: Optional[dict]) -> "TabularOptions":
        t = template or {}
        row = str(t.get("header_row") or "").strip()
        return cls(str(t.get("sheet") or ""), int(row) if row.isdigit() else 0, str(t.get("csv_sep") or ""),
                   ParseOptions.from_template(t))


_SUBTOTAL_RE = re.compile(r"^(sous[- ]?total|total|subtotal|grand total|montant total)\b", re.I)


def _row_text(row: list[str]) -> str:
    return " | ".join(c for c in row if c)


def parse_rows(
    table: Table, mapping: dict[str, str], options: Optional[TabularOptions] = None, header: Optional[int] = None,
) -> tuple[list[LineItem], TableTrace]:
    """Lignes du tableau -> articles + trace (mêmes rôles que pour un PDF : affichée par le mode debug et l'assistant).

    `header` : index de la ligne d'en-tête (sinon retrouvée avec find_header_row).
    """
    opts = options or TabularOptions()
    popts = opts.parse
    trace = TableTrace()
    rows = table.rows
    if header is None:
        header = find_header_row(rows, mapping, opts.header_row)
    if header is None:
        trace.problem = "En-têtes du modèle introuvables dans ce fichier : " + ", ".join(
            p for f, label in mapping.items() for p in split_labels(f, label))
        return [], trace
    headers = table.headers(header)
    cols, missing = field_columns(headers, mapping)
    trace.columns = [Column(h or f"(colonne {i + 1})", float(i), float(i + 1),
                            field=next((f for f, idx in cols.items() if i in idx), None)) for i, h in enumerate(headers)]
    if missing:
        trace.problem = "Colonnes du modèle absentes de ce fichier : " + ", ".join(missing)
    for n in range(header):
        trace.lines.append(LineTrace(1, n + 1, _row_text(rows[n]), "hors tableau", "au-dessus de l'en-tête"))
    trace.lines.append(LineTrace(1, header + 1, _row_text(rows[header]), ROLE_HEADER, "ligne d'en-tête"))

    cell = lambda row, fld: " ".join(row[i] for i in cols.get(fld, [])[:1] if i < len(row)).strip()  # noqa: E731
    header_key = [normalize_label(h) for h in headers]
    items: list[LineItem] = []
    for n in range(header + 1, len(rows)):
        row = rows[n]
        text = _row_text(row)
        mark = lambda role, detail="": trace.lines.append(LineTrace(1, n + 1, text, role, detail))  # noqa: E731
        if not text:
            continue  # ligne vide : simplement sautée
        if [normalize_label(c) for c in row] == header_key:
            mark(ROLE_IGNORED, "en-tête répété")
            continue
        hit = contains_any(text, popts.ignore_lines)
        if hit:
            mark(ROLE_IGNORED, f"ligne ignorée par le modèle (« {hit} »)")
            continue
        sku = "-".join(row[i] for i in cols.get("sku", []) if i < len(row) and row[i])
        description = " ".join(row[i] for i in cols.get("description", []) if i < len(row) and row[i])
        first = next((c for c in row if c), "")
        if _SUBTOTAL_RE.match(first) or (not sku and any(FOOTER_RE.match(c) for c in row if c)):
            mark(ROLE_FOOTER, "ligne de total")
            continue

        item = LineItem(sku=sku, description=description)
        numbers: dict[str, Optional[float]] = {}
        for fld in NUMERIC_FIELDS:
            raw = cell(row, fld)
            if not raw:
                continue
            value = parse_amount(raw, popts.decimal)
            if value is None:
                item.warnings.append(f"Nombre illisible dans « {headers[cols[fld][0]]} » : {raw}")
                continue
            numbers[fld] = value
        pairs: list[tuple[str, int, list]] = []
        for i in cols.get("sizes", []):  # grille de tailles en colonnes : en-tête = taille, cellule = quantité
            q = parse_amount(row[i], popts.decimal) if i < len(row) and row[i] else None
            if q:
                pairs.append((headers[i], int(q), []))
                if q != int(q):
                    item.warnings.append(f"Quantité non entière : {row[i]} ({headers[i]})")
        if not pairs and not any(numbers.get(f) for f in NUMERIC_FIELDS):
            # ni quantité ni prix : commentaire (« POUR ELIOT »), titre de groupe… ; le texte reste visible dans la trace
            if description:
                mark(ROLE_COMMENT, description)  # le texte du commentaire, affiché à l'étape 2
            else:
                mark(ROLE_IGNORED, "ni quantité ni prix")
            continue
        if not sku and not description:
            mark(ROLE_IGNORED, "ni référence ni désignation")
            continue
        for fld, value in numbers.items():
            if fld == "qty":
                if value != int(value):
                    item.warnings.append(f"Quantité non entière : {cell(row, fld)}")
                item.qty = int(value)
            else:
                setattr(item, fld, value)
        if "size" in cols and not pairs:
            item.size = cell(row, "size")
        if "color" in cols:
            item.color = cell(row, "color")
        if "barcode" in cols:
            code = cell(row, "barcode").replace(" ", "")
            if BARCODE_RE.match(code):
                item.barcode = code
            elif code:
                item.warnings.append(f"Code-barres illisible : {code}")
        if popts.size_pattern and not pairs and not item.size:
            apply_size_pattern(item, popts.size_pattern)
        cells_row = {h or f"(colonne {i + 1})": (row[i] if i < len(row) else "") for i, h in enumerate(headers)}
        if pairs:
            cells_row["→ Tailles lues"] = ", ".join(f"{s} ×{q}" for s, q, _ in pairs)
        trace.cells.append(cells_row)
        check_amounts(item, bool(pairs))
        items.extend(size_variants(item, pairs))
        mark(ROLE_ITEM, f"{len(pairs)} taille(s)" if pairs else "")
    if not items and not trace.problem:
        trace.problem = "Aucune ligne article sous l'en-tête (lignes sans quantité ni prix)."
    return items, trace


def comments(trace: TableTrace) -> list[str]:
    """Textes des lignes de commentaire du fichier (affichés à l'étape 2, jamais dans le CSV)."""
    return [ln.detail for ln in trace.lines if ln.role == ROLE_COMMENT]


# ----------------------------- Champs devinés d'après les en-têtes -----------------------------
# (champ, libellés normalisés reconnus) : du plus précis au plus général ; une colonne et un champ ne servent qu'une fois.
# Proposition seulement (assistant, lecture automatique) : l'utilisateur garde toujours le dernier mot.
_GUESSES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("barcode", ("code gencod", "gencod", "ean", "ean13", "code barre", "code barres", "code ean", "upc", "gtin", "barcode")),
    ("public_price", ("prix public ttc", "prix public", "ppc", "ppc ttc", "pvc", "prix de vente conseille", "msrp", "rrp", "retail price")),
    ("unit_price_net", ("prix net", "pu net", "prix net ht", "net price", "prix unitaire net", "prix remise")),
    ("unit_price_gross", ("prix brut", "pu ht", "pu brut", "prix catalogue", "prix unitaire", "prix unitaire ht", "prix ht", "prix",
                          "unit price", "price", "tarif")),
    ("total", ("montant ligne", "montant ht", "montant", "total ligne", "total ht", "total", "amount", "line total")),
    ("qty", ("quantite livree", "qte livree", "qte liv", "quantity shipped", "qty shipped", "quantite", "qte", "qty", "quantity",
             "quantite commandee", "qte commandee")),
    ("sku", ("code produit", "code article", "reference", "ref", "ref article", "sku", "article", "style", "item", "code")),
    ("description", ("libelle produit", "libelle", "designation", "description", "produit", "nom", "nom du produit", "product")),
    ("size", ("taille", "size", "pointure")),
    ("color", ("couleur", "coloris", "color", "colour")),
)


def guess_mapping(headers: list[str], data_rows: list[list[str]] = ()) -> dict[str, str]:
    """Champs proposés d'après les libellés des en-têtes (« Prix net » -> PU Net…) ; colonnes de tailles « S M L XL »
    (en-têtes tailles avec des quantités dessous) -> grille « Tailles / Quantités »."""
    norm = [normalize_label(h) for h in headers]
    taken: set[int] = set()
    out: dict[str, str] = {}
    for fld, labels in _GUESSES:
        for label in labels:
            i = next((i for i, h in enumerate(norm) if h == label and i not in taken), None)
            if i is not None:
                out[fld], taken = headers[i], taken | {i}
                break
    sizes = [i for i, h in enumerate(headers) if i not in taken and h and SIZE_TOKEN_RE.match(h.strip())
             and any(i < len(r) and _is_number(r[i]) for r in data_rows[:20])]
    if len(sizes) >= 2:
        out["sizes"] = " + ".join(headers[i] for i in sizes)
        out.pop("size", None)
    return out
