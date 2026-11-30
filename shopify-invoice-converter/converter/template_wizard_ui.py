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
from typing import Callable, Optional

import pandas as pd
import streamlit as st

from .analysis import AUTO, METHOD_TEMPLATE, Analysis, analyze
from .config import load_formats, load_json, own_identifiers, save_json
from .diagnostic_bundle import build_bundle
from .formats import normalize_label, upsert_template, validate_table
from .identifiers import KIND_DOMAIN, KIND_SIREN, find_identifiers
from .models import items_to_df
from .page_image import ColumnBox, render_page
from .quality import STATUS_BLOCKING, QualityReport, fees, quality_report
from .sizes import DOC_SIZES, SIZE_SYSTEMS, chart_names
from .storage import DOC_FORMATS, StorageError
from .table_parser import mapping_targets
from .template_builder import (
    ColumnInfo, Evaluation, Proposal, columns_for_header, evaluate, evaluate_pdf, header_box, item_tops, propose_template,
)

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
    "sizes": "Tailles et quantités",
    "barcode": "Code-barres",
}
_LABEL_TO_FIELD = {v: k for k, v in FIELD_CHOICES.items()}
MULTI_OK = ("description", "sku")  # champs qui peuvent réunir plusieurs colonnes (« Produit + Couleur »)
NO_VAT, OTHER_VAT = "Pas de n° de TVA sur ses factures", "Autre (saisir)"
NO_TOTAL = "Aucun total HT sur cette facture"
FR_SIZES = "FR / EU (aucune conversion)"
NONE = "—"


@dataclass(frozen=True)
class WizardPdf:
    name: str
    data: bytes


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
def start_wizard(edit: str = "", pdf: Optional[WizardPdf] = None) -> None:
    """Ouvre l'assistant (création, ou modification du modèle `edit`, éventuellement avec une facture déjà déposée)."""
    st.session_state["wiz"] = {"step": 2 if pdf else 1, "edit": edit, "pdf": pdf, "extra": []}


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


READING_OPTIONS = ("page_break_labels", "ignore_lines", "size_layout", "sku_prefix", "decimal", "item_layout")


def _options(w: dict, proposal: Proposal, templates: dict) -> dict:
    """Options de lecture : celles du modèle modifié, sinon celles proposées (report de page, lignes ignorées),
    tant que l'en-tête proposé est gardé."""
    if w.get("columns"):
        return {}
    source = templates.get(w.get("edit", ""), {}) if w.get("edit") else proposal.options
    return {k: v for k, v in source.items() if k in READING_OPTIONS}


def _init_edit(w: dict, proposal: Proposal, templates: dict) -> None:
    """Modification d'un modèle : colonnes pré-remplies d'après son `table` (libellés identiques), sinon la proposition."""
    template = templates.get(w.get("edit", ""))
    if not template or "fields" in w:
        return
    targets = {normalize_label(t): f for f, label in template["table"].items() for t in mapping_targets(f, label)}
    w["fields"] = {c.label: targets.get(normalize_label(c.label), c.field or "") for c in proposal.columns}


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
        for key in ("fields", "columns", "vat", "vat_other", "name", "total", "sizes", "chart", "replace", "extra"):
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
        st.warning(f"Cette facture vient de **{name}**, qui a déjà un modèle.")
        c1, c2, c3 = st.columns(3)
        c1.button("Utiliser ce modèle", type="primary", width="stretch", on_click=on_use, args=(name, pdf))
        if c2.button("Le modifier", width="stretch"):
            start_wizard(name, pdf)
            st.rerun()
        if c3.button("Créer quand même un nouveau modèle", width="stretch"):
            _go(2)
            st.rerun()
        return
    st.button("Continuer →", type="primary", on_click=_go, args=(2,))


def _step_supplier(w: dict, proposal: Proposal, a: Analysis, templates: dict) -> None:
    edit = w.get("edit", "")
    default_name = edit or proposal.supplier_name
    w["name"] = st.text_input("Nom du fournisseur", value=w.get("name", default_name), placeholder="ex. Adidas",
                              help="Le nom affiché sur la carte de l'accueil.")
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
        st.caption(f"⊘ {i.value} : c'est le nôtre (Wall Street Skateshop), il n'est pas proposé.")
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
    st.markdown("**Pour chaque colonne de la facture, dites ce qu'elle contient.** Les exemples sont lus sous l'en-tête.")
    df = pd.DataFrame([{"Colonne de la facture": c.label, "Exemples lus": " · ".join(c.examples),
                        "Ce qu'elle contient": FIELD_CHOICES.get(fields.get(c.label, ""), FIELD_CHOICES[""])} for c in columns])
    edited = st.data_editor(
        df, hide_index=True, width="stretch", num_rows="fixed",
        key="wiz-cols-" + "|".join(c.label for c in columns),  # stable d'une exécution à l'autre : les choix sont gardés
        disabled=["Colonne de la facture", "Exemples lus"],
        column_config={"Ce qu'elle contient": st.column_config.SelectboxColumn(options=list(FIELD_CHOICES.values()), required=True)},
    )
    w["fields"] = {r["Colonne de la facture"]: _LABEL_TO_FIELD.get(r["Ce qu'elle contient"], "") for _, r in edited.iterrows()}
    _, errors = _mapping(w, proposal)
    for e in errors:
        st.warning(e)
    st.caption(f"Lecture : {len(ev.items)} article(s) avec ces choix." + (f" Reconnu : {' · '.join(proposal.features)}." if proposal.features else ""))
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
                st.rerun()


def _has_sizes(ev: Evaluation) -> bool:
    return any(i.size for i in ev.items)


def _step_sizes(w: dict, ev: Evaluation, templates: dict) -> None:
    template = templates.get(w.get("edit", ""), {})
    if not _has_sizes(ev):
        st.info("Aucune taille n'a été trouvée sur cette facture : rien à régler ici.")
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


def _total_label(t) -> str:
    return f"{t.label} : {t.value:,.2f} €".replace(",", " ")


def _total_choice(w: dict, proposal: Proposal, ev: Evaluation, templates: dict) -> tuple[Optional[float], str]:
    """Total HT choisi (valeur, libellé) : choix de l'utilisateur, sinon celui du modèle modifié, sinon celui qui
    correspond aux lignes lues."""
    labels = [_total_label(t) for t in proposal.totals] + [NO_TOTAL]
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
    t = proposal.totals[labels.index(choice)]
    return t.value, t.label


def _report(w: dict, proposal: Proposal, ev: Evaluation, templates: dict, printed: Optional[float]) -> QualityReport:
    name = str(w.get("name", "")).strip()
    replacing = bool(w.get("edit")) and name.lower() == w["edit"].lower() or bool(w.get("replace"))
    return quality_report(ev.analysis, printed_total=printed, match=_match(w, proposal), name=name,
                          own=own_identifiers(), templates=templates, replacing=replacing)


def _show_report(report: QualityReport) -> None:
    for c in report.checks:
        text = f"{c.icon} **{c.label}** — {c.detail}" if c.detail else f"{c.icon} **{c.label}**"
        (st.error if c.status == STATUS_BLOCKING else st.markdown)(text)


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
    template = templates.get(edit, {})
    exists = name.lower() in {n.lower() for n in templates} and name.lower() != edit.lower()
    if exists:
        existing = next(n for n in templates if n.lower() == name.lower())
        w["replace"] = st.checkbox(f"Remplacer le modèle « {existing} » existant (son logo est conservé)", value=bool(w.get("replace")))
    c_vendor, c_type = st.columns(2)
    vendor = c_vendor.text_input(
        "Marque à utiliser si la désignation n'en contient pas (seulement si le fournisseur EST la marque)",
        value=w.get("vendor", template.get("default_vendor", "")), key="wiz-vendor")
    types = [NONE, *(r["type_key"] for r in load_json("product_rules.json").get("product_types", []))]
    current = w.get("type", template.get("default_type") or NONE)
    dtype = c_type.selectbox("Type de produit si rien ne le reconnaît", types, index=types.index(current) if current in types else 0,
                             key="wiz-type", help="Ex. « shoes » pour un fournisseur de chaussures.")
    w["vendor"], w["type"] = vendor, dtype
    # contrôles recalculés ici (nom, remplacement confirmé) + blocages des factures supplémentaires de l'écran 5
    printed = w.get("printed", ev.total.value if ev.total else None) if "printed" in w else (ev.total.value if ev.total else None)
    report = _report(w, proposal, ev, templates, printed)
    report.checks.extend(w.get("extra_blocking", []))
    blocking = report.blocking
    if blocking:
        st.error("Enregistrement impossible tant que ces points ne sont pas corrigés (revenez aux écrans précédents) :\n\n" +
                 "\n".join(f"- {c.label} — {c.detail}" for c in blocking))
    else:
        st.success("Tous les contrôles bloquants sont passés." + (f" {len(report.warnings)} avertissement(s) à l'écran 5." if report.warnings else ""))
    printed_label = w.get("printed_label", ev.total.label if ev.total else "")
    saved_options = {**options, **({"total_label": printed_label} if printed_label else {}),
                     "reference": {"lines": len(ev.items), "units": sum(i.qty for i in ev.items),
                                   **({"total": ev.total.value} if ev.total else {})}}
    if st.button("💾 Enregistrer le modèle", type="primary", disabled=bool(blocking)):
        try:
            doc = load_json(DOC_FORMATS)
            if edit and edit.lower() != name.lower():  # renommé : l'ancien modèle est remplacé par le nouveau
                doc = {**doc, "formats": [f for f in doc.get("formats", []) if str(f.get("name", "")).strip().lower() != edit.lower()]}
            sizes = "" if w.get("sizes", FR_SIZES) == FR_SIZES else w["sizes"]
            chart = "" if not sizes or w.get("chart", NONE) == NONE else w["chart"]
            save_json(DOC_FORMATS, upsert_template(
                doc, name, mapping, _match(w, proposal), notes=template.get("notes", "") if edit else "Créé avec l'assistant",
                size_system=sizes, size_chart=chart, default_vendor=vendor, default_type="" if dtype == NONE else dtype,
                options=saved_options,
            ))
        except (OSError, ValueError, StorageError) as exc:
            st.error(f"Enregistrement impossible : {exc}")
            return report
        log.info("Modèle « %s » enregistré par l'assistant (%d articles lus sur la facture exemple)", name, len(ev.items))
        w["saved"] = name
        st.rerun()
    return report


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
    """Affiche l'assistant. `on_exit` : retour à l'accueil ; `on_use(nom, facture)` : ouvre le modèle avec cette facture."""
    w = _wiz()
    profiles, templates, _ = load_formats()
    c_title, c_back = st.columns([4, 1.4], vertical_alignment="center")
    c_title.subheader(f"✏️ Modifier le modèle « {w['edit']} »" if w.get("edit") else "➕ Créer un modèle de facture")
    c_back.button("← Retour à l'accueil", width="stretch", on_click=on_exit, key="wiz-exit")

    if w.get("saved"):
        st.success(f"Modèle « {w['saved']} » enregistré ✅ Il apparaît maintenant sur l'accueil.")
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
    options = _options(w, proposal, templates)
    ev = _evaluate(pdf.data, profiles, templates, _json(mapping), _json(options), _match(w, proposal))
    report: Optional[QualityReport] = None

    if step == 2:
        _step_supplier(w, proposal, a, templates)
    elif step == 3:
        _step_table(w, proposal, ev, pdf)
    elif step == 4:
        _step_sizes(w, ev, templates)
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
