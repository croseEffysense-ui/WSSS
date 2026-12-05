"""Contrôles de qualité d'un modèle de facture avant son enregistrement (assistant « Créer un nouveau modèle »).

Chaque contrôle compare ce que le modèle a lu à ce que la facture imprime : total HT, total d'unités, pages,
lignes oubliées, arithmétique des lignes, n° de TVA du fournisseur. Statut : ✅ ok, ⚠️ avertissement ou ⚠️ grave
(la lecture est sans doute fausse : conseils pour l'améliorer). Aucun contrôle n'empêche l'enregistrement, sauf les
prérequis techniques (PREREQUISITE_KEYS). Les seuils sont des constantes nommées ci-dessous.
Module sans Streamlit : testable isolément.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

from .analysis import NON_PRODUCT_RE, Analysis
from .formats import normalize_label, supplier_in_text
from .identifiers import is_own, squash
from .models import LineItem
from .normalizer import unknown_colors
from .table_parser import BARCODE_RE, ROLE_FOOTER, ROLE_IGNORED, ROLE_ITEM, ROLE_OUTSIDE, parse_amount

STATUS_OK, STATUS_WARNING, STATUS_SERIOUS = "ok", "warning", "serious"
STATUS_ICONS = {STATUS_OK: "✅", STATUS_WARNING: "⚠️", STATUS_SERIOUS: "⚠️"}  # deux niveaux à l'écran : ok / attention
# Prérequis techniques de l'enregistrement : nom vide, ou nom d'un fournisseur existant sans « nouvelle version » /
# « correction » (le modèle irait sur la carte d'un autre fournisseur). Les autres contrôles informent seulement.
PREREQUISITE_KEYS = ("name",)

MIN_CLEAN_RATIO = 0.95  # part minimale de lignes sans alerte
MIN_ARITHMETIC_RATIO = 0.95  # part minimale de lignes où Qté × PU Net ≈ Total
TOTAL_ABS_TOL, TOTAL_REL_TOL = 0.05, 0.001  # total des lignes vs total imprimé : max(0,05 € ; 0,1 %)
LINE_ABS_TOL, LINE_REL_TOL = 0.05, 0.005  # Qté × PU Net vs Total d'une ligne : max(0,05 € ; 0,5 %)
MIN_DESCRIPTION_CHARS = 4
MAX_TOTAL_LABEL_CHARS = 40  # au-delà, c'est une phrase et non le libellé d'un total
# alertes sur des données imprimées ambiguës (pas des erreurs de lecture du modèle) : avertissement seulement
PRINTED_DATA_WARNINGS = ("Taille ambiguë",)
MAX_ARTICLE_WORDS = 20  # une ligne de tableau est courte ; au-delà, c'est du texte (conditions générales)

# Libellés de totaux imprimés (« Montant total HT », « Total EUR: », « Subtotal (EUR): ») ; pas les totaux d'unités
TOTAL_LABEL_RE = re.compile(
    r"(sous[- ]?total|subtotal|net amount|invoice total|amount due|net [àa] payer|total|montant)", re.I
)
_UNITS_LABEL_RE = re.compile(r"\b(units?|unit[ée]s|pi[eè]ces|articles|qty|quantit[ée]s?|qt[ée]s?|pairs|paires|produits)\b", re.I)
_TTC_RE = re.compile(r"\bttc\b|\bincl|including|invoice total|total facture|[àa] payer|amount due", re.I)
_TAX_RE = re.compile(r"\b(tva|vat|tax(es)?)\b", re.I)
_HT_RE = re.compile(r"\bht\b|hors tax|\bexcl|\bnet\b|subtotal|sous[- ]?total|goods", re.I)
_SKU_LIKE_RE = re.compile(r"^(?=.*[A-Za-z])(?=.*\d)[A-Za-z0-9][A-Za-z0-9._/\-]{3,}$")
# coordonnées bancaires ou de contact en début de ligne : jamais un article
_CONTACT_RE = re.compile(
    r"^\s*(iban|bic|swift|rib|t[ée]l(?:[ée]phone)?|phone|fax|mobile|siret|siren|tva|vat|tax number|e-?mail|account|bank)\b", re.I
)
_DIGIT_GROUPS_RE = re.compile(r"(?<!\S)\d{3,4}(?:\s+\d{3,4}){3,}(?!\S)")  # « 1680 7004 1738 0783 » : IBAN, RIB
_FEE_CODE_RE =re.compile(r"^[A-Z0-9]{2,6}\s+(?=[^\W\d])")  # code court devant un libellé de frais : « SHP Shipment »

KIND_HT, KIND_TTC, KIND_TAX, KIND_OTHER = "HT", "TTC", "TVA", "autre"


@dataclass(frozen=True)
class PrintedTotal:
    label: str  # « Montant total HT »
    value: float
    kind: str  # KIND_HT | KIND_TTC | KIND_TAX | KIND_OTHER
    line: str  # ligne complète du PDF


@dataclass(frozen=True)
class Fee:
    label: str
    amount: float
    page: int = 0


# Conseils proposés par l'assistant pour améliorer la lecture d'un contrôle grave (voir resolution_actions)
ACTION_NOT_ARTICLE = "not_article"  # marquer une ligne « pas un article » (ajoutée aux lignes ignorées du modèle)
ACTION_UNITS = "fix_units"  # corriger le total d'unités annoncé lu sur la facture
ACTION_TOTAL = "fix_total"  # choisir ou saisir le total HT imprimé
ACTION_TABLE = "check_table"  # revoir les colonnes (écran 3)
ACTION_HEADER = "change_header"  # choisir un autre en-tête de tableau (écran 3)
ACTION_SUPPLIER = "fix_supplier"  # revoir le n° de TVA (écran 2)
ACTION_NAME = "fix_name"  # changer le nom, ou choisir nouvelle version / correction (écrans 2 et 6)


@dataclass(frozen=True)
class Check:
    key: str
    label: str
    status: str
    detail: str = ""

    @property
    def icon(self) -> str:
        return STATUS_ICONS[self.status]

    @property
    def actions(self) -> tuple[str, ...]:
        """Conseils à proposer pour améliorer la lecture (vide si le contrôle n'est pas grave)."""
        return resolution_actions(self) if self.status == STATUS_SERIOUS else ()


@dataclass
class QualityReport:
    checks: list[Check] = field(default_factory=list)

    @property
    def serious(self) -> list[Check]:
        return [c for c in self.checks if c.status == STATUS_SERIOUS]

    @property
    def warnings(self) -> list[Check]:
        return [c for c in self.checks if c.status == STATUS_WARNING]

    @property
    def prerequisites(self) -> list[Check]:
        """Prérequis techniques manquants : seuls à empêcher l'enregistrement."""
        return [c for c in self.serious if c.key in PREREQUISITE_KEYS]

    @property
    def can_save(self) -> bool:
        """Enregistrement possible : prérequis techniques remplis, même si la lecture est approximative."""
        return not self.prerequisites

    @property
    def reads_well(self) -> bool:
        """Aucun contrôle grave : le modèle lit correctement la facture."""
        return not self.serious

    def get(self, key: str) -> Optional[Check]:
        return next((c for c in self.checks if c.key == key), None)

    def text(self) -> str:
        """Rapport lisible (pour le dossier de diagnostic et les tests)."""
        return "\n".join(f"{c.icon} {c.label}" + (f" — {c.detail}" if c.detail else "") for c in self.checks)


# ----------------------------- Totaux imprimés et frais -----------------------------
def _kind(label: str) -> str:
    if _TTC_RE.search(label):
        return KIND_TTC
    if _TAX_RE.search(label) and not _HT_RE.search(label):
        return KIND_TAX
    if _HT_RE.search(label):
        return KIND_HT
    return KIND_OTHER


def _last_amounts(segment: str) -> list[float]:
    """Montant(s) en fin de morceau de ligne : le dernier nombre. « 13 430,34 » est ambigu (13 unités puis 430,34, ou
    13 430,34 avec une espace des milliers) : les deux valeurs sont proposées, la comparaison au total calculé tranche."""
    tokens = [t for t in segment.split() if parse_amount(t) is not None and re.search(r"\d", t)]
    if not tokens:
        return []
    values = [parse_amount(tokens[-1])]
    if len(tokens) >= 2 and re.fullmatch(r"\d{1,3}", tokens[-2]) and re.fullmatch(r"\d{3}(?:[.,]\d{1,2})?€?", tokens[-1]):
        joined = parse_amount(f"{tokens[-2]} {tokens[-1]}")
        if joined is not None:
            values.append(joined)
    return values


def printed_totals(text: str) -> list[PrintedTotal]:
    """Totaux imprimés sur la facture (candidats pour le « total HT » du contrôle), dans l'ordre du document."""
    out: list[PrintedTotal] = []
    seen: set[tuple[str, float]] = set()
    for line in str(text or "").splitlines():
        starts = [m.start() for m in TOTAL_LABEL_RE.finditer(line)]
        # un libellé par morceau : « Remaining balance: €2,838.00 Subtotal (EUR): €2,838.00 »
        for n, start in enumerate(starts):
            if n and start - starts[n - 1] < 12 and not re.search(r"\d", line[starts[n - 1]:start]):
                continue  # « Montant total HT » : un seul libellé
            end = next((s for s in starts[n + 1:] if re.search(r"\d", line[start:s])), len(line))
            segment = line[start:end]
            first_digit = re.search(r"[-€$£]?\d", segment)
            if not first_digit:
                continue
            label = re.sub(r"\s+", " ", segment[: first_digit.start()]).strip(" :")
            # pas de libellé, total d'unités, ou phrase (conditions générales : « montants quelconques dus… »)
            if not label or _UNITS_LABEL_RE.search(label) or len(label) > MAX_TOTAL_LABEL_CHARS:
                continue
            # le montant est le dernier nombre du morceau (« Total No. cmmde.: 0120301404 30 1.050,30 »)
            for value in _last_amounts(segment[first_digit.start():]):
                if (label, value) not in seen:
                    seen.add((label, value))
                    out.append(PrintedTotal(label, value, _kind(label), re.sub(r"\s+", " ", line).strip()))
    return out


def amounts_close(a: float, b: float, abs_tol: float, rel_tol: float) -> bool:
    return abs(a - b) <= max(abs_tol, rel_tol * abs(b))


def best_total(totals: list[PrintedTotal], expected: float) -> Optional[PrintedTotal]:
    """Total imprimé qui correspond au total calculé (HT de préférence, puis le dernier imprimé) ; None si aucun."""
    matching = [t for t in totals if amounts_close(expected, t.value, TOTAL_ABS_TOL, TOTAL_REL_TOL)]
    order = {KIND_HT: 0, KIND_OTHER: 1, KIND_TTC: 2, KIND_TAX: 3}
    if not matching:
        return None
    best_kind = min(order[t.kind] for t in matching)
    return [t for t in matching if order[t.kind] == best_kind][-1]  # « Montant total HT » après « Sous-total »


def total_for_label(totals: list[PrintedTotal], label: str) -> Optional[PrintedTotal]:
    """Total imprimé dont le libellé est celui du modèle (`total_label`, ex. « Montant total HT ») : le dernier trouvé."""
    target = normalize_label(label)
    if not target:
        return None
    exact = [t for t in totals if normalize_label(t.label) == target]
    return (exact or [t for t in totals if target in normalize_label(t.label)] or [None])[-1]


def units_for_label(text: str, label: str) -> Optional[int]:
    """Total d'unités imprimé après le libellé du modèle (`units_label`, ex. « Nombre de paires ») ; None si absent."""
    words = str(label or "").strip().rstrip(":").split()
    if not words:
        return None
    pattern = re.compile(r"\s+".join(map(re.escape, words)) + r"\s*:?\s*(\d{1,6})(?![\d.,])", re.I)
    found = pattern.findall(str(text or ""))
    return int(found[-1]) if found else None


def line_total(item: LineItem) -> Optional[float]:
    """Total d'une ligne : imprimé, sinon Qté × PU Net ; None si impossible."""
    if item.total is not None:
        return item.total
    if item.unit_price_net is not None and item.qty:
        return round(item.qty * item.unit_price_net, 2)
    return None


def fee_label(text: str) -> Optional[str]:
    """Libellé de frais d'une ligne du tableau, ou None : « Delivery Charge Non UK… », « Shipment », et aussi précédé
    d'un code court et suivi des montants : « SHP Shipment 1 125.00 125.00 » -> « Shipment »."""
    text = str(text or "").strip()
    if NON_PRODUCT_RE.match(text):
        return text
    words: list[str] = []
    for t in _FEE_CODE_RE.sub("", text, count=1).split():
        if parse_amount(t) is not None:
            break
        words.append(t)
    label = " ".join(words)
    return label if label and NON_PRODUCT_RE.match(label) else None


def fees(analysis: Analysis) -> list[Fee]:
    """Frais de la facture, exclus du CSV mais comptés dans le total imprimé : lignes de frais retirées
    (« Delivery Charge… ») et lignes ignorées du tableau dont le libellé est un frais (« Shipment » puis « 1 120.00 120.00 »,
    ou « SHP Shipment 1 125.00 125.00 »)."""
    out = [Fee(i.description, line_total(i) or 0.0) for i in analysis.fees]
    trace = analysis.table_trace
    lines = trace.lines if trace else []
    for n, lt in enumerate(lines):
        if lt.role != ROLE_IGNORED or not fee_label(lt.text):
            continue
        # montant sur la même ligne, sinon sur les lignes ignorées qui suivent (même page, 2 au plus)
        for nxt in [lt, *lines[n + 1 : n + 3]]:
            if nxt is not lt and (nxt.page != lt.page or nxt.role != ROLE_IGNORED):
                break
            amounts = [v for v in (parse_amount(t) for t in nxt.text.split()) if v is not None]
            if amounts:
                out.append(Fee(fee_label(lt.text) or lt.text.strip(), amounts[-1], lt.page))  # « SHP Shipment 1… » -> « Shipment »
                break
    return out


def table_end(lines: list) -> int:
    """Index (exclu) de la fin du tableau dans la trace : le 1er pied de tableau après le dernier article, sinon la
    dernière ligne de frais après le dernier article (« SHP Shipment… »), sinon toute la trace."""
    last_item = max((n for n, lt in enumerate(lines) if lt.role == ROLE_ITEM), default=-1)
    if last_item < 0:
        return len(lines)
    footer = next((n for n in range(last_item + 1, len(lines)) if lines[n].role == ROLE_FOOTER), None)
    if footer is not None:
        return footer
    fee = max((n for n in range(last_item + 1, len(lines)) if lines[n].role == ROLE_IGNORED and fee_label(lines[n].text)),
              default=None)
    return fee + 1 if fee is not None else len(lines)


# ----------------------------- Contrôles -----------------------------
_ACTIONS: dict[str, tuple[str, ...]] = {
    "items": (ACTION_HEADER, ACTION_TABLE),
    "total": (ACTION_TOTAL, ACTION_NOT_ARTICLE, ACTION_TABLE),
    "units": (ACTION_UNITS, ACTION_NOT_ARTICLE, ACTION_TABLE),
    "qty": (ACTION_NOT_ARTICLE, ACTION_TABLE),
    "clean": (ACTION_NOT_ARTICLE, ACTION_TABLE),
    "arithmetic": (ACTION_NOT_ARTICLE, ACTION_TABLE),
    "pages": (ACTION_HEADER,),
    "orphans": (ACTION_NOT_ARTICLE, ACTION_TABLE),
    "descriptions": (ACTION_TABLE,),
    "vat": (ACTION_SUPPLIER,),
    "name": (ACTION_NAME,),
}


def resolution_actions(check: Check) -> tuple[str, ...]:
    """Ce que l'utilisateur peut faire pour améliorer un contrôle grave (jamais obligatoire)."""
    return _ACTIONS.get(check.key, (ACTION_TABLE,))


def orphan_lines(a: Analysis) -> list:
    """Lignes ignorées du tableau qui ressemblent à des articles (avant la fin du tableau, hors frais et informations)."""
    lines = a.table_trace.lines if a.table_trace else []
    return [lt for lt in lines[:table_end(lines)] if lt.role == ROLE_IGNORED and not lt.detail.startswith("ligne d'information")
            and _article_like(lt.text) and not fee_label(lt.text)]


def not_article_label(text: str, article_texts: Iterable[str] = ()) -> str:
    """Texte à ajouter aux lignes ignorées du modèle pour écarter cette ligne (« Ce n'est pas un article »).

    Les mots sans chiffres (« IBAN: », « Remise fidélité ») valent pour les factures suivantes, s'ils font au moins
    4 lettres et ne figurent dans aucune ligne article (sinon de vrais articles seraient écartés) ; à défaut, la ligne entière."""
    words = " ".join(t for t in str(text).split() if not re.search(r"\d", t)).strip()
    key = normalize_label(words)
    hay = [f" {normalize_label(t)} " for t in article_texts]
    if len(key.replace(" ", "")) >= 4 and not any(f" {key} " in h for h in hay):
        return words
    return str(text).strip()


# Contrôles graves qui trahissent une mauvaise lecture par le modèle (écran d'analyse) ; hors total HT (à confirmer
# dans l'assistant), n° de TVA et nom (propres à l'enregistrement)
READING_KEYS = ("units", "orphans", "pages", "clean", "arithmetic", "qty", "descriptions")


def reading_doubts(analysis: Analysis, template: Optional[dict] = None) -> list[Check]:
    """Contrôles graves d'une facture lue avec un modèle enregistré : le modèle la lit sans doute mal (informe seulement).

    L'ancienne option forced_checks (forçage supprimé) est ignorée : les doutes sont signalés comme pour tout modèle.
    """
    template = template or {}
    report = quality_report(analysis, units_label=str(template.get("units_label") or ""))
    return [c for c in report.serious if c.key in READING_KEYS]


def _ratio(n: int, total: int) -> str:
    return f"{n}/{total} ({100 * n / total:.0f} %)" if total else "0/0"


def _article_like(text: str) -> bool:
    """Ligne qui ressemble à un article : courte, un code avec lettres et chiffres (pas un code-barres) et au moins un montant.
    Jamais une ligne de coordonnées (« IBAN: FR76 1680 7004… », « Phone: … ») ni une suite de groupes de chiffres (IBAN, RIB)."""
    tokens = text.split()
    if len(tokens) > MAX_ARTICLE_WORDS or _CONTACT_RE.match(text) or _DIGIT_GROUPS_RE.search(text):
        return False
    has_sku = any(_SKU_LIKE_RE.match(t) and not BARCODE_RE.match(t) and parse_amount(t) is None for t in tokens)
    return has_sku and any(parse_amount(t) is not None for t in tokens)


def _table_checks(a: Analysis, printed_total: Optional[float], units_label: str = "",
                  declared_units: Optional[int] = None) -> list[Check]:
    items, checks = a.items, []
    n = len(items)
    checks.append(Check("items", "Articles lus", STATUS_OK if n else STATUS_SERIOUS, f"{n} ligne(s)" if n else "aucun article lu"))
    if not n:
        return checks

    # total des lignes (+ frais) = total HT imprimé
    fee_list = fees(a)
    totals = [line_total(i) for i in items]
    missing = sum(1 for t in totals if t is None)
    computed = round(sum(t for t in totals if t is not None) + sum(f.amount for f in fee_list), 2)
    fee_txt = f" (dont {sum(f.amount for f in fee_list):.2f} € de frais)" if fee_list else ""
    if printed_total is None:
        checks.append(Check("total", "Total HT", STATUS_WARNING, f"contrôle impossible : aucun total imprimé choisi ; lignes = {computed:.2f} €{fee_txt}"))
    elif missing:
        checks.append(Check("total", "Total HT", STATUS_SERIOUS, f"{missing} ligne(s) sans total ni prix : impossible de comparer au total imprimé"))
    else:
        ok = amounts_close(computed, printed_total, TOTAL_ABS_TOL, TOTAL_REL_TOL)
        checks.append(Check(
            "total", "Total HT", STATUS_OK if ok else STATUS_SERIOUS,
            f"lignes = {computed:.2f} €{fee_txt}, facture = {printed_total:.2f} €" + ("" if ok else f" (écart {computed - printed_total:+.2f} €)"),
        ))

    # unités lues = unités annoncées
    # libellé du modèle s'il est renseigné (« Nombre de paires »), sinon les libellés courants (« Total units »…)
    units, declared = sum(i.qty for i in items), units_for_label(a.text, units_label) if units_label else a.declared_units
    read = declared
    if declared_units is not None:  # corrigé à la main dans l'assistant : le total lu sur la facture était faux
        declared = declared_units
    if declared is None:
        checks.append(Check("units", "Unités", STATUS_WARNING, f"{units} lues ; total d'unités non imprimé : non vérifiable"))
    else:
        fixed = f" (corrigé à la main : la lecture de la facture donnait {read if read is not None else 'aucun total'})"             if declared_units is not None and read != declared_units else ""
        checks.append(Check("units", "Unités", STATUS_OK if units == declared else STATUS_SERIOUS,
                            f"{units} lues, {declared} annoncées{fixed}"))

    # lignes de regroupement (sous-totaux d'un modèle) : ignorées, leurs sommes servent de contrôle supplémentaire
    groups = a.table_trace.groups if a.table_trace else []
    if groups:
        g_units = sum(g["qty"] for g in groups)
        g_total = sum(g["total"] for g in groups if g["total"] is not None)
        checks.append(Check("groups", "Lignes de regroupement", STATUS_OK,
                            f"{len(groups)} sous-total(aux) ignoré(s) (pas des articles), sommes vérifiées : {g_units} u."
                            + (f", {g_total:.2f} €" if any(g['total'] is not None for g in groups) else "")))

    # quantités entières et positives
    bad_qty = [i.sku for i in items if i.qty <= 0 or any(w.startswith("Quantité non entière") for w in i.warnings)]
    checks.append(Check("qty", "Quantités", STATUS_SERIOUS if bad_qty else STATUS_OK,
                        f"nulle ou non entière : {', '.join(bad_qty[:5])}" if bad_qty else "toutes entières et positives"))

    # lignes sans alerte (une alerte sur ce qui est IMPRIMÉ, ex. taille ambiguë, n'est pas une erreur de lecture du modèle)
    reading = lambda i: [w for w in i.warnings if not w.startswith(PRINTED_DATA_WARNINGS)]  # noqa: E731
    clean = sum(1 for i in items if not reading(i))
    status = STATUS_OK if clean == n else STATUS_WARNING if clean >= MIN_CLEAN_RATIO * n else STATUS_SERIOUS
    checks.append(Check("clean", "Lignes sans alerte", status, _ratio(clean, n)))
    printed = [i.sku for i in items if len(reading(i)) < len(i.warnings)]
    if printed:
        checks.append(Check("printed", "Données à vérifier sur la facture", STATUS_WARNING,
                            f"{len(printed)} ligne(s), ex. taille ambiguë : {', '.join(dict.fromkeys(printed[:5]))}"))

    # Qté × PU Net ≈ Total
    full = [i for i in items if i.qty and i.unit_price_net is not None and i.total is not None]
    good = sum(1 for i in full if amounts_close(i.qty * i.unit_price_net, i.total, LINE_ABS_TOL, LINE_REL_TOL))
    if full:
        status = STATUS_OK if good == len(full) else STATUS_WARNING if good >= MIN_ARITHMETIC_RATIO * len(full) else STATUS_SERIOUS
        checks.append(Check("arithmetic", "Qté × PU Net = Total", status, _ratio(good, len(full))))
    else:
        checks.append(Check("arithmetic", "Qté × PU Net = Total", STATUS_WARNING, "non vérifiable (prix ou total absents)"))

    # pages et lignes oubliées
    trace = a.table_trace
    lines = trace.lines if trace else []
    item_pages = sorted({lt.page for lt in lines if lt.role == ROLE_ITEM})
    if item_pages:
        missed = [p for p in range(item_pages[0], item_pages[-1] + 1) if p not in item_pages
                  and any(_article_like(lt.text) for lt in lines if lt.page == p and lt.role in (ROLE_IGNORED, ROLE_OUTSIDE))]
        after = [p for p in range(item_pages[-1] + 1, len(a.pages) + 1)
                 if sum(1 for lt in lines if lt.page == p and _article_like(lt.text)) >= 3]
        status = STATUS_SERIOUS if missed else STATUS_WARNING if after else STATUS_OK
        detail = f"articles lus sur {len(item_pages)} page(s) sur {len(a.pages)}"
        if missed:
            detail += f" ; page(s) {', '.join(map(str, missed))} : tableau non lu"
        elif after:
            detail += f" ; page(s) {', '.join(map(str, after))} après le tableau : lignes qui ressemblent à des articles"
        checks.append(Check("pages", "Pages lues", status, detail))
    orphans = orphan_lines(a)  # après la fin du tableau (pied, sinon dernière ligne de frais) : jamais des lignes oubliées
    checks.append(Check(
        "orphans", "Lignes oubliées dans le tableau", STATUS_SERIOUS if orphans else STATUS_OK,
        "; ".join(f"p{lt.page} « {lt.text[:60]} »" for lt in orphans[:5]) if orphans else "aucune",
    ))

    # avertissements de confort
    short = [i.sku for i in items if len((i.description or "").strip()) < MIN_DESCRIPTION_CHARS]
    if short and len(short) == n:  # aucune désignation lue : la colonne « Nom du produit » manque (jamais un modèle faux en silence)
        checks.append(Check("descriptions", "Désignations", STATUS_SERIOUS,
                            "aucun nom de produit lu : indiquez la colonne « Nom du produit » à l'écran 3"))
    elif short:
        checks.append(Check("descriptions", "Désignations", STATUS_WARNING, f"vides ou très courtes : {', '.join(dict.fromkeys(short[:5]))}"))
    split = {i.sku for i in items if any(w.startswith("Somme des tailles") for w in i.warnings)}
    if split:
        checks.append(Check("sizes", "Tailles", STATUS_WARNING, f"somme des tailles ≠ Qté : {', '.join(sorted(split)[:5])}"))
    if all(i.public_price is None for i in items):
        checks.append(Check("public_price", "Prix de vente", STATUS_WARNING, "aucun prix public sur la facture : prix de vente vide dans le CSV"))
    return checks


def _column_checks(items: list[LineItem], mapping: Optional[dict[str, str]], colors: Optional[list[str]]) -> list[Check]:
    """Colonnes « Taille (une par ligne) » et « Couleur » choisies dans le modèle : valeurs lues sur chaque article ?
    Rien sans ces colonnes (les rapports des modèles existants restent identiques)."""
    checks: list[Check] = []
    for fld, label, what, fallback in (("size", "Colonne Taille", "taille", "la taille est alors cherchée dans le nom"),
                                       ("color", "Colonne Couleur", "couleur", "la couleur est alors cherchée dans le nom")):
        header = str((mapping or {}).get(fld) or "").strip()
        if not header or not items:
            continue
        values = [getattr(i, fld).strip() for i in items]
        read = list(dict.fromkeys(v for v in values if v))
        empty = [i.sku for i, v in zip(items, values) if not v]
        examples = ", ".join(read[:6]) + ("…" if len(read) > 6 else "")
        if not read:
            checks.append(Check(f"{fld}_column", label, STATUS_WARNING,
                                f"aucune {what} lue dans la colonne « {header} » : vérifiez votre choix à l'écran 3"))
        elif empty:
            checks.append(Check(f"{fld}_column", label, STATUS_WARNING,
                                f"lues : {examples} ; vide sur {len(empty)} ligne(s) ({', '.join(dict.fromkeys(empty[:5]))}) : {fallback}"))
        else:
            checks.append(Check(f"{fld}_column", label, STATUS_OK, f"{len(read)} différente(s) : {examples}"))
        if fld == "color" and colors is not None and read:
            unknown = unknown_colors(read, colors)
            if unknown:
                checks.append(Check("color_unknown", "Couleurs hors liste", STATUS_WARNING,
                                    f"{', '.join(unknown[:8])} : acceptées telles quelles dans les titres ; ajoutez-les aux couleurs "
                                    "(Paramètres Shopify → Données métier → « ✂️ Mots du titre »), comme nouvelle couleur ou comme "
                                    "variante d'une couleur existante (ex. « GRY » sur la ligne Grey), pour les reconnaître aussi "
                                    "dans les désignations"))
    return checks


MIN_DOUBT_VALUES = 3  # valeurs lues minimum pour juger une colonne Référence / Couleur


def column_doubts(cells: list[dict[str, str]], mapping: Optional[dict[str, str]],
                  colors: Optional[list[str]] = None) -> dict[str, str]:
    """Colonnes Référence et Couleur du modèle qui semblent avaler le début de la colonne voisine : {en-tête: raison}.

    `cells` = textes lus colonne par colonne sur chaque ligne article (TableTrace.cells). Signaux :
    - quelques lignes à plusieurs mots alors que la plupart n'en ont qu'un ;
    - le 1er mot se répète d'une ligne à l'autre (« UWG », « VZIJ ») mais la suite change à chaque fois ;
    - Couleur seulement (`colors` = écritures connues) : valeurs toutes différentes et aucune reconnue.
    Vide si rien d'anormal (ou sans modèle)."""
    out: dict[str, str] = {}
    for fld in ("sku", "color"):
        for label in [p.strip() for p in str((mapping or {}).get(fld) or "").split("+") if p.strip()]:
            key = next((k for r in cells for k in r if normalize_label(k) == normalize_label(label)), label)
            values = [v for r in cells if (v := str(r.get(key, "")).strip())]
            if len(values) < MIN_DOUBT_VALUES:
                continue
            multi = [v for v in values if len(v.split()) > 1]
            firsts = {v.split()[0] for v in values}
            if multi and len(values) - len(multi) >= len(multi):
                out[label] = (f"plusieurs mots sur {len(multi)} ligne(s) (« {multi[0]} ») alors que les autres n'en ont qu'un")
            elif multi and len(firsts) < len(values) and len(set(values)) > len(firsts):
                repeated = sorted({v.split()[0] for v in values if sum(x.split()[0] == v.split()[0] for x in values) > 1})
                out[label] = (f"le 1er mot se répète ({', '.join(repeated[:4])}) mais la suite change à chaque ligne "
                              f"(« {multi[0]} »)")
            elif fld == "color" and colors is not None and len(set(values)) == len(values) \
                    and len(unknown_colors(values, colors)) == len(values):
                out[label] = f"valeurs toutes différentes et aucune reconnue (« {values[0]} », « {values[1]} »…)"
    return out


def _overflow_checks(a: Analysis, mapping: Optional[dict[str, str]], colors: Optional[list[str]]) -> list[Check]:
    """Avertissement par colonne Référence / Couleur suspecte (column_doubts) ; rien si tout va bien."""
    trace = a.table_trace
    doubts = column_doubts(trace.cells if trace else [], mapping, colors)
    return [Check(f"column_overflow-{label}", f"Découpage de la colonne « {label} »", STATUS_WARNING,
                  f"{reason} : elle avale sans doute le début de la colonne voisine. À l'écran 3, vérifiez les exemples "
                  "lus et cochez « Un seul mot » si cette colonne ne contient qu'un code par ligne")
            for label, reason in doubts.items()]


def _others(templates: dict[str, dict], name: str, replacing: bool) -> dict[str, dict]:
    """Modèles des autres fournisseurs : en remplacement ou nouvelle version, les versions du même fournisseur ne sont
    pas des conflits (même nom, même n° de TVA)."""
    return {n: t for n, t in templates.items()
            if not (replacing and str(t.get("supplier", n)).strip().lower() == name.strip().lower())}


def _vat_clash(match: str, others: dict[str, dict]) -> Optional[str]:
    """Nom du modèle d'un autre fournisseur qui utilise déjà ce n° de TVA ; None sinon."""
    return next((n for n, t in others.items() if t.get("match") and squash(t["match"]) == squash(match)), None)


def saved_match(match: str, *, name: str = "", own: Iterable[str] = (), templates: Optional[dict[str, dict]] = None,
                replacing: bool = False) -> str:
    """N° de TVA à enregistrer dans le modèle : vide s'il est celui de Wall Street ou d'un autre fournisseur (il fausserait
    la détection automatique de toutes les factures, ou de celles de l'autre fournisseur) ; sinon tel quel."""
    match = match.strip()
    if not match or is_own(match, list(own)) or _vat_clash(match, _others(templates or {}, name, replacing)):
        return ""
    return match


def _signature_check(headers: list[str], others: dict[str, dict]) -> Check:
    """Colonnes du fichier tableur : signature enregistrée ; alerte si un autre modèle a exactement les mêmes."""
    sig = {normalize_label(h) for h in headers if normalize_label(h)}
    if not sig:
        return Check("signature", "Colonnes du fichier", STATUS_SERIOUS, "aucun en-tête de colonne lu")
    twin = next((n for n, t in others.items() if t.get("headers") and {normalize_label(h) for h in t["headers"]} == sig), None)
    if twin:
        return Check("signature", "Colonnes du fichier", STATUS_WARNING,
                     f"mêmes colonnes que le modèle {twin} : sans n° de TVA, la détection automatique ne pourra pas les "
                     "distinguer (elle retiendra celui qui lit le mieux)")
    return Check("signature", "Colonnes du fichier", STATUS_OK,
                 f"{len(sig)} colonnes enregistrées : les fichiers de ce fournisseur seront reconnus par leurs en-têtes")


def _supplier_checks(a: Analysis, match: str, name: str, own: Iterable[str], templates: dict[str, dict], replacing: bool,
                     headers: Optional[list[str]] = None) -> list[Check]:
    checks: list[Check] = []
    others = _others(templates, name, replacing)
    match = match.strip()
    doc = "ce fichier" if headers is not None else "ce PDF"  # fichier tableur, ou PDF (textes inchangés)
    if headers is not None:  # fichier tableur : le fournisseur est reconnu par les en-têtes de ses colonnes
        checks.append(_signature_check(headers, others))
    if not match:
        if headers is None:  # fichier tableur : n° de TVA facultatif, la signature des colonnes suffit
            checks.append(Check("vat", "N° de TVA du fournisseur", STATUS_WARNING,
                                "aucun : l'application ne pourra pas vérifier qu'un PDF vient bien de ce fournisseur"))
    elif is_own(match, own):
        checks.append(Check("vat", "N° de TVA du fournisseur", STATUS_SERIOUS,
                            f"« {match} » : numéro de TVA Wall Street retrouvé, ce n'est pas celui du fournisseur "
                            "(il ne sera pas enregistré)"))
    elif not supplier_in_text(match, a.text):
        checks.append(Check("vat", "N° de TVA du fournisseur", STATUS_SERIOUS, f"« {match} » ne figure pas dans {doc}"))
    else:
        clash = _vat_clash(match, others)
        checks.append(Check("vat", "N° de TVA du fournisseur", STATUS_SERIOUS if clash else STATUS_OK,
                            f"« {match} » déjà utilisé par le modèle {clash} (il ne sera pas enregistré)" if clash
                            else f"« {match} » trouvé dans " + ("le fichier" if headers is not None else "le PDF")))
    if not name.strip():
        checks.append(Check("name", "Nom du modèle", STATUS_SERIOUS, "nom du fournisseur requis"))
    elif name.strip().lower() in {n.strip().lower() for n in others}:
        checks.append(Check("name", "Nom du modèle", STATUS_SERIOUS, f"« {name.strip()} » existe déjà : à l'enregistrement, choisissez nouvelle version ou correction, ou changez le nom"))
    else:
        checks.append(Check("name", "Nom du modèle", STATUS_OK, name.strip()))
    return checks


def quality_report(
    analysis: Analysis,
    *,
    printed_total: Optional[float] = None,
    match: str = "",
    name: str = "",
    own: Iterable[str] = (),
    templates: Optional[dict[str, dict]] = None,
    replacing: bool = False,
    units_label: str = "",
    declared_units: Optional[int] = None,
    mapping: Optional[dict[str, str]] = None,
    colors: Optional[list[str]] = None,
    headers: Optional[list[str]] = None,
) -> QualityReport:
    """Contrôles avant enregistrement d'un modèle lu sur `analysis` (le PDF exemple lu avec ce modèle).

    `printed_total` = total HT imprimé confirmé par l'utilisateur ; `templates` = modèles déjà enregistrés
    (conflits de nom et de n° de TVA) ; `replacing` = l'utilisateur remplace le modèle existant du même nom ;
    `units_label` = libellé du total d'unités propre au fournisseur (option `units_label` du modèle) ;
    `declared_units` = total d'unités annoncé corrigé à la main par l'utilisateur (remplace celui lu sur la facture) ;
    `mapping` = colonnes du modèle (contrôle des colonnes Taille et Couleur) ; `colors` = écritures connues des couleurs
    (normalizer.color_reads : couleurs du titre et leurs variantes) ; `headers` = en-têtes du fichier tableur exemple
    (signature qui reconnaît le fournisseur sans n° de TVA).
    """
    own = list(own)
    return QualityReport([*_supplier_checks(analysis, match, name, own, templates or {}, replacing, headers),
                          *_table_checks(analysis, printed_total, units_label, declared_units),
                          *_column_checks(analysis.items, mapping, colors),
                          *_overflow_checks(analysis, mapping, colors)])
