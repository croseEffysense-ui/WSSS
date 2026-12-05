"""Assistant « Créer un nouveau modèle » (et « Modifier ce modèle ») : 6 écrans en langage simple.

1 Facture exemple → 2 Fournisseur → 3 Tableau des articles → 4 Tailles → 5 Vérification → 6 Enregistrement.
Même assistant pour un modèle PDF et un modèle CSV/XLSX (w["source"]) : seuls l'écran 1 (dépôt, feuille, ligne
d'en-tête), l'aperçu de l'écran 3 et la lecture (template_builder / tabular_builder) diffèrent.
Toute la logique est pure, dans converter/ : proposition (template_builder), contrôles (quality), identifiants
(identifiers), aperçu (page_image), dossier de diagnostic (diagnostic_bundle). Ici : uniquement l'affichage et l'état
de l'assistant, gardé dans st.session_state["wiz"]. Enregistrement par save_json (JSON local ou Google Sheet).
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date
from typing import Callable, Optional

import pandas as pd
import streamlit as st

from converter.analysis import AUTO, METHOD_TEMPLATE, Analysis, analyze, analyze_tabular
from converter.diagnostic_bundle import build_bundle
from converter.formats import (
    CSV_SEPARATORS, SOURCE_EXTENSIONS, SOURCE_LABELS, SOURCE_PDF, SOURCE_TABULAR, current_key, entry_version, identity_fields,
    next_version, normalize_label, source_of_file, template_source, upsert_template, validate_table, version_caption,
)
from converter.identifiers import KIND_DOMAIN, KIND_SIREN, find_identifiers
from converter.logos import ICON_PDF, ICON_TABULAR, action_icon
from converter.models import items_to_df
from converter.normalizer import color_reads
from converter.page_image import ColumnBox, render_page
from converter.quality import (
    ACTION_HEADER, ACTION_NAME, ACTION_NOT_ARTICLE, ACTION_SUPPLIER, ACTION_TABLE, ACTION_TOTAL, ACTION_UNITS,
    PREREQUISITE_KEYS, PRINTED_DATA_WARNINGS, STATUS_SERIOUS, QualityReport, column_doubts, fees, not_article_label,
    orphan_lines, quality_report, saved_match,
)
from converter.sizes import (
    BOARD_PATTERN, DOC_SIZES, SIZE_PATTERNS, SIZE_SYSTEMS, chart_names, charts_from_doc, preview_sizes, size_pattern_label,
    suggest_size_pattern,
)
from converter.table_parser import ROLE_ITEM, mapping_targets
from converter.tabular_builder import evaluate_file, evaluate_tabular, propose_tabular, tabular_settings
from converter.tabular_reader import Table, TabularError, find_header_row, read_table, sheet_names, split_labels
from converter.template_builder import (
    ColumnInfo, Evaluation, Proposal, columns_for_header, evaluate, evaluate_pdf, header_box, item_tops, propose_template,
)

from stockage.config import load_formats, load_json, own_identifiers, save_json
from stockage.fiches_config import families_from_docs
from stockage.sources import DOC_FORMATS, DOC_RULES, StorageError

from .theme import mark_columns

log = logging.getLogger("converter.wizard")

STEPS = ["Facture exemple", "Fournisseur", "Tableau des articles", "Tailles", "Vérification", "Enregistrement"]
# tableur : pas d'écran « Fournisseur » (un fichier CSV/XLSX n'a pas de n° de TVA, il est reconnu par ses colonnes) ;
# le nom se saisit à l'écran 1, sous l'aperçu. Numéros internes des écrans gardés (2 sauté), affichés 1 à 5.
TAB_STEPS = (1, 3, 4, 5, 6)
TAB_STEP_1 = "Fichier exemple et fournisseur"
NAME_EXAMPLES = 5  # noms de produits montrés à l'écran Tailles
PREVIEW_ROWS = 15  # lignes du fichier montrées dans l'aperçu (écran 1, puis rappel sur chaque écran)
# ce que contient une colonne, en mots simples (clé interne -> libellé affiché)
FIELD_CHOICES: dict[str, str] = {
    "": "Ne pas utiliser",
    "sku": "Référence de l'article",
    "description": "Nom du produit",
    "qty": "Quantité",
    "unit_price_gross": "Prix d'achat avant remise",
    "unit_price_net": "Prix d'achat après remise",
    "total": "Total de la ligne (HT)",
    "public_price": "Prix de vente conseillé (TTC)",
    "size": "Taille (une par ligne)",
    "sizes": "Grille tailles + quantités (plusieurs tailles par article)",
    "color": "Couleur",
    "barcode": "Code-barres",
}
_LABEL_TO_FIELD = {v: k for k, v in FIELD_CHOICES.items()}
MULTI_OK = ("description", "sku")  # champs qui peuvent réunir plusieurs colonnes (« Produit + Couleur »)
NO_VAT, OTHER_VAT = "Pas de n° de TVA sur ses factures", "Autre (saisir)"
NO_TOTAL = "Aucun total HT sur cette facture"
OTHER_TOTAL = "Autre montant (saisir)"
FR_SIZES = "FR / EU (aucune conversion)"
NONE = "—"
SAVE_NEW, SAVE_FIX = "new", "fix"  # fournisseur déjà enregistré : nouvelle version, ou correction de la version modifiée


@dataclass(frozen=True)
class WizardPdf:
    """Facture déposée (assistant ou écran d'analyse), gardée en session."""

    name: str
    data: bytes

    @property
    def size(self) -> int:
        """Taille en octets (comme le fichier déposé) : sert aux clés des widgets de l'écran d'analyse."""
        return len(self.data)


# ----------------------------- Calculs mis en cache -----------------------------
@st.cache_data(show_spinner="Lecture de la facture…", max_entries=8)
def _read(pdf_bytes: bytes, profiles: dict, templates: dict) -> Analysis:
    return analyze(pdf_bytes, AUTO, profiles, templates)


@st.cache_data(show_spinner="Recherche du tableau des articles…", max_entries=8)
def _propose(pdf_bytes: bytes, profiles: dict, templates: dict, own: tuple[str, ...]) -> Proposal:
    a = _read(pdf_bytes, profiles, templates)
    return propose_template(a.pages, a.text, own)


@st.cache_data(show_spinner=False, max_entries=32)
def _evaluate(pdf_bytes: bytes, profiles: dict, templates: dict, mapping_json: str, options_json: str, match: str) -> Evaluation:
    a = _read(pdf_bytes, profiles, templates)
    return evaluate(a.pages, a.text, json.loads(mapping_json), json.loads(options_json), match=match)


@st.cache_data(show_spinner="Vérification de la facture supplémentaire…", max_entries=16)
def _evaluate_other(pdf_bytes: bytes, mapping_json: str, options_json: str, match: str) -> Evaluation:
    return evaluate_pdf(pdf_bytes, json.loads(mapping_json), json.loads(options_json), match)


@st.cache_data(show_spinner="Lecture du fichier…", max_entries=8)
def _table(data: bytes, name: str, sheet: str, sep: str) -> Table:
    return read_table(name, data, sheet, sep)


@st.cache_data(show_spinner="Recherche du tableau des articles…", max_entries=8)
def _propose_tab(data: bytes, name: str, sheet: str, sep: str, header: Optional[int], own: tuple[str, ...]) -> Proposal:
    return propose_tabular(_table(data, name, sheet, sep), own, header)


@st.cache_data(show_spinner=False, max_entries=32)
def _evaluate_tab(data: bytes, name: str, sheet: str, sep: str, header: int, mapping_json: str, options_json: str,
                  match: str) -> Evaluation:
    return evaluate_tabular(_table(data, name, sheet, sep), header, json.loads(mapping_json), json.loads(options_json),
                            match=match)


@st.cache_data(show_spinner="Vérification du fichier supplémentaire…", max_entries=16)
def _evaluate_other_tab(data: bytes, name: str, mapping_json: str, options_json: str, match: str) -> Evaluation:
    return evaluate_file(name, data, json.loads(mapping_json), json.loads(options_json), match)


@st.cache_data(show_spinner="Recherche d'un modèle existant…", max_entries=8)
def _read_tab(data: bytes, name: str, templates: dict) -> Analysis:
    return analyze_tabular(data, name, AUTO, templates)


@st.cache_data(show_spinner=False, max_entries=16)
def _page_png(pdf_bytes: bytes, page: int, boxes: tuple, header: Optional[tuple], items: tuple) -> Optional[bytes]:
    return render_page(pdf_bytes, page, [ColumnBox(*b) for b in boxes], header, items)


# ----------------------------- État -----------------------------
def start_wizard(edit: str = "", pdf: Optional[WizardPdf] = None, version_label: str = "", source: str = "",
                 step: int = 0) -> None:
    """Ouvre l'assistant (création, ou modification du modèle `edit`, éventuellement avec une facture déjà déposée).

    `version_label` : libellé proposé à l'écran 6 pour la nouvelle version (modifiable, ignoré pour une correction).
    `source` : type de modèle créé (SOURCE_PDF / SOURCE_TABULAR) ; par défaut, celui de la facture déposée.
    `step` : écran d'ouverture (défaut : 2 avec une facture, 1 sinon) ; 1 pour le premier modèle tableur d'un
    fournisseur (aperçu et ligne d'en-tête à vérifier).
    """
    source = source or (source_of_file(pdf.name) if pdf else "") or SOURCE_PDF
    st.session_state["wiz"] = {"step": step or (2 if pdf else 1), "edit": edit, "pdf": pdf, "extra": [], "source": source}
    if version_label:
        st.session_state["wiz"]["version_label"] = version_label


def _wiz() -> dict:
    return st.session_state.setdefault("wiz", {"step": 1, "edit": "", "pdf": None, "extra": []})


def _go(step: int) -> None:
    _wiz()["step"] = step


def _steps(w: dict) -> tuple[int, ...]:
    """Écrans parcourus (numéros internes) : les 6 pour un PDF, sans l'écran 2 pour un tableur."""
    return TAB_STEPS if _source(w) == SOURCE_TABULAR else tuple(range(1, len(STEPS) + 1))


def _neighbour(w: dict, step: int, delta: int) -> int:
    """Écran précédent (delta = -1) ou suivant (+1) parmi ceux parcourus."""
    steps = _steps(w)
    return steps[min(max(steps.index(step) + delta, 0), len(steps) - 1)]


def _screen_no(w: dict, step: int) -> int:
    """N° d'écran affiché : celui de la barre de progression (tableur : 3 -> 2… ; 2, le nom, -> 1)."""
    steps = _steps(w)
    return steps.index(step) + 1 if step in steps else max(1, steps.index(step + 1))


def _screens(w: dict, text: str) -> str:
    """Textes qui citent un écran (« écran 3 », contrôles de quality.py compris) : n° affiché pour un tableur."""
    if _source(w) != SOURCE_TABULAR:
        return text
    return re.sub(r"(écran) (\d)", lambda m: f"{m.group(1)} {_screen_no(w, int(m.group(2)))}", text)


def _source(w: dict) -> str:
    """Type de modèle de l'assistant : PDF ou tableur (CSV/XLSX)."""
    return w.get("source") or SOURCE_PDF


def _tab_args(w: dict) -> tuple[bytes, str, str, str]:
    """(contenu, nom, feuille, séparateur) du fichier tableur exemple : clés des calculs mis en cache."""
    f: WizardPdf = w["pdf"]
    return f.data, f.name, str(w.get("sheet", "")), str(w.get("csv_sep", ""))


def _tab_header(w: dict, table: Table, templates: dict) -> Optional[int]:
    """Index de la ligne d'en-tête : choisie à l'écran 1, sinon celle du modèle modifié, sinon retrouvée automatiquement."""
    if w.get("header_row"):
        return min(int(w["header_row"]), len(table.rows)) - 1
    template = templates.get(w.get("edit", ""))
    if template and template_source(template) == SOURCE_TABULAR:
        found = find_header_row(table.rows, template["table"], int(template.get("header_row") or 0))
        if found is not None:
            return found
    return find_header_row(table.rows)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _columns(w: dict, proposal: Proposal) -> list[ColumnInfo]:
    """Colonnes de l'en-tête retenu (proposé, ou choisi dans « L'en-tête n'est pas le bon ? »)."""
    return w.get("columns") or proposal.columns


def _mapping(w: dict, proposal: Proposal) -> tuple[dict[str, str], list[str]]:
    """{champ: en-tête} d'après les choix de l'écran 3, et les erreurs éventuelles."""
    fields = w.get("fields") or {c.label: (c.field or "") for c in _columns(w, proposal)}
    grouped: dict[str, list[str]] = {}
    for col in sorted(_columns(w, proposal), key=lambda c: c.x0):
        fld = fields.get(col.label, "")
        if fld:
            grouped.setdefault(fld, []).append(col.label)
    errors = [f"« {FIELD_CHOICES[f]} » est choisi pour plusieurs colonnes ({', '.join(labels)}) : gardez-en une seule."
              for f, labels in grouped.items() if len(labels) > 1 and f not in _multi_ok(w)]
    mapping = {f: " + ".join(labels) for f, labels in grouped.items()}
    errors += validate_table("modèle", mapping)
    return mapping, errors


def _multi_ok(w: dict) -> tuple[str, ...]:
    """Champs qui peuvent réunir plusieurs colonnes ; en tableur, aussi la grille de tailles (« S + M + L »)."""
    return (*MULTI_OK, "sizes") if _source(w) == SOURCE_TABULAR else MULTI_OK


READING_OPTIONS = ("page_break_labels", "ignore_lines", "size_layout", "sku_prefix", "decimal", "item_layout", "size_pattern",
                   "single_word")


def _layout_base(w: dict, templates: dict) -> dict:
    """Version modifiée, si elle lit le même type de fichier : ses colonnes et options de lecture sont reprises. Premier
    modèle d'un autre type (ex. CSV/XLSX d'un fournisseur PDF) : {} ; seule l'identité est reprise (formats.IDENTITY_FIELDS)."""
    template = templates.get(w.get("edit", ""), {})
    return template if template and template_source(template) == _source(w) else {}


def _options(w: dict, proposal: Proposal, templates: dict) -> dict:
    """Options de lecture : celles du modèle modifié, sinon celles proposées (report de page, lignes ignorées),
    tant que l'en-tête proposé est gardé ; puis les choix faits dans l'assistant : motif de taille (écran 4) et lignes
    marquées « pas un article » (écran 5)."""
    if w.get("columns"):
        options: dict = {}
    else:
        source = templates.get(w.get("edit", ""), {}) if w.get("edit") else proposal.options
        if source and w.get("edit") and not _layout_base(w, templates):  # autre type : options de lecture PDF écartées
            source = identity_fields(source)
        options = {k: v for k, v in source.items() if k in READING_OPTIONS}
    if "size_pattern" in w:
        options.pop("size_pattern", None)
        if w["size_pattern"]:
            options["size_pattern"] = w["size_pattern"]
    if "single_word" in w:  # colonnes « Un seul mot » cochées à l'écran 3 (remplacent celles du modèle ou proposées)
        options.pop("single_word", None)
        if w["single_word"]:
            options["single_word"] = list(w["single_word"])
    if w.get("not_articles"):
        options["ignore_lines"] = list(dict.fromkeys([*options.get("ignore_lines", []), *w["not_articles"]]))
    if options.get("size_layout") in ("pairs", "column") and "sizes" not in _mapping(w, proposal)[0]:
        options.pop("size_layout")  # disposition propre à « Tailles / Quantités », remplacée par « Taille (une par ligne) »
    return options


def _init_edit(w: dict, proposal: Proposal, templates: dict) -> None:
    """Modification d'un modèle : colonnes pré-remplies d'après son `table` (libellés identiques), sinon la proposition."""
    template = _layout_base(w, templates)  # premier modèle d'un autre type : colonnes lues dans le fichier
    if not template or "fields" in w:
        return
    split = mapping_targets if _source(w) == SOURCE_PDF else (lambda f, lab: [normalize_label(p) for p in split_labels(f, lab)])
    targets = {normalize_label(t): f for f, label in template["table"].items() for t in split(f, label)}
    w["fields"] = {c.label: targets.get(normalize_label(c.label), c.field or "") for c in proposal.columns}


def _supplier(key: str, templates: dict) -> str:
    """Nom du fournisseur d'un modèle (« Carhartt WIP · v1 » -> « Carhartt WIP »)."""
    return str((templates.get(key) or {}).get("supplier", key))


def _existing(w: dict, templates: dict) -> Optional[str]:
    """Clé de la version actuelle du fournisseur déjà enregistré sous le nom saisi ; None pour un nouveau fournisseur."""
    name = str(w.get("name", "")).strip().lower()
    return next((k for k, t in templates.items() if name and str(t.get("supplier", k)).lower() == name and k == t.get("supplier", k)), None)


def _base(w: dict, templates: dict) -> dict:
    """Modèle de départ des réglages pré-remplis : la version modifiée, sinon la version actuelle du fournisseur de même nom."""
    if w.get("edit") in templates:
        return templates[w["edit"]]
    return templates.get(_existing(w, templates) or "", {})


def _target_version(w: dict, templates: dict) -> int:
    """Version corrigée par « Corriger » : celle ouverte dans l'assistant si c'est le même fournisseur, sinon l'actuelle
    du même type de fichier ; 0 si le fournisseur n'a aucune version de ce type (seule une nouvelle version est possible)."""
    existing = _existing(w, templates)
    edit = w.get("edit", "")
    if edit in templates and _supplier(edit, templates) == _supplier(existing or "", templates) \
            and template_source(templates[edit]) == _source(w):
        return int(templates[edit].get("version", 1))
    key = current_key(templates, _supplier(existing or "", templates), _source(w))
    return int(templates[key].get("version", 1)) if template_source(templates.get(key)) == _source(w) and key in templates else 0


def _match(w: dict, proposal: Proposal) -> str:
    choice = w.get("vat", proposal.match or NO_VAT)
    if choice == OTHER_VAT:
        return str(w.get("vat_other", "")).strip()
    return "" if choice == NO_VAT else choice


# ----------------------------- Écrans -----------------------------
def _reset_choices(w: dict) -> None:
    """Nouvelle facture exemple déposée : les choix faits sur la précédente sont oubliés."""
    for key in ("fields", "columns", "vat", "vat_other", "name", "total", "sizes", "chart", "mode", "version_label", "extra",
                "size_pattern", "not_articles", "units_fix", "total_fix", "extra_checks", "extra_on", "single_word",
                "sheet", "csv_sep", "header_row", "new_anyway"):
        w.pop(key, None)


def _known(w: dict, analysis: Analysis, templates: dict, on_use: Callable[[str, Optional[WizardPdf]], None]) -> bool:
    """Facture d'un fournisseur qui a déjà un modèle : utiliser, modifier ou créer quand même. True si l'écran s'arrête là."""
    known = [c.name for c in analysis.candidates if c.method == METHOD_TEMPLATE and c.supplier_match]
    if not known or w.get("edit") or w.get("new_anyway"):
        return False
    name, pdf = known[0], w.get("pdf")
    st.warning(f"Cette facture vient de **{_supplier(name, templates)}**, qui a déjà un modèle.")
    c1, c2, c3 = st.columns(3)
    c1.button("Utiliser ce modèle", type="primary", width="stretch", on_click=on_use, args=(name, pdf))
    if c2.button("Le modifier (nouvelle version ou correction)", width="stretch"):
        start_wizard(name, pdf)
        st.rerun()
    if c3.button("Créer quand même un nouveau modèle", width="stretch"):
        w["new_anyway"] = True  # tableur : reste à l'écran 1, où se saisit le nom
        if _source(w) == SOURCE_PDF:
            _go(2)
        st.rerun()
    return True


def _set_tab(w: dict, key: str, widget: str) -> None:
    """Feuille, séparateur ou ligne d'en-tête changés à l'écran 1 : les colonnes sont relues, les choix d'écran 3 oubliés."""
    w[key] = st.session_state[widget]
    for k in ("fields", "single_word", *(("header_row",) if key != "header_row" else ())):
        w.pop(k, None)


def _step_file_tab(w: dict, templates: dict, on_use: Callable[[str, Optional[WizardPdf]], None]) -> None:
    """Écran 1 d'un modèle CSV/XLSX : dépôt, feuille, séparateur, ligne d'en-tête proposée et modifiable, aperçu."""
    st.markdown("Déposez un fichier **récent** de ce fournisseur (CSV ou XLSX), tel qu'il vous l'envoie. "
                "Idéalement un fichier avec plusieurs articles et des tailles.")
    up = st.file_uploader("Facture exemple (CSV, XLSX)", type=list(SOURCE_EXTENSIONS[SOURCE_TABULAR]), key="wiz-upload-tab")
    if up is not None and (w.get("pdf") is None or w["pdf"].name != up.name or w["pdf"].data != up.getvalue()):
        w["pdf"] = WizardPdf(up.name, up.getvalue())
        _reset_choices(w)
    f: Optional[WizardPdf] = w.get("pdf")
    if f is None:
        return
    try:
        table = _table(*_tab_args(w))
    except TabularError as exc:
        st.error(str(exc))
        return
    c_sheet, c_sep, c_row = st.columns(3)
    if len(table.sheets) > 1:  # classeur de plusieurs feuilles : celle des articles
        c_sheet.selectbox("Feuille", table.sheets, index=table.sheets.index(table.sheet), key="wiz-sheet",
                          on_change=_set_tab, args=(w, "sheet", "wiz-sheet"))
    elif table.sheet:
        c_sheet.caption(f"Feuille : **{table.sheet}**")
    if table.separator:  # CSV : séparateur détecté, modifiable
        seps = [k for k in CSV_SEPARATORS if k]
        c_sep.selectbox("Séparateur des colonnes", seps, index=seps.index(table.separator), format_func=CSV_SEPARATORS.get,
                        key="wiz-sep", on_change=_set_tab, args=(w, "csv_sep", "wiz-sep"),
                        help=f"Détecté automatiquement · encodage {table.encoding}")
    header = _tab_header(w, table, templates)
    _header_input(w, table, header, c_row)
    if header is None:
        st.warning("Aucune ligne d'en-tête reconnue : indiquez son n° ci-dessus.")
    for note in table.notes:
        st.caption(f"ℹ️ {note}")
    _tab_preview(table, header)
    tab_templates = {k: t for k, t in templates.items() if template_source(t) == SOURCE_TABULAR}
    if header is not None and _known(w, _read_tab(f.data, f.name, tab_templates), templates, on_use):
        return
    if header is not None:  # pas d'écran « Fournisseur » pour un tableur : le nom se saisit ici
        _supplier_name_tab(w, _propose_tab(*_tab_args(w), header, tuple(own_identifiers())), templates)
    st.button("Continuer →", type="primary", on_click=_go, args=(_neighbour(w, 1, 1),),
              disabled=header is None or not str(w.get("name", "")).strip())


def _header_input(w: dict, table: Table, header: Optional[int], where=st) -> None:
    """« Ligne d'en-tête » d'un tableur (écrans 1 et 3) : proposée, modifiable ; un changement relit les colonnes."""
    where.number_input("Ligne d'en-tête (titres des colonnes)", min_value=1, max_value=len(table.rows),
                       value=(header if header is not None else 0) + 1, step=1, key="wiz-header-row",
                       on_change=_set_tab, args=(w, "header_row", "wiz-header-row"),
                       help="Le n° de la ligne qui contient Référence, Désignation, Quantité… "
                            "Les lignes au-dessus (titre, adresse) sont ignorées.")
    if header is not None and header == find_header_row(table.rows):
        where.caption("Proposée automatiquement.")


def _tab_preview(table: Table, header: Optional[int]) -> None:
    """Aperçu des PREVIEW_ROWS premières lignes du fichier, ligne d'en-tête surlignée."""
    rows = table.rows[:PREVIEW_ROWS]
    preview = pd.DataFrame(rows, index=range(1, len(rows) + 1))
    preview.columns = [f"Col. {i + 1}" for i in range(preview.shape[1])]
    st.dataframe(preview.style.apply(lambda r: ["font-weight: bold; background-color: rgba(255, 164, 33, 0.25)"
                                                if header is not None and r.name == header + 1 else ""] * len(r), axis=1),
                 width="stretch")
    st.caption(f"Aperçu des {len(rows)} premières lignes sur {len(table.rows)}"
               + (f", ligne d'en-tête ({header + 1}) surlignée." if header is not None else "."))


def _supplier_name_tab(w: dict, proposal: Proposal, templates: dict) -> None:
    """Écran 1 d'un tableur : nom du fournisseur, et comment ses fichiers seront reconnus (sans n° de TVA à choisir)."""
    edit = w.get("edit", "")
    default_name = _supplier(edit, templates) if edit else proposal.supplier_name
    w["name"] = st.text_input("Nom du fournisseur", value=w.get("name", default_name), placeholder="ex. Adidas",
                              key="wiz-name", help="Le nom affiché sur la carte de la grille des modèles. Le nom d'un "
                                                   "fournisseur existant ajoute une version à son modèle (écran 5).")
    headers = proposal.options.get("headers") or [c.label for c in proposal.columns]
    found = f"le n° {proposal.match} trouvé dans le fichier et " if proposal.match else ""
    st.caption(f"🔑 Ses fichiers seront reconnus par {found}leurs {len(headers)} colonnes : " + ", ".join(headers) + ".")


def _step_pdf(w: dict, profiles: dict, templates: dict, on_use: Callable[[str, Optional[WizardPdf]], None]) -> None:
    st.markdown("Déposez une facture **récente** de ce fournisseur : le PDF d'origine reçu par e-mail (pas un scan). "
                "Idéalement une facture avec plusieurs articles et des tailles.")
    up = st.file_uploader("Facture exemple (PDF)", type=["pdf"], key="wiz-upload")
    if up is not None:
        w["pdf"] = WizardPdf(up.name, up.getvalue())
        _reset_choices(w)
    pdf: Optional[WizardPdf] = w.get("pdf")
    if pdf is None:
        return
    a = _read(pdf.data, profiles, {k: t for k, t in templates.items() if template_source(t) == SOURCE_PDF})
    if not a.pages or sum(len(line.words) for page in a.pages for line in page) < 20:
        st.error("Ce PDF est une image : il ne contient pas de texte lisible. Demandez au fournisseur la facture PDF d'origine.")
        return
    if _known(w, a, templates, on_use):
        return
    st.button("Continuer →", type="primary", on_click=_go, args=(2,))


def _step_supplier(w: dict, proposal: Proposal, a: Analysis, templates: dict) -> None:
    edit = w.get("edit", "")
    default_name = _supplier(edit, templates) if edit else proposal.supplier_name
    w["name"] = st.text_input("Nom du fournisseur", value=w.get("name", default_name), placeholder="ex. Adidas",
                              help="Le nom affiché sur la carte de la grille des modèles.")
    own = own_identifiers()
    found = find_identifiers(a.text, own)
    vats = [i for i in found if i.kind not in (KIND_DOMAIN, KIND_SIREN) and not i.own]
    ours = [i for i in found if i.own and i.kind not in (KIND_DOMAIN,)]
    options = [i.value for i in vats]
    current = templates.get(edit, {}).get("match", "") if edit else ""
    if current and current not in options:
        options.insert(0, current)
    options += [OTHER_VAT, NO_VAT]
    context = {i.value: i.context for i in vats}
    default = w.get("vat", current or (options[0] if vats or current else NO_VAT))
    w["vat"] = st.radio(
        "Son n° de TVA (il permet de reconnaître ses factures)",
        options,
        index=options.index(default) if default in options else 0,
        format_func=lambda v: f"{v} — vu près de « {context[v][:70]} »" if v in context else v,
        key="wiz-vat",
    )
    if w["vat"] == OTHER_VAT:
        w["vat_other"] = st.text_input("N° de TVA du fournisseur", value=w.get("vat_other", ""), placeholder="ex. FR12345678901")
    if w["vat"] == NO_VAT and _source(w) == SOURCE_TABULAR:
        headers = proposal.options.get("headers") or [c.label for c in proposal.columns]
        st.info(f"🔑 Sans n° de TVA, ses fichiers seront reconnus par leurs {len(headers)} colonnes : " + ", ".join(headers) + ".")
    elif w["vat"] == NO_VAT:
        st.warning("Sans ce n°, l'application ne pourra pas vérifier qu'une facture vient bien de ce fournisseur.")
    for i in ours:
        st.caption(f"⊘ {i.value} : numéro de TVA Wall Street retrouvé (ce n'est pas celui du fournisseur), il n'est pas proposé.")
    st.caption("🖼️ Logo : envoyez l'image à l'administrateur pour qu'il l'ajoute. En attendant, la carte affiche les initiales.")


def _step_table(w: dict, proposal: Proposal, ev: Evaluation, pdf: WizardPdf, table: Optional[Table] = None,
                tab_header: Optional[int] = None) -> None:
    """`table`, `tab_header` : fichier tableur et sa ligne d'en-tête, corrigeable ici (les colonnes sont alors relues)."""
    if table is not None:
        c_row, c_help = st.columns([1, 3], vertical_alignment="center")
        _header_input(w, table, tab_header, c_row)
        c_help.caption("Ligne surlignée dans l'aperçu ci-dessus. La changer relit les colonnes : les choix ci-dessous "
                       "repartent de la proposition.")
    columns = _columns(w, proposal)
    fields = w.setdefault("fields", {c.label: (c.field or "") for c in columns})
    header = w.get("header") or proposal.header
    pdf_file = _source(w) == SOURCE_PDF
    if header is not None and pdf_file:
        boxes = tuple((c.label, c.x0, c.x1, fields.get(c.label) or None) for c in columns)
        png = _page_png(pdf.data, header.page, boxes, header_box(ev.analysis.pages, header),
                        item_tops(ev.analysis.table_trace, header.page))
        if png:
            st.image(png, caption=f"Page {header.page} : en-tête encadré en rouge, une couleur par colonne utilisée, "
                                  "articles lus soulignés en vert.", width="stretch")
    if pdf_file:
        st.markdown("**Pour chaque colonne de la facture, dites ce qu'elle contient.** Les exemples sont lus sous l'en-tête, "
                    "découpés exactement comme à la lecture : si une colonne avale le début de sa voisine (« PCBL MMPYBM » "
                    "au lieu de « PCBL »), cochez « Un seul mot ».")
    else:
        st.markdown("**Pour chaque colonne du fichier, dites ce qu'elle contient.** Les exemples sont lus sous l'en-tête. "
                    "Tailles en colonnes (« S », « M », « L »…) : choisissez « Grille tailles + quantités » pour chacune.")
    cells = ev.analysis.table_trace.cells if ev.analysis.table_trace else []
    single = set(ev.options.get("single_word", []))
    doubts = column_doubts(cells, ev.mapping, color_reads(load_json(DOC_RULES)) if "color" in ev.mapping else None)
    locked = ["Colonne de la facture", "Exemples lus", "Découpage"]
    df = pd.DataFrame([{"Colonne de la facture": c.label, "Exemples lus": " · ".join(_examples(cells, c)),
                        "Ce qu'elle contient": FIELD_CHOICES.get(fields.get(c.label, ""), FIELD_CHOICES[""]),
                        "Un seul mot": c.label in single,
                        "Découpage": f"⚠️ {doubts[c.label]}" if c.label in doubts else ""} for c in columns])
    if not pdf_file:  # une cellule = une valeur : ni découpage ni « Un seul mot »
        df = df.drop(columns=["Un seul mot"])
    edited = st.data_editor(
        df, hide_index=True, width="stretch", num_rows="fixed",
        key="wiz-cols-" + "|".join(c.label for c in columns),  # stable d'une exécution à l'autre : les choix sont gardés
        disabled=locked,
        column_config=mark_columns({
            "Ce qu'elle contient": st.column_config.SelectboxColumn(options=list(FIELD_CHOICES.values()), required=True),
            "Un seul mot": st.column_config.CheckboxColumn(
                help="Cochez si la colonne ne contient qu'un mot par ligne (un code couleur « PCBL », une référence) : "
                     "le texte qui suit va à la colonne voisine."),
        }, disabled=locked, columns=df.columns),
    )
    before = (w.get("fields"), sorted(single))
    w["fields"] = {r["Colonne de la facture"]: _LABEL_TO_FIELD.get(r["Ce qu'elle contient"], "") for _, r in edited.iterrows()}
    w["single_word"] = [r["Colonne de la facture"] for _, r in edited.iterrows() if r.get("Un seul mot", False)]
    if (w["fields"], sorted(w["single_word"])) != before:
        st.rerun()  # relecture immédiate : exemples, couleurs et contrôles suivent le choix qui vient d'être fait
    for f in ev.analysis.table_trace.frontiers if ev.analysis.table_trace else []:
        st.caption(f"✂️ Frontière lue sur les données : {f}.")
    _, errors = _mapping(w, proposal)
    for e in errors:
        st.warning(e)
    st.caption(f"Lecture : {len(ev.items)} article(s) avec ces choix." + (f" Reconnu : {' · '.join(proposal.features)}." if proposal.features else ""))
    for fld, what in (("size", "Tailles"), ("color", "Couleurs")):  # colonnes Taille / Couleur choisies : ce qui est lu
        if fld in ev.mapping:
            read = list(dict.fromkeys(v for i in ev.items if (v := getattr(i, fld).strip())))
            empty = sum(1 for i in ev.items if not getattr(i, fld).strip())
            st.caption(f"{what} lues dans « {ev.mapping[fld]} » : " + (", ".join(read[:8]) + ("…" if len(read) > 8 else "") if read else "aucune")
                       + (f" ({empty} ligne(s) sans valeur)" if read and empty else ""))
    if not pdf_file:  # ligne d'en-tête : en haut de cet écran
        return
    with st.expander("L'en-tête n'est pas le bon ?"):
        choices = [proposal.header, *[h for h in proposal.headers if h != proposal.header]] if proposal.header else proposal.headers
        if not choices:
            st.info("Aucun autre en-tête possible n'a été trouvé.")
        else:
            labels = [f"Page {h.page} : {h.text[:110]}" for h in choices]
            current = labels.index(next((lab for lab, h in zip(labels, choices) if h == header), labels[0]))
            pick = st.radio("Ligne d'en-tête du tableau", labels, index=current, key="wiz-header")
            chosen = choices[labels.index(pick)]
            if chosen != header:
                w["header"] = chosen
                w["columns"] = None if chosen == proposal.header else columns_for_header(ev.analysis.pages, chosen)
                w.pop("fields", None)
                w.pop("single_word", None)
                st.rerun()


def _examples(cells: list[dict[str, str]], col: ColumnInfo, n: int = 3) -> list[str]:
    """3 valeurs lues sous la colonne par la lecture en cours (choix de l'écran 3 compris), sinon celles de la proposition."""
    read = [v for r in cells if (v := str(r.get(col.label, "")).strip())][:n]
    return read or list(col.examples)


def _has_sizes(ev: Evaluation) -> bool:
    return any(i.size for i in ev.items)


def _step_sizes(w: dict, ev: Evaluation, templates: dict, raw_descriptions: list[str]) -> None:
    """`raw_descriptions` : désignations lues SANS motif de taille (pour proposer un motif et montrer l'aperçu)."""
    template = _base(w, templates)
    suggested = suggest_size_pattern(raw_descriptions)
    examples = list(dict.fromkeys(d.strip() for d in raw_descriptions if d.strip()))[:NAME_EXAMPLES]
    if examples:  # noms lus avec les colonnes de l'écran précédent : pour repérer où est écrite la taille
        st.markdown("**Exemples de noms de produits lus sur la facture :**\n"
                    + "\n".join(f"- `{d.replace('`', chr(39))}`" for d in examples))
    keys = ["", *SIZE_PATTERNS]
    default = w.get("size_pattern", template.get("size_pattern", suggested))
    w["size_pattern"] = st.radio(
        "La taille est-elle écrite dans le nom du produit ?", keys, index=keys.index(default) if default in keys else 0,
        format_func=lambda k: ("Non" if not k else size_pattern_label(k)) + (" — proposé" if k and k == suggested else ""),
        key="wiz-size-pattern",
        help="La taille trouvée est retirée du nom du produit et convertie avec le tableau choisi ci-dessous. "
             "Rien n'est deviné : si un nom contient 2 tailles, la ligne est signalée.",
    )
    if "size" in ev.mapping:
        st.caption(_screens(w, f"Les tailles sont lues dans la colonne « {ev.mapping['size']} » (écran 3) : elles passent "
                   "avant celles du nom du produit. Une ligne sans taille dans cette colonne garde la taille trouvée dans le nom."))
    if not _has_sizes(ev):
        st.info("Aucune taille n'a été trouvée sur cette facture." + ("" if w["size_pattern"] else " Si la taille est écrite dans "
                "le nom du produit (ex. « M07 »), choisissez ci-dessus comment elle est écrite."))
    else:
        examples = list(dict.fromkeys(i.size for i in ev.items if i.size))[:8]
        st.markdown(f"Tailles lues sur la facture : **{', '.join(examples)}**")
    # système et tableau de conversion : seulement s'il y a des tailles à convertir (taille dans le nom, sauf largeur de
    # planche en pouces, ou colonne Taille / grille de tailles) ; sinon tailles FR, rien n'est converti
    if (w["size_pattern"] and w["size_pattern"] != BOARD_PATTERN) or any(f in ev.mapping for f in ("size", "sizes")):
        systems = [FR_SIZES, *SIZE_SYSTEMS]
        default = w.get("sizes", template.get("size_system") or FR_SIZES)
        w["sizes"] = st.radio("Ces tailles sont en :", systems, index=systems.index(default) if default in systems else 0,
                              horizontal=True)
        charts = [NONE, *chart_names(load_json(DOC_SIZES))]
        default = w.get("chart", template.get("size_chart") or NONE)
        w["chart"] = st.selectbox(
            "Tableau de conversion à utiliser quand le type de produit n'est pas reconnu", charts,
            index=charts.index(default) if default in charts else 0, disabled=w["sizes"] == FR_SIZES,
            help="Ex. « Chaussures » pour un fournisseur de chaussures.",
        )
    else:
        w["sizes"], w["chart"] = FR_SIZES, NONE
        if w["size_pattern"] == BOARD_PATTERN:
            st.caption("🛹 Largeur en pouces : elle devient l'option « Largeur » du CSV, sans conversion.")
    if w["size_pattern"]:
        system = "" if w["sizes"] == FR_SIZES else w["sizes"]
        chart = "" if w["chart"] == NONE else w["chart"]
        st.markdown("**Aperçu** (quelques lignes de la facture) :")
        st.dataframe(pd.DataFrame(preview_sizes(raw_descriptions, w["size_pattern"], system, chart,
                                                charts_from_doc(load_json(DOC_SIZES)))), hide_index=True, width="stretch")


def _total_label(t) -> str:
    return f"{t.label} : {t.value:,.2f} €".replace(",", " ")


def _total_choice(w: dict, proposal: Proposal, ev: Evaluation, templates: dict) -> tuple[Optional[float], str]:
    """Total HT choisi (valeur, libellé) : choix de l'utilisateur, sinon celui du modèle modifié, sinon celui qui
    correspond aux lignes lues."""
    labels = [_total_label(t) for t in proposal.totals] + [OTHER_TOTAL, NO_TOTAL]
    known = _layout_base(w, templates).get("total_label", "")
    from_model = next((t for t in reversed(proposal.totals) if known and normalize_label(t.label) == normalize_label(known)), None)
    best = from_model or ev.total
    default = _total_label(best) if best else NO_TOTAL
    choice = st.radio("Quel est le **total HT** imprimé sur la facture ?", labels,
                      index=labels.index(w.get("total", default)) if w.get("total", default) in labels else len(labels) - 1,
                      key="wiz-total")
    w["total"] = choice
    if choice == NO_TOTAL:
        return None, ""
    if choice == OTHER_TOTAL:  # total imprimé mal lu ou absent de la liste : saisi à la main (tracé dans les notes)
        w["total_fix"] = st.number_input("Total HT imprimé sur la facture (€)", min_value=0.0, step=0.01, format="%.2f",
                                         value=float(w.get("total_fix") or 0.0), key="wiz-total-fix")
        return w["total_fix"], ""
    w.pop("total_fix", None)
    t = proposal.totals[labels.index(choice)]
    return t.value, t.label


def _report(w: dict, proposal: Proposal, ev: Evaluation, templates: dict, printed: Optional[float]) -> QualityReport:
    name = str(w.get("name", "")).strip()
    # même fournisseur : modifié depuis l'accueil, ou mode d'enregistrement choisi à l'écran 6 (nouvelle version / correction)
    same = bool(w.get("edit")) and name.lower() == _supplier(w["edit"], templates).lower()
    replacing = _existing(w, templates) is not None and (same or bool(w.get("mode")))
    headers = list(ev.options.get("headers") or []) if _source(w) == SOURCE_TABULAR else None  # signature des colonnes
    return quality_report(ev.analysis, printed_total=printed, match=_match(w, proposal), name=name,
                          own=own_identifiers(), templates=templates, replacing=replacing, declared_units=w.get("units_fix"),
                          mapping=ev.mapping, colors=color_reads(load_json(DOC_RULES)), headers=headers)


def _show_report(report: QualityReport, w: Optional[dict] = None) -> None:
    for c in report.checks:
        text = f"{c.icon} **{c.label}** — {c.detail}" if c.detail else f"{c.icon} **{c.label}**"
        text = _screens(w, text) if w else text
        (st.warning if c.status == STATUS_SERIOUS else st.markdown)(text)


def _mark_not_article(w: dict, label: str) -> None:
    w.setdefault("not_articles", [])
    if label not in w["not_articles"]:
        w["not_articles"].append(label)


def _unmark_not_article(w: dict, label: str) -> None:
    w["not_articles"] = [x for x in w.get("not_articles", []) if x != label]


def _set_units_fix(w: dict, value: Optional[int]) -> None:
    if value is None:
        w.pop("units_fix", None)
    else:
        w["units_fix"] = int(value)


def _apply_units_fix(w: dict) -> None:
    _set_units_fix(w, st.session_state.get("wiz-units-fix"))


def _not_article_candidates(check_key: str, ev: Evaluation) -> list[tuple[str, str]]:
    """(texte montré, texte ajouté aux lignes ignorées) des lignes que l'utilisateur peut écarter pour ce contrôle."""
    trace = ev.analysis.table_trace
    articles = [lt.text for lt in (trace.lines if trace else []) if lt.role == ROLE_ITEM]
    if check_key == "orphans":
        return [(f"p{lt.page} « {lt.text[:80]} »", not_article_label(lt.text, articles)) for lt in orphan_lines(ev.analysis)][:8]
    suspects = [i for i in ev.items if any(not x.startswith(PRINTED_DATA_WARNINGS) for x in i.warnings)]
    return [(f"{i.sku} · {i.description[:50]} · Qté {i.qty} — {i.warnings[0]}", i.sku) for i in suspects if i.sku][:8]


def _resolve(w: dict, report: QualityReport, ev: Evaluation) -> None:
    """Sous chaque contrôle grave, ce que l'utilisateur peut faire pour améliorer la lecture (jamais obligatoire)."""
    marked = w.get("not_articles", [])
    if marked:
        st.markdown("**Lignes marquées « pas un article »** (ajoutées aux lignes ignorées du modèle) :")
        for n, label in enumerate(marked):
            c1, c2 = st.columns([5, 1])
            c1.caption(f"⊘ « {label} »")
            c2.button("Annuler", key=f"wiz-unmark-{n}", on_click=_unmark_not_article, args=(w, label))
    if w.get("units_fix") is not None:
        st.caption(f"✍️ Total d'unités annoncé corrigé à la main : {w['units_fix']}.")
        st.button("Annuler la correction des unités", key="wiz-units-unfix", on_click=_set_units_fix, args=(w, None))
    if not report.serious:
        return
    st.markdown("**💡 Pour améliorer la lecture (facultatif) :**")
    for c in report.serious:
        with st.container(border=True):
            st.markdown(_screens(w, f"{c.icon} **{c.label}** — {c.detail}"))
            acts = c.actions
            if ACTION_NOT_ARTICLE in acts:
                for n, (shown, label) in enumerate(_not_article_candidates(c.key, ev)):
                    c1, c2 = st.columns([5, 2])
                    c1.caption(shown)
                    c2.button("Ce n'est pas un article", key=f"wiz-na-{c.key}-{n}", on_click=_mark_not_article, args=(w, label))
            if ACTION_UNITS in acts:
                read = ev.analysis.declared_units
                c1, c2 = st.columns([3, 2])
                c1.number_input(f"Le total d'unités lu ({read if read is not None else 'aucun'}) est faux ? "
                                "Total d'unités imprimé sur la facture :", min_value=0, step=1,
                                value=int(w.get("units_fix") or read or 0), key="wiz-units-fix")
                c2.button("Utiliser ce total", key="wiz-units-apply", on_click=_apply_units_fix, args=(w,))
            if ACTION_TOTAL in acts:
                st.caption(f"Choisissez ci-dessus le bon total HT, ou « {OTHER_TOTAL} » s'il a été mal lu.")
            if ACTION_TABLE in acts or ACTION_HEADER in acts:
                st.button(_screens(w, "Revoir les colonnes et l'en-tête (écran 3)"), key=f"wiz-goto3-{c.key}", on_click=_go,
                          args=(3,))
            if ACTION_SUPPLIER in acts and _source(w) == SOURCE_PDF:  # tableur : pas de n° de TVA à revoir
                st.button("Revoir le n° de TVA (écran 2)", key=f"wiz-goto2-{c.key}", on_click=_go, args=(2,))
            if ACTION_NAME in acts:
                st.caption(_screens(w, "Changez le nom (écran 2), ou choisissez « nouvelle version » ou « correction » à l'écran 6."))


def _column_total(w: dict, ev: Evaluation) -> Optional[float]:
    """Tableur avec une colonne « Total de la ligne » : total HT = somme de cette colonne (frais compris) ; None sinon."""
    if _source(w) != SOURCE_TABULAR or "total" not in ev.mapping:
        return None
    return round(sum(i.total or 0.0 for i in ev.items) + sum(f.amount for f in fees(ev.analysis)), 2)


def _step_check(w: dict, proposal: Proposal, ev: Evaluation, templates: dict, mapping: dict, options: dict) -> QualityReport:
    computed = _column_total(w, ev)
    if computed is None:
        printed, label = _total_choice(w, proposal, ev, templates)
    else:  # tableur : rien à choisir, le total est la somme des lignes du fichier
        printed, label = computed, ""
        w.pop("total", None)
        w.pop("total_fix", None)
        amount = f"{computed:,.2f} €".replace(",", " ")
        st.markdown(f"**Total HT** = somme de la colonne « {ev.mapping['total']} » : **{amount}**")
    w["printed"], w["printed_label"] = printed, label
    report = _report(w, proposal, ev, templates, printed)
    items = ev.items
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Articles", len(items))
    m2.metric("Unités", sum(i.qty for i in items))
    m3.metric("Total des lignes", f"{sum((i.total or 0) for i in items):,.2f} €".replace(",", " "))
    lines = ev.analysis.table_trace.lines if ev.analysis.table_trace else []
    if _source(w) == SOURCE_PDF:
        pages = {lt.page for lt in lines if lt.role == "article"}
        m4.metric("Pages lues", f"{len(pages)} / {len(ev.analysis.pages)}")
    else:  # lignes vides, de total, de commentaire… : jamais des articles
        m4.metric("Lignes écartées", sum(1 for lt in lines if lt.role not in ("article", "en-tête", "hors tableau")))
    _show_report(report, w)
    for note in ev.analysis.notes:
        if note.startswith("💬"):
            st.info(note)
    _resolve(w, report, ev)
    for f in fees(ev.analysis):
        st.caption(f"Ligne de frais exclue du CSV (mais comptée dans le total) : {f.label} — {f.amount:.2f} €")
    with st.expander(f"Voir les {len(items)} article(s) lus"):
        st.dataframe(items_to_df(items), width="stretch", hide_index=True)

    # 2ᵉ facture : zone de dépôt affichée seulement si l'utilisateur le demande
    w["extra_on"] = st.checkbox("➕ Renforcer ce modèle avec une autre facture ? (facultatif)", value=bool(w.get("extra_on")),
                                key="wiz-extra-on", help="Le modèle est appliqué à 1 ou 2 autres factures du même "
                                                         "fournisseur : leurs points graves s'ajoutent aux contrôles.")
    extra = st.file_uploader("Autres factures du même fournisseur (1 ou 2)", type=list(SOURCE_EXTENSIONS[_source(w)]),
                             accept_multiple_files=True, key="wiz-extra") if w["extra_on"] else None
    w["extra"] = [WizardPdf(f.name, f.getvalue()) for f in (extra or [])][:2]
    for other in w["extra"]:
        if _source(w) == SOURCE_TABULAR:
            try:
                oev = _evaluate_other_tab(other.data, other.name, _json(mapping), _json(options), _match(w, proposal))
            except TabularError as exc:
                st.warning(f"{other.name} : {exc}")
                continue
        else:
            oev = _evaluate_other(other.data, _json(mapping), _json(options), _match(w, proposal))
        orep = quality_report(oev.analysis, printed_total=oev.total.value if oev.total else None, match=_match(w, proposal),
                              name=str(w.get("name", "")), own=own_identifiers(), templates=templates, replacing=True)
        serious = [c for c in orep.serious if c.key != "name"]
        with st.expander(f"{'⚠️' if serious else '✅'} {other.name} : {len(oev.items)} article(s)", expanded=bool(serious)):
            _show_report(QualityReport([c for c in orep.checks if c.key != "name"]))
        report.checks.extend(type(c)(f"extra-{c.key}", f"{other.name} · {c.label}", c.status, c.detail) for c in serious)
    w["extra_checks"] = [c for c in report.checks if c.key.startswith("extra-")]
    return report


def _step_save(w: dict, proposal: Proposal, ev: Evaluation, templates: dict, mapping: dict,
               options: dict) -> QualityReport:
    name = str(w.get("name", "")).strip()
    edit = w.get("edit", "")
    template = _base(w, templates)
    existing = _existing(w, templates)
    doc_now = load_json(DOC_FORMATS)
    if existing:  # fournisseur déjà enregistré : nouvelle version (par défaut quand on modifie) ou correction
        fix = _target_version(w, templates)  # 0 : aucune version de ce type de fichier à corriger
        kind = SOURCE_LABELS[_source(w)]
        modes = {SAVE_NEW: f"Nouvelle version v{next_version(doc_now, existing)} ({kind}) : " + (
                     f"la version actuelle v{fix} reste utilisable pour les anciennes factures" if fix else
                     "les versions de l'autre type de fichier restent inchangées")}
        if fix:
            modes[SAVE_FIX] = (f"Corriger la version v{fix} (elle est remplacée ; à choisir pour une erreur de lecture, "
                               "pas pour une nouvelle présentation des factures)")
        current = w.get("mode") if w.get("mode") in modes else (SAVE_NEW if edit else None)
        w["mode"] = st.radio(f"« {existing} » a déjà un modèle. Comment enregistrer ?", list(modes), format_func=modes.get,
                             index=list(modes).index(current) if current else None, key="wiz-mode")
        if w["mode"] == SAVE_NEW:
            w["version_label"] = st.text_input("Libellé de la nouvelle version (facultatif)", value=w.get("version_label", ""),
                                               placeholder="ex. factures depuis mars 2026", key="wiz-version-label")
        others = [k for k, t in templates.items() if t.get("supplier") == existing]
        st.caption("Versions enregistrées : " + " · ".join(
            f"{version_caption(templates[k], current=k == existing or bool(templates[k].get('current')))} "
            f"({SOURCE_LABELS[template_source(templates[k])]})" for k in others)
                   + ". Le logo est commun à toutes les versions.")
    else:
        w.pop("mode", None)
        if edit:
            st.info(f"Nouveau nom : un nouveau modèle « {name} » sera créé ; le modèle « {_supplier(edit, templates)} » reste inchangé.")
    c_vendor, c_type = st.columns(2)
    vendor = c_vendor.text_input(
        "Marque à utiliser si la désignation n'en contient pas (seulement si le fournisseur EST la marque)",
        value=w.get("vendor", template.get("default_vendor", "")), key="wiz-vendor")
    families = {f.type_key: f.name for f in families_from_docs(load_json("product_rules.json"), {}, {})}  # code -> nom affiché
    types = [NONE, *families]
    current = w.get("type", template.get("default_type") or NONE)
    dtype = c_type.selectbox("Famille de produits si rien ne la reconnaît", types, index=types.index(current) if current in types else 0,
                             format_func=lambda k: families.get(k, k), key="wiz-type",
                             help="Ex. « Shoes » pour un fournisseur de chaussures.")
    w["vendor"], w["type"] = vendor, dtype
    # contrôles recalculés ici (nom, remplacement confirmé) + points graves des factures supplémentaires de l'écran 5
    printed = w.get("printed", ev.total.value if ev.total else None) if "printed" in w else (ev.total.value if ev.total else None)
    report = _report(w, proposal, ev, templates, printed)
    report.checks.extend(w.get("extra_checks", []))
    # contrôles : information seulement ; seuls les prérequis techniques (nom, colonnes) empêchent l'enregistrement
    missing = [c.detail for c in report.prerequisites] + validate_table("modèle", mapping)
    to_check = [c for c in report.serious + report.warnings if c.key not in PREREQUISITE_KEYS]
    if to_check:
        st.info(_screens(w, f"**{len(to_check)} point(s) à vérifier** (détail à l'écran 5) : "
                + " · ".join(f"{c.label} — {c.detail}" for c in to_check)
                + "\n\nVous pouvez enregistrer quand même et améliorer le modèle plus tard avec « ✏️ Modifier ce modèle »."))
    else:
        st.success("Tous les contrôles sont au vert.")
    if missing:
        st.info("Avant d'enregistrer :\n\n" + "\n".join(f"- {m}" for m in missing))
    printed_label = w.get("printed_label", ev.total.label if ev.total else "")
    saved_options = {**options, **({"total_label": printed_label} if printed_label else {}),
                     "reference": {"lines": len(ev.items), "units": sum(i.qty for i in ev.items),
                                   **({"total": ev.total.value} if ev.total else {})}}
    if st.button("💾 Enregistrer le modèle", type="primary", disabled=bool(missing)):
        try:
            doc = load_json(DOC_FORMATS)
            sizes = "" if w.get("sizes", FR_SIZES) == FR_SIZES else w["sizes"]
            chart = "" if not sizes or w.get("chart", NONE) == NONE else w["chart"]
            today = date.today().isoformat()
            if existing and w.get("mode") == SAVE_FIX:  # correction : la version remplacée garde son libellé et sa date
                name, version, label, created = existing, _target_version(w, templates), "", ""
            elif existing:  # nouvelle version : les précédentes restent utilisables
                name, version, label, created = existing, next_version(doc, existing), str(w.get("version_label", "")), today
            else:  # nouveau fournisseur
                version, label, created = None, "", today
            notes = _notes(doc, name, version) if existing else "Créé avec l'assistant"
            kept = [n for n in notes.split("\n") if not n.startswith(TRACE_MARKS)]
            notes = "\n".join([*_trace_lines(w, ev, today), *kept])
            # n° de TVA de Wall Street ou d'un autre fournisseur : signalé à l'écran 5, jamais enregistré
            match = saved_match(_match(w, proposal), name=str(w.get("name", "")).strip(), own=own_identifiers(),
                                templates=templates, replacing=bool(existing))
            save_json(DOC_FORMATS, upsert_template(
                doc, name, mapping, match, notes=notes,
                size_system=sizes, size_chart=chart, default_vendor=vendor, default_type="" if dtype == NONE else dtype,
                options=saved_options, version=version, version_label=label, created=created,
            ))
        except (OSError, ValueError, StorageError) as exc:
            st.error(f"Enregistrement impossible : {exc}")
            return report
        log.info("Modèle « %s » (version %s) enregistré par l'assistant (%d articles lus sur la facture exemple, "
                 "%d point(s) à vérifier)", name, version or 1, len(ev.items), len(to_check))
        w["saved"], w["saved_version"] = name, version or 1
        st.rerun()
    return report


# lignes de notes propres à une version : jamais reprises par la version suivante (« ⚠️ FORCÉ » : ancien forçage
# supprimé, ces lignes restent dans les notes de leur version)
TRACE_MARKS = ("⚠️ FORCÉ", "✍️ ")


def _trace_lines(w: dict, ev: Evaluation, today: str) -> list[str]:
    """Lignes de notes qui tracent les corrections manuelles de cette version."""
    out: list[str] = []
    if w.get("units_fix") is not None:
        out.append(f"✍️ Total d'unités annoncé corrigé à la main le {today} : lu {ev.analysis.declared_units}, "
                   f"corrigé en {w['units_fix']}")
    if w.get("total") == OTHER_TOTAL and w.get("total_fix") is not None:
        out.append(f"✍️ Total HT saisi à la main le {today} : {float(w['total_fix']):.2f} €")
    if w.get("not_articles"):
        out.append(f"✍️ Lignes marquées « pas un article » le {today} : " + " ; ".join(w["not_articles"]))
    return out


def _notes(doc: dict, name: str, version: int) -> str:
    """Notes d'une version : celles de la version remplacée, sinon celles de la version actuelle du fournisseur."""
    rows = [f for f in doc.get("formats", []) if str(f.get("name", "")).strip().lower() == name.lower() and f.get("table")]
    same = [f for f in rows if entry_version(f) == version]
    return str((same or rows or [{}])[-1].get("notes", "") or "")


def _escape_hatch(w: dict, proposal: Optional[Proposal], ev: Optional[Evaluation], report: Optional[QualityReport],
                  mapping: dict, options: dict) -> None:
    """« 🆘 Je n'y arrive pas » : dossier de diagnostic à envoyer à l'administrateur."""
    pdf: Optional[WizardPdf] = w.get("pdf")
    with st.expander("🆘 Je n'y arrive pas : envoyer un dossier à l'administrateur"):
        if pdf is None or ev is None:
            st.caption("Déposez d'abord une facture.")
            return
        st.caption("Téléchargez ce dossier et envoyez-le par e-mail à l'administrateur : il contient ce que l'application a lu.")
        anonymize = st.checkbox("Anonymiser (lettres brouillées sauf en-têtes et références)", key="wiz-anon")
        with_pdf = st.checkbox("Joindre la facture", key="wiz-pdf", disabled=anonymize)
        if st.button("Préparer le dossier", key="wiz-bundle-make"):
            header = (w.get("header") or (proposal.header if proposal else None))
            images = {}
            if header is not None and not anonymize and _source(w) == SOURCE_PDF:
                boxes = tuple((c.label, c.x0, c.x1, (w.get("fields") or {}).get(c.label) or None) for c in _columns(w, proposal))
                png = _page_png(pdf.data, header.page, boxes, header_box(ev.analysis.pages, header),
                                item_tops(ev.analysis.table_trace, header.page))
                if png:
                    images[header.page] = png
            choices = {"Étape": STEPS[w.get("step", 1) - 1], "Nom": w.get("name", ""), "N° de TVA": _match(w, proposal),
                       "Total HT choisi": w.get("total", ""), "Tailles": w.get("sizes", ""), "Modification de": w.get("edit", "")}
            w["bundle"] = build_bundle(
                pages=ev.analysis.pages, trace=ev.analysis.table_trace, template={"table": mapping, **options},
                report=report.text() if report else "", choices=choices, file_name=pdf.name,
                pdf_bytes=pdf.data if with_pdf else None, page_images=images, anonymize=anonymize,
            )
        if w.get("bundle"):
            st.download_button("📦 Télécharger le dossier de diagnostic", w["bundle"], file_name="diagnostic_modele.zip",
                               mime="application/zip", key="wiz-bundle-dl")


# ----------------------------- Assistant -----------------------------
@st.cache_data(show_spinner=False)
def _icon(source: str) -> bytes:
    """Pictogramme du type de modèle en tête de l'assistant (converter/logos.py : action_icon)."""
    return action_icon(ICON_TABULAR if source == SOURCE_TABULAR else ICON_PDF)


def render_wizard(on_exit: Callable[[], None], on_use: Callable[[str, Optional[WizardPdf]], None]) -> None:
    """Affiche l'assistant. `on_exit` : retour à la grille des modèles ; `on_use(nom, facture)` : ouvre le modèle avec cette facture."""
    w = _wiz()
    profiles, templates, _ = load_formats()
    c_icon, c_title, c_back = st.columns([0.6, 4, 1.4], vertical_alignment="center")
    c_icon.image(_icon(_source(w)), width="stretch")  # pictogramme du type de modèle (rouge PDF, vert tableur)
    kind = SOURCE_LABELS[_source(w)]
    if w.get("edit") and w["edit"] in templates and not _layout_base(w, templates):  # premier modèle de ce type
        c_title.subheader(f"➕ Créer le modèle {kind} de « {_supplier(w['edit'], templates)} »")
    else:
        c_title.subheader(f"✏️ Modifier le modèle « {w['edit']} » ({kind})" if w.get("edit") else f"➕ Créer un modèle de facture {kind}")
    c_back.button("← Retour aux modèles", width="stretch", on_click=on_exit, key="wiz-exit")

    if w.get("saved"):
        version = w.get("saved_version", 1)
        st.success(f"Modèle « {w['saved']} »" + (f", version v{version}," if version > 1 else "")
                   + " enregistré ✅ Il apparaît sur l'accueil." + (" Les versions précédentes restent utilisables." if version > 1 else ""))
        st.button("Utiliser ce modèle maintenant avec cette facture", type="primary", on_click=on_use, args=(w["saved"], w.get("pdf")))
        return

    step = w.get("step", 1)
    steps = _steps(w)
    if step not in steps:  # tableur ouvert sur l'écran 2 (ex. « nouvelle version ») : écran suivant
        step = w["step"] = next((s for s in steps if s > step), steps[-1])
    tab = _source(w) == SOURCE_TABULAR
    label = TAB_STEP_1 if tab and step == 1 else STEPS[step - 1]
    st.progress(_screen_no(w, step) / len(steps), text=f"Étape {_screen_no(w, step)} sur {len(steps)} · {label}")
    pdf: Optional[WizardPdf] = w.get("pdf")
    if step == 1 or pdf is None:
        if tab:
            _step_file_tab(w, templates, on_use)
        else:
            _step_pdf(w, profiles, templates, on_use)
        _escape_hatch(w, None, None, None, {}, {})
        return

    own = tuple(own_identifiers())
    header: Optional[int] = None
    settings: dict = {}  # réglages enregistrés d'un modèle tableur (feuille, ligne d'en-tête, signature…)
    if tab:
        try:
            table = _table(*_tab_args(w))
        except TabularError as exc:
            st.error(str(exc))
            st.button("← Revenir à l'écran 1", on_click=_go, args=(1,))
            return
        header = _tab_header(w, table, templates)
        proposal = _propose_tab(*_tab_args(w), header, own)
        a = proposal.analysis or Analysis(text=table.text)
        settings = tabular_settings(table, header) if header is not None else {"source": SOURCE_TABULAR}
        w.setdefault("name", _supplier(w["edit"], templates) if w.get("edit") else proposal.supplier_name)  # écran 1 sauté
        with st.expander(f"📄 Aperçu du fichier « {pdf.name} »", expanded=True):  # rappel permanent, refermable
            _tab_preview(table, header)
    else:
        a = _read(pdf.data, profiles, templates)
        proposal = _propose(pdf.data, profiles, templates, own)

    def measure(m: dict, o: dict) -> Evaluation:
        """Le modèle en cours appliqué à la facture exemple (PDF ou tableur)."""
        if tab:
            return _evaluate_tab(*_tab_args(w), header or 0, _json(m), _json({**o, **settings}), _match(w, proposal))
        return _evaluate(pdf.data, profiles, templates, _json(m), _json(o), _match(w, proposal))

    if proposal.problem and not proposal.items and not w.get("columns"):
        st.error(proposal.problem)
    _init_edit(w, proposal, templates)
    mapping, errors = _mapping(w, proposal)
    raw_descriptions: list[str] = []
    if step >= 4:  # motif de taille : choix de l'écran 4 pris en compte dès ce passage, sinon celui du modèle ou proposé
        raw_options = {k: v for k, v in _options(w, proposal, templates).items() if k != "size_pattern"}
        raw = measure(mapping, raw_options)
        raw_descriptions = [i.description for i in raw.items]
        if step == 4 and "wiz-size-pattern" in st.session_state:
            w["size_pattern"] = st.session_state["wiz-size-pattern"]
        elif "size_pattern" not in w:
            w["size_pattern"] = _layout_base(w, templates).get("size_pattern") or suggest_size_pattern(raw_descriptions)
    options = {**_options(w, proposal, templates), **settings}
    ev = measure(mapping, options)
    report: Optional[QualityReport] = None

    if step == 2:
        _step_supplier(w, proposal, a, templates)
    elif step == 3:
        _step_table(w, proposal, ev, pdf, table if tab else None, header)
    elif step == 4:
        _step_sizes(w, ev, templates, raw_descriptions)
    elif step == 5:
        report = _step_check(w, proposal, ev, templates, mapping, options)
    elif step == 6:
        report = _step_save(w, proposal, ev, templates, mapping, options)

    c_prev, _, c_next = st.columns([1, 3, 1])
    if step > 1:
        c_prev.button("← Précédent", width="stretch", on_click=_go, args=(_neighbour(w, step, -1),), key="wiz-prev")
    if step != steps[-1]:
        blocked = (step == 2 and not str(w.get("name", "")).strip()) or (step == 3 and bool(errors))
        c_next.button("Suivant →", type="primary", width="stretch", on_click=_go, args=(_neighbour(w, step, 1),),
                      key="wiz-next", disabled=blocked)
    _escape_hatch(w, proposal, ev, report, mapping, options)
