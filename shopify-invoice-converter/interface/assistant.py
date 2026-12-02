"""Assistant « Créer un nouveau modèle » (et « Modifier ce modèle ») : 6 écrans en langage simple.

1 Facture exemple → 2 Fournisseur → 3 Tableau des articles → 4 Tailles → 5 Vérification → 6 Enregistrement.
Toute la logique est pure, dans converter/ : proposition (template_builder), contrôles (quality), identifiants
(identifiers), aperçu (page_image), dossier de diagnostic (diagnostic_bundle). Ici : uniquement l'affichage et l'état
de l'assistant, gardé dans st.session_state["wiz"]. Enregistrement par save_json (JSON local ou Google Sheet).
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date
from typing import Callable, Optional

import pandas as pd
import streamlit as st

from converter.analysis import AUTO, METHOD_TEMPLATE, Analysis, analyze
from converter.diagnostic_bundle import build_bundle
from converter.formats import entry_version, next_version, normalize_label, upsert_template, validate_table, version_caption
from converter.identifiers import KIND_DOMAIN, KIND_SIREN, find_identifiers
from converter.models import items_to_df
from converter.normalizer import color_reads
from converter.page_image import ColumnBox, render_page
from converter.quality import (
    ACTION_FORCE, ACTION_HEADER, ACTION_NAME, ACTION_NOT_ARTICLE, ACTION_SUPPLIER, ACTION_TABLE, ACTION_TOTAL, ACTION_UNITS,
    MIN_JUSTIFICATION, PRINTED_DATA_WARNINGS, STATUS_BLOCKING, QualityReport, column_doubts, fees, forced_entry,
    not_article_label, orphan_lines, quality_report,
)
from converter.sizes import (
    DOC_SIZES, SIZE_PATTERNS, SIZE_SYSTEMS, chart_names, charts_from_doc, preview_sizes, size_pattern_label, suggest_size_pattern,
)
from converter.table_parser import ROLE_ITEM, mapping_targets
from converter.template_builder import (
    ColumnInfo, Evaluation, Proposal, columns_for_header, evaluate, evaluate_pdf, header_box, item_tops, propose_template,
)

from stockage.config import load_formats, load_json, own_identifiers, save_json
from stockage.fiches_config import families_from_docs
from stockage.sources import DOC_FORMATS, DOC_RULES, StorageError

from .theme import mark_columns

log = logging.getLogger("converter.wizard")

STEPS = ["Facture exemple", "Fournisseur", "Tableau des articles", "Tailles", "Vérification", "Enregistrement"]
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


@st.cache_data(show_spinner=False, max_entries=16)
def _page_png(pdf_bytes: bytes, page: int, boxes: tuple, header: Optional[tuple], items: tuple) -> Optional[bytes]:
    return render_page(pdf_bytes, page, [ColumnBox(*b) for b in boxes], header, items)


# ----------------------------- État -----------------------------
def start_wizard(edit: str = "", pdf: Optional[WizardPdf] = None, version_label: str = "") -> None:
    """Ouvre l'assistant (création, ou modification du modèle `edit`, éventuellement avec une facture déjà déposée).

    `version_label` : libellé proposé à l'écran 6 pour la nouvelle version (modifiable, ignoré pour une correction).
    """
    st.session_state["wiz"] = {"step": 2 if pdf else 1, "edit": edit, "pdf": pdf, "extra": []}
    if version_label:
        st.session_state["wiz"]["version_label"] = version_label


def _wiz() -> dict:
    return st.session_state.setdefault("wiz", {"step": 1, "edit": "", "pdf": None, "extra": []})


def _go(step: int) -> None:
    _wiz()["step"] = step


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
              for f, labels in grouped.items() if len(labels) > 1 and f not in MULTI_OK]
    mapping = {f: " + ".join(labels) for f, labels in grouped.items()}
    errors += validate_table("modèle", mapping)
    return mapping, errors


READING_OPTIONS = ("page_break_labels", "ignore_lines", "size_layout", "sku_prefix", "decimal", "item_layout", "size_pattern",
                   "single_word")


def _options(w: dict, proposal: Proposal, templates: dict) -> dict:
    """Options de lecture : celles du modèle modifié, sinon celles proposées (report de page, lignes ignorées),
    tant que l'en-tête proposé est gardé ; puis les choix faits dans l'assistant : motif de taille (écran 4) et lignes
    marquées « pas un article » (écran 5)."""
    if w.get("columns"):
        options: dict = {}
    else:
        source = templates.get(w.get("edit", ""), {}) if w.get("edit") else proposal.options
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
    template = templates.get(w.get("edit", ""))
    if not template or "fields" in w:
        return
    targets = {normalize_label(t): f for f, label in template["table"].items() for t in mapping_targets(f, label)}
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
    """Version corrigée par « Corriger » : celle ouverte dans l'assistant si c'est le même fournisseur, sinon l'actuelle."""
    existing = _existing(w, templates)
    edit = w.get("edit", "")
    if edit in templates and _supplier(edit, templates) == _supplier(existing or "", templates):
        return int(templates[edit].get("version", 1))
    return int(templates.get(existing or "", {}).get("version", 1))


def _match(w: dict, proposal: Proposal) -> str:
    choice = w.get("vat", proposal.match or NO_VAT)
    if choice == OTHER_VAT:
        return str(w.get("vat_other", "")).strip()
    return "" if choice == NO_VAT else choice


# ----------------------------- Écrans -----------------------------
def _step_pdf(w: dict, profiles: dict, templates: dict, on_use: Callable[[str, Optional[WizardPdf]], None]) -> None:
    st.markdown("Déposez une facture **récente** de ce fournisseur : le PDF d'origine reçu par e-mail (pas un scan). "
                "Idéalement une facture avec plusieurs articles et des tailles.")
    up = st.file_uploader("Facture exemple (PDF)", type=["pdf"], key="wiz-upload")
    if up is not None:
        w["pdf"] = WizardPdf(up.name, up.getvalue())
        for key in ("fields", "columns", "vat", "vat_other", "name", "total", "sizes", "chart", "mode", "version_label", "extra",
                    "size_pattern", "not_articles", "units_fix", "total_fix", "force", "single_word"):
            w.pop(key, None)
    pdf: Optional[WizardPdf] = w.get("pdf")
    if pdf is None:
        return
    a = _read(pdf.data, profiles, templates)
    if not a.pages or sum(len(line.words) for page in a.pages for line in page) < 20:
        st.error("Ce PDF est une image : il ne contient pas de texte lisible. Demandez au fournisseur la facture PDF d'origine.")
        return
    known = [c.name for c in a.candidates if c.method == METHOD_TEMPLATE and c.supplier_match]
    if known and not w.get("edit"):
        name = known[0]
        st.warning(f"Cette facture vient de **{_supplier(name, templates)}**, qui a déjà un modèle.")
        c1, c2, c3 = st.columns(3)
        c1.button("Utiliser ce modèle", type="primary", width="stretch", on_click=on_use, args=(name, pdf))
        if c2.button("Le modifier (nouvelle version ou correction)", width="stretch"):
            start_wizard(name, pdf)
            st.rerun()
        if c3.button("Créer quand même un nouveau modèle", width="stretch"):
            _go(2)
            st.rerun()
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
    if w["vat"] == NO_VAT:
        st.warning("Sans ce n°, l'application ne pourra pas vérifier qu'un PDF vient bien de ce fournisseur.")
    for i in ours:
        st.caption(f"⊘ {i.value} : numéro de TVA Wall Street retrouvé (ce n'est pas celui du fournisseur), il n'est pas proposé.")
    st.caption("🖼️ Logo : envoyez l'image à l'administrateur pour qu'il l'ajoute. En attendant, la carte affiche les initiales.")


def _step_table(w: dict, proposal: Proposal, ev: Evaluation, pdf: WizardPdf) -> None:
    columns = _columns(w, proposal)
    fields = w.setdefault("fields", {c.label: (c.field or "") for c in columns})
    header = w.get("header") or proposal.header
    if header is not None:
        boxes = tuple((c.label, c.x0, c.x1, fields.get(c.label) or None) for c in columns)
        png = _page_png(pdf.data, header.page, boxes, header_box(ev.analysis.pages, header),
                        item_tops(ev.analysis.table_trace, header.page))
        if png:
            st.image(png, caption=f"Page {header.page} : en-tête encadré en rouge, une couleur par colonne utilisée, "
                                  "articles lus soulignés en vert.", width="stretch")
    st.markdown("**Pour chaque colonne de la facture, dites ce qu'elle contient.** Les exemples sont lus sous l'en-tête, "
                "découpés exactement comme à la lecture : si une colonne avale le début de sa voisine (« PCBL MMPYBM » "
                "au lieu de « PCBL »), cochez « Un seul mot ».")
    cells = ev.analysis.table_trace.cells if ev.analysis.table_trace else []
    single = set(ev.options.get("single_word", []))
    doubts = column_doubts(cells, ev.mapping, color_reads(load_json(DOC_RULES)) if "color" in ev.mapping else None)
    locked = ["Colonne de la facture", "Exemples lus", "Découpage"]
    df = pd.DataFrame([{"Colonne de la facture": c.label, "Exemples lus": " · ".join(_examples(cells, c)),
                        "Ce qu'elle contient": FIELD_CHOICES.get(fields.get(c.label, ""), FIELD_CHOICES[""]),
                        "Un seul mot": c.label in single,
                        "Découpage": f"⚠️ {doubts[c.label]}" if c.label in doubts else ""} for c in columns])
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
    w["single_word"] = [r["Colonne de la facture"] for _, r in edited.iterrows() if r["Un seul mot"]]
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
        st.caption(f"Les tailles sont lues dans la colonne « {ev.mapping['size']} » (écran 3) : elles passent avant celles "
                   "du nom du produit. Une ligne sans taille dans cette colonne garde la taille trouvée dans le nom.")
    if not _has_sizes(ev):
        st.info("Aucune taille n'a été trouvée sur cette facture." + ("" if w["size_pattern"] else " Si la taille est écrite dans "
                "le nom du produit (ex. « M07 »), choisissez ci-dessus comment elle est écrite."))
    else:
        examples = list(dict.fromkeys(i.size for i in ev.items if i.size))[:8]
        st.markdown(f"Tailles lues sur la facture : **{', '.join(examples)}**")
    systems = [FR_SIZES, *SIZE_SYSTEMS]
    default = w.get("sizes", template.get("size_system") or FR_SIZES)
    w["sizes"] = st.radio("Ces tailles sont en :", systems, index=systems.index(default) if default in systems else 0, horizontal=True)
    charts = [NONE, *chart_names(load_json(DOC_SIZES))]
    default = w.get("chart", template.get("size_chart") or NONE)
    w["chart"] = st.selectbox(
        "Tableau de conversion à utiliser quand le type de produit n'est pas reconnu", charts,
        index=charts.index(default) if default in charts else 0, disabled=w["sizes"] == FR_SIZES,
        help="Ex. « Chaussures » pour un fournisseur de chaussures.",
    )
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
    known = templates.get(w.get("edit", ""), {}).get("total_label", "")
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
    return quality_report(ev.analysis, printed_total=printed, match=_match(w, proposal), name=name,
                          own=own_identifiers(), templates=templates, replacing=replacing, declared_units=w.get("units_fix"),
                          mapping=ev.mapping, colors=color_reads(load_json(DOC_RULES)))


def _show_report(report: QualityReport) -> None:
    for c in report.checks:
        text = f"{c.icon} **{c.label}** — {c.detail}" if c.detail else f"{c.icon} **{c.label}**"
        (st.error if c.status == STATUS_BLOCKING else st.markdown)(text)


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
    """Aucune impasse : sous chaque contrôle bloquant, ce que l'utilisateur peut faire pour le lever."""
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
    if not report.blocking:
        return
    st.markdown("**🛠️ Pour débloquer l'enregistrement :**")
    for c in report.blocking:
        with st.container(border=True):
            st.markdown(f"⛔ **{c.label}** — {c.detail}")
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
                st.button("Revoir les colonnes et l'en-tête (écran 3)", key=f"wiz-goto3-{c.key}", on_click=_go, args=(3,))
            if ACTION_SUPPLIER in acts:
                st.button("Revoir le n° de TVA (écran 2)", key=f"wiz-goto2-{c.key}", on_click=_go, args=(2,))
            if ACTION_NAME in acts:
                st.caption("Changez le nom (écran 2), ou choisissez « nouvelle version » ou « correction » à l'écran 6.")
            if ACTION_FORCE in acts:
                st.caption("En dernier recours : enregistrement forcé à l'écran 6, avec une justification écrite et tracée.")


def _step_check(w: dict, proposal: Proposal, ev: Evaluation, templates: dict, mapping: dict, options: dict) -> QualityReport:
    printed, label = _total_choice(w, proposal, ev, templates)
    w["printed"], w["printed_label"] = printed, label
    report = _report(w, proposal, ev, templates, printed)
    items = ev.items
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Articles", len(items))
    m2.metric("Unités", sum(i.qty for i in items))
    m3.metric("Total des lignes", f"{sum((i.total or 0) for i in items):,.2f} €".replace(",", " "))
    pages = {lt.page for lt in (ev.analysis.table_trace.lines if ev.analysis.table_trace else []) if lt.role == "article"}
    m4.metric("Pages lues", f"{len(pages)} / {len(ev.analysis.pages)}")
    _show_report(report)
    _resolve(w, report, ev)
    for f in fees(ev.analysis):
        st.caption(f"Ligne de frais exclue du CSV (mais comptée dans le total) : {f.label} — {f.amount:.2f} €")
    with st.expander(f"Voir les {len(items)} article(s) lus"):
        st.dataframe(items_to_df(items), width="stretch", hide_index=True)

    st.markdown("**➕ Confirmez avec une 2ᵉ facture de ce fournisseur (recommandé)**")
    extra = st.file_uploader("Autres factures du même fournisseur (1 ou 2)", type=["pdf"], accept_multiple_files=True, key="wiz-extra")
    w["extra"] = [WizardPdf(f.name, f.getvalue()) for f in (extra or [])][:2]
    for other in w["extra"]:
        oev = _evaluate_other(other.data, _json(mapping), _json(options), _match(w, proposal))
        orep = quality_report(oev.analysis, printed_total=oev.total.value if oev.total else None, match=_match(w, proposal),
                              name=str(w.get("name", "")), own=own_identifiers(), templates=templates, replacing=True)
        blocking = [c for c in orep.blocking if c.key != "name"]
        with st.expander(f"{'⛔' if blocking else '✅'} {other.name} : {len(oev.items)} article(s)", expanded=bool(blocking)):
            _show_report(QualityReport([c for c in orep.checks if c.key != "name"]))
        report.checks.extend(type(c)(f"extra-{c.key}", f"{other.name} · {c.label}", c.status, c.detail) for c in blocking)
    w["extra_blocking"] = [c for c in report.checks if c.key.startswith("extra-")]
    return report


def _step_save(w: dict, proposal: Proposal, ev: Evaluation, templates: dict, mapping: dict,
               options: dict) -> QualityReport:
    name = str(w.get("name", "")).strip()
    edit = w.get("edit", "")
    template = _base(w, templates)
    existing = _existing(w, templates)
    doc_now = load_json(DOC_FORMATS)
    if existing:  # fournisseur déjà enregistré : nouvelle version (par défaut quand on modifie) ou correction
        fix = _target_version(w, templates)
        modes = {SAVE_NEW: f"Nouvelle version v{next_version(doc_now, existing)} : la version actuelle "
                           f"v{templates[existing].get('version', 1)} reste utilisable pour les anciennes factures",
                 SAVE_FIX: f"Corriger la version v{fix} (elle est remplacée ; à choisir pour une erreur de lecture, "
                           "pas pour une nouvelle présentation des factures)"}
        current = w.get("mode") if w.get("mode") in modes else (SAVE_NEW if edit else None)
        w["mode"] = st.radio(f"« {existing} » a déjà un modèle. Comment enregistrer ?", list(modes), format_func=modes.get,
                             index=list(modes).index(current) if current else None, key="wiz-mode")
        if w["mode"] == SAVE_NEW:
            w["version_label"] = st.text_input("Libellé de la nouvelle version (facultatif)", value=w.get("version_label", ""),
                                               placeholder="ex. factures depuis mars 2026", key="wiz-version-label")
        others = [k for k, t in templates.items() if t.get("supplier") == existing]
        st.caption("Versions enregistrées : " + " · ".join(version_caption(templates[k], current=k == existing) for k in others)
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
    # contrôles recalculés ici (nom, remplacement confirmé) + blocages des factures supplémentaires de l'écran 5
    printed = w.get("printed", ev.total.value if ev.total else None) if "printed" in w else (ev.total.value if ev.total else None)
    report = _report(w, proposal, ev, templates, printed)
    report.checks.extend(w.get("extra_blocking", []))
    blocking = report.blocking
    forced: list[str] = []
    if blocking:
        st.error("Enregistrement bloqué par ces contrôles. Chacun propose une solution à l'écran 5 (« Pour débloquer ») :\n\n" +
                 "\n".join(f"- {c.label} — {c.detail}" for c in blocking))
        forced = _force(w, report)
    else:
        st.success("Tous les contrôles bloquants sont passés." + (f" {len(report.warnings)} avertissement(s) à l'écran 5." if report.warnings else ""))
    printed_label = w.get("printed_label", ev.total.label if ev.total else "")
    saved_options = {**options, **({"total_label": printed_label} if printed_label else {}),
                     "reference": {"lines": len(ev.items), "units": sum(i.qty for i in ev.items),
                                   **({"total": ev.total.value} if ev.total else {})}}
    if forced:
        saved_options["forced_checks"] = forced
    if st.button("💾 Enregistrer le modèle" + (" malgré les contrôles forcés" if forced else ""), type="primary",
                 disabled=bool(blocking) and not forced):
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
            notes = "\n".join([*_trace_lines(w, ev, forced, today), *kept])
            save_json(DOC_FORMATS, upsert_template(
                doc, name, mapping, _match(w, proposal), notes=notes,
                size_system=sizes, size_chart=chart, default_vendor=vendor, default_type="" if dtype == NONE else dtype,
                options=saved_options, version=version, version_label=label, created=created,
            ))
        except (OSError, ValueError, StorageError) as exc:
            st.error(f"Enregistrement impossible : {exc}")
            return report
        log.info("Modèle « %s » (version %s) enregistré par l'assistant (%d articles lus sur la facture exemple)%s",
                 name, version or 1, len(ev.items), f" — FORCÉ : {' | '.join(forced)}" if forced else "")
        w["saved"], w["saved_version"] = name, version or 1
        st.rerun()
    return report


TRACE_MARKS = ("⚠️ FORCÉ", "✍️ ")  # lignes de notes propres à une version : jamais reprises par la version suivante


def _force(w: dict, report: QualityReport) -> list[str]:
    """Dernier recours : forçage explicite. Chaque contrôle coché, une justification écrite (MIN_JUSTIFICATION caractères
    au moins) et un prénom ; renvoie les traces à enregistrer (vide tant que ce n'est pas complet)."""
    if not report.can_force:
        st.caption("Ces contrôles ne peuvent pas être forcés (n° de TVA, nom du modèle ou aucun article lu) : "
                   "corrigez-les aux écrans précédents.")
        return []
    with st.expander("⚠️ Dernier recours : enregistrer malgré ces contrôles (forçage)"):
        st.warning("Le modèle sera marqué « forcé » : la raison sera écrite dans ses notes et rappelée à chaque facture "
                   "lue avec ce modèle. À n'utiliser que si la facture elle-même est fausse ou inhabituelle.")
        picks = [c for c in report.blocking if st.checkbox(f"Je force « {c.label} » — {c.detail}", key=f"wiz-force-{c.key}")]
        why = st.text_area("Pourquoi ce contrôle est-il faux sur cette facture ? (obligatoire)", key="wiz-force-why",
                           placeholder="ex. la facture annonce 50 unités mais 2 paires ont été annulées à la main")
        who = st.text_input("Votre prénom (obligatoire)", key="wiz-force-who")
        if len(picks) < len(report.blocking) or len(why.strip()) < MIN_JUSTIFICATION or not who.strip():
            st.caption(f"Pour forcer : cochez chaque contrôle, écrivez au moins {MIN_JUSTIFICATION} caractères d'explication "
                       "et votre prénom.")
            return []
        today = date.today().isoformat()
        return [forced_entry(c, why, who, today) for c in picks]


def _trace_lines(w: dict, ev: Evaluation, forced: list[str], today: str) -> list[str]:
    """Lignes de notes qui tracent les corrections manuelles et les forçages de cette version."""
    out = [f"⚠️ FORCÉ le {today} : {f}" for f in forced]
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
        with_pdf = st.checkbox("Joindre la facture PDF", key="wiz-pdf", disabled=anonymize)
        if st.button("Préparer le dossier", key="wiz-bundle-make"):
            header = (w.get("header") or (proposal.header if proposal else None))
            images = {}
            if header is not None and not anonymize:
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
def render_wizard(on_exit: Callable[[], None], on_use: Callable[[str, Optional[WizardPdf]], None]) -> None:
    """Affiche l'assistant. `on_exit` : retour à la grille des modèles ; `on_use(nom, facture)` : ouvre le modèle avec cette facture."""
    w = _wiz()
    profiles, templates, _ = load_formats()
    c_title, c_back = st.columns([4, 1.4], vertical_alignment="center")
    c_title.subheader(f"✏️ Modifier le modèle « {w['edit']} »" if w.get("edit") else "➕ Créer un modèle de facture")
    c_back.button("← Retour aux modèles", width="stretch", on_click=on_exit, key="wiz-exit")

    if w.get("saved"):
        version = w.get("saved_version", 1)
        st.success(f"Modèle « {w['saved']} »" + (f", version v{version}," if version > 1 else "")
                   + " enregistré ✅ Il apparaît sur l'accueil." + (" Les versions précédentes restent utilisables." if version > 1 else ""))
        st.button("Utiliser ce modèle maintenant avec cette facture", type="primary", on_click=on_use, args=(w["saved"], w.get("pdf")))
        return

    step = w.get("step", 1)
    st.progress(step / len(STEPS), text=f"Étape {step} sur {len(STEPS)} · {STEPS[step - 1]}")
    pdf: Optional[WizardPdf] = w.get("pdf")
    if step == 1 or pdf is None:
        _step_pdf(w, profiles, templates, on_use)
        _escape_hatch(w, None, None, None, {}, {})
        return

    own = tuple(own_identifiers())
    a = _read(pdf.data, profiles, templates)
    proposal = _propose(pdf.data, profiles, templates, own)
    if proposal.problem and not proposal.items and not w.get("columns"):
        st.error(proposal.problem)
    _init_edit(w, proposal, templates)
    mapping, errors = _mapping(w, proposal)
    raw_descriptions: list[str] = []
    if step >= 4:  # motif de taille : choix de l'écran 4 pris en compte dès ce passage, sinon celui du modèle ou proposé
        raw_options = {k: v for k, v in _options(w, proposal, templates).items() if k != "size_pattern"}
        raw = _evaluate(pdf.data, profiles, templates, _json(mapping), _json(raw_options), _match(w, proposal))
        raw_descriptions = [i.description for i in raw.items]
        if step == 4 and "wiz-size-pattern" in st.session_state:
            w["size_pattern"] = st.session_state["wiz-size-pattern"]
        elif "size_pattern" not in w:
            w["size_pattern"] = _base(w, templates).get("size_pattern") or suggest_size_pattern(raw_descriptions)
    options = _options(w, proposal, templates)
    ev = _evaluate(pdf.data, profiles, templates, _json(mapping), _json(options), _match(w, proposal))
    report: Optional[QualityReport] = None

    if step == 2:
        _step_supplier(w, proposal, a, templates)
    elif step == 3:
        _step_table(w, proposal, ev, pdf)
    elif step == 4:
        _step_sizes(w, ev, templates, raw_descriptions)
    elif step == 5:
        report = _step_check(w, proposal, ev, templates, mapping, options)
    elif step == 6:
        report = _step_save(w, proposal, ev, templates, mapping, options)

    c_prev, _, c_next = st.columns([1, 3, 1])
    if step > 1:
        c_prev.button("← Précédent", width="stretch", on_click=_go, args=(step - 1,), key="wiz-prev")
    if step < len(STEPS):
        blocked = (step == 2 and not str(w.get("name", "")).strip()) or (step == 3 and bool(errors))
        c_next.button("Suivant →", type="primary", width="stretch", on_click=_go, args=(step + 1,), key="wiz-next", disabled=blocked)
    _escape_hatch(w, proposal, ev, report, mapping, options)
