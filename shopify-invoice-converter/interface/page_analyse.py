"""Écran d'analyse d'une facture avec le modèle choisi : versions, contrôle du modèle, étapes 2 (lignes lues) et 3 (CSV)."""
from __future__ import annotations

import hashlib
from datetime import date

import streamlit as st

from converter.analysis import AUTO, METHOD_TEMPLATE, Analysis, analyze_file
from converter.breakdown import TypeCount, type_breakdown
from converter.formats import (
    DROP_CREATE, DROP_MISMATCH, DROP_UNSUPPORTED, SOURCE_EXTENSIONS, SOURCE_LABELS, SOURCE_TABULAR, DropPlan,
    archive_version, attach_choices, current_key, drop_plan, source_of_file, source_versions, supplier_sources,
    supplier_versions, version_caption,
)
from converter.model_check import ModelCheck, check_model
from converter.line_alerts import (
    ALERTS, STATUS, alerts_changed, apply_editor_edits, editor_frame, line_alerts, with_alerts,
)
from converter.models import EXTRACTION_ALERTS, df_to_items
from converter.normalizer import board_widths, merged_colors, normalize_item
from converter.preview_edit import DISABLED_COLUMNS, SELECT_COLUMNS, dropdown_options, from_editable, to_editable
from converter.quality import Check, reading_doubts
from converter.shopify_builder import build_dataframe

from stockage.config import load_json, save_json
from stockage.sources import DOC_FORMATS, StorageError

from .accueil import back_home, card_symbol, logo_image, pick_model
from .assistant import WizardPdf, start_wizard
from .debug import render_debug, render_supplier_section
from .etat import S_FAMILIES, SUPPLIERS_TITLE, WIZARD, AppData, log, open_section, ss
from .theme import mark_columns

TYPE_GRID_COLUMNS = 5  # cartes par ligne dans la répartition par type (étape 2)
TYPE_CHART_MIN = 3  # graphique de la répartition proposé à partir de ce nombre de types
DOUBTS_SHOWN = 3  # raisons rappelées sous « Cette facture est mal lue ? »
# bouton unique d'ouverture de l'assistant : aspect selon la lecture (échec total, lecture douteuse, lecture correcte)
EDIT_UNREAD, EDIT_DOUBT, EDIT_OK = "unread", "doubt", "ok"
ALERT_CELL = "background-color: rgba(255, 164, 33, 0.25)"  # cellules État / Alertes d'une ligne en alerte (étape 2)

PREVIEW_COLUMNS = [
    "Title", "URL handle", "Vendor", "Type", "Tags", "SKU", "Barcode",
    "Option1 name", "Option1 value", "Option2 name", "Option2 value",
    "Price", "Cost per item", "Inventory quantity",
]


@st.cache_data(show_spinner=False)
def _analyze(file_bytes: bytes, choice: str, profiles: dict[str, list[str]], templates: dict[str, dict],
             versions: tuple[str, ...] = (), file_name: str = "facture.pdf") -> Analysis:
    """Analyse complète de la facture (toutes méthodes + traces pour le mode debug), mise en cache par contenu.
    PDF ou tableur selon l'extension de `file_name` (converter/analysis.py : analyze_file)."""
    return analyze_file(file_bytes, file_name, choice, profiles, templates, versions)


def model_source(choice: str, templates: dict[str, dict]) -> str:
    """Type de facture affiché pour le fournisseur choisi : celui retenu à l'écran, sinon le premier qu'il lit."""
    sources = supplier_sources(templates, choice)
    if ss.get("model_source") in sources:
        return ss.model_source
    return sources[0] if sources else ""


def _model_versions(choice: str, templates: dict[str, dict]) -> tuple[str, list[str]]:
    """(clé de la version actuelle, clés des versions) du fournisseur pour le type de facture affiché."""
    source = model_source(choice, templates)
    keys = supplier_versions(templates).get(choice, [])
    if not source:
        return choice, keys
    return current_key(templates, choice, source), source_versions(templates, keys, source)


def _pick_source(choice: str, templates: dict[str, dict]) -> None:
    """Type de facture changé à la main : la version redevient automatique ; la facture déposée est gardée (si elle est
    de l'autre type, l'écran propose d'y revenir : drop_plan, DROP_MISMATCH)."""
    ss.model_source, ss.model_version = ss[f"source-{choice}"], ""
    ss.pop("source_note", None)


def _set_source(choice: str, source: str, templates: dict[str, dict]) -> None:
    """Type de facture imposé par le fichier : sélecteur « Type de facture » mis à jour s'il existe (avant son affichage)."""
    ss.model_source, ss.model_version = source, ""
    if source in supplier_sources(templates, choice):
        ss[f"source-{choice}"] = source


def _dropped(choice: str, templates: dict[str, dict]) -> None:
    """Facture déposée : le type de facture suit son extension (modifiable ensuite avec le sélecteur)."""
    upload = ss.get("invoice")
    source = source_of_file(upload.name) if upload is not None else None
    if not source or choice == AUTO:
        return
    switched = len(supplier_sources(templates, choice)) > 1 and source != model_source(choice, templates)
    _set_source(choice, source, templates)
    if switched:
        ss.source_note = (choice, f"🔁 Type de facture : **{SOURCE_LABELS[source]}** (d'après le fichier déposé).")
    else:
        ss.pop("source_note", None)


# ----------------------------- Modèle choisi : versions et contrôle -----------------------------
def _pick_version(key: str) -> None:
    ss.model_version = key


def _archive_version(name: str, version: int) -> None:
    """« Archiver cette version » : masquée de l'accueil et de la détection, jamais supprimée (Paramètres pour la rétablir)."""
    try:
        save_json(DOC_FORMATS, archive_version(load_json(DOC_FORMATS), name, version))
        log.info("Version %d du modèle « %s » archivée", version, name)
        ss.model_version = ""
    except (OSError, ValueError, StorageError) as exc:
        ss.archive_error = f"Archivage impossible : {exc}"


def _create_from_file(base: str, pdf: WizardPdf, source: str) -> None:
    """« ➕ Créer le modèle CSV/XLSX de X avec ce fichier » : l'assistant s'ouvre à l'écran 1 (aperçu, ligne d'en-tête)
    avec ce fichier ; l'identité du fournisseur est reprise de la version `base` (vide : nouveau fournisseur)."""
    start_wizard(base, pdf, f"Premier modèle {SOURCE_LABELS[source]}" if base else "", source, step=1)
    ss.model = WIZARD


def _render_missing_model(choice: str, pdf: WizardPdf, plan: DropPlan, templates: dict[str, dict]) -> None:
    """Fournisseur sans modèle du type du fichier déposé : création proposée, pré-remplie ; rien n'est bloqué."""
    label = SOURCE_LABELS[plan.source]
    with st.container(border=True):
        c_icon, c_title = st.columns([1, 6], vertical_alignment="center")
        c_icon.image(card_symbol("TABLEUR" if plan.source == SOURCE_TABULAR else "PDF"), width="stretch")
        c_title.markdown(f"### {plan.message}")
        kept = ["nom", "logo"] + [w for k, w in (("match", "n° de TVA"), ("default_vendor", "marque"),
                                                  ("default_type", "famille"), ("size_system", "tailles"),
                                                  ("sku_prefix", "préfixe des SKU")) if k in plan.seed]
        st.markdown(f"Le fichier **{pdf.name}** reste déposé. Créez son modèle {label} en une fois : "
                    f"{', '.join(kept)} sont repris de son modèle actuel ; les colonnes sont lues dans le fichier.")
        st.button(f"➕ Créer le modèle {label} de {choice} avec ce fichier", type="primary", key="create-other-type",
                  on_click=_create_from_file, args=(plan.model, pdf, plan.source))
        st.caption(f"Le modèle sera une nouvelle version de **{choice}** : une seule carte, avec ses deux types de fichier. "
                   "Les modèles existants ne changent pas.")
        st.button("🔍 Essayer plutôt la détection automatique sur ce fichier", key="try-auto", on_click=pick_model,
                  args=(templates, AUTO))


def _render_attach(pdf: WizardPdf, templates: dict[str, dict], generic: bool) -> None:
    """Détection automatique : tableur reconnu par aucun modèle. Rattachement à un fournisseur existant (nouvelle version
    de son modèle) ou nouveau fournisseur ; la lecture générique reste affichée dessous."""
    with st.container(border=True):
        st.markdown("🧩 **Aucun modèle CSV/XLSX ne reconnaît ce fichier.** Créez son modèle pour qu'il soit reconnu la "
                    "prochaine fois" + (" ; la lecture générique ci-dessous est à vérifier." if generic else "."))
        c_pick, c_attach = st.columns([3, 2], vertical_alignment="bottom")
        suppliers = attach_choices(templates)
        name = c_pick.selectbox(
            "Rattacher à un fournisseur existant", suppliers, index=None, placeholder="Choisir un fournisseur…",
            format_func=lambda s: f"{s} · {' + '.join(SOURCE_LABELS[t] for t in supplier_sources(templates, s))}",
            key="attach-supplier")
        base = current_key(templates, name, (supplier_sources(templates, name) or [SOURCE_TABULAR])[0]) if name else ""
        c_attach.button("➕ Créer son modèle CSV/XLSX avec ce fichier", type="primary", width="stretch", disabled=not name,
                        key="attach-create", on_click=_create_from_file, args=(base, pdf, SOURCE_TABULAR))
        st.button("➕ Nouveau fournisseur avec ce fichier", key="attach-new", on_click=_create_from_file,
                  args=("", pdf, SOURCE_TABULAR))


def _edit_model(name: str, pdf_name: str, data: bytes, version_label: str = "") -> None:
    """« Créer une nouvelle version » : l'assistant s'ouvre avec ce modèle et la facture déjà déposée ; à l'écran 6,
    « nouvelle version » est présélectionnée (défaut de l'assistant pour un modèle modifié) avec ce libellé proposé."""
    start_wizard(name, WizardPdf(pdf_name, data), version_label)
    ss.model = WIZARD


def _edit_button(used: str, pdf: WizardPdf, templates: dict[str, dict], kind: str, where=st) -> None:
    """Seul bouton d'ouverture de l'assistant (key="edit-model") : principal si le modèle ne lit rien, discret sinon."""
    if kind == EDIT_OK:
        label = "✏️ Créer une nouvelle version de ce modèle"
    else:
        label = f"🆕 Créer une nouvelle version du modèle « {templates[used].get('supplier', used)} » avec cette facture"
    where.button(label, key="edit-model", type="primary" if kind == EDIT_UNREAD else "secondary", on_click=_edit_model,
                 args=(used, pdf.name, pdf.data, f"Mise en page du {date.today():%d/%m/%Y}"),
                 help="Ouvre l'assistant avec cette facture : nouvelle version du modèle (par défaut, les versions "
                      "existantes restent utilisables) ou correction de la version actuelle.")


def _render_unread(used: str, pdf: WizardPdf, templates: dict[str, dict], other_versions: bool,
                   check: ModelCheck | None) -> None:
    """Échec total (aucun article lu) : explication, nouvelle version mise en avant, autres pistes en secondaire."""
    with st.container(border=True):
        st.markdown("### 🧩 Ce modèle ne reconnaît pas cette facture")
        st.markdown(f"Le modèle **{templates[used].get('supplier', used)}** n'a trouvé aucun article dans ce fichier. "
                    "Le plus souvent, le fournisseur a changé la mise en page de ses factures.")
        st.markdown("**Que faire ?** Créez une nouvelle version du modèle à partir de cette facture. L'assistant s'ouvre "
                    "avec la facture déjà chargée et vous guide colonne par colonne.")
        _edit_button(used, pdf, templates, EDIT_UNREAD)
        st.caption("Les versions existantes restent utilisables pour les anciennes factures : rien n'est écrasé.")
        if not other_versions and check is None:
            return
        st.divider()
        if other_versions or (check is not None and check.suggestion):
            st.caption("**Autres pistes**")
        if other_versions:  # version imposée : les autres n'ont pas été essayées
            st.button("🔁 Essayer les autres versions (choix automatique)", key="try-versions", on_click=_pick_version,
                      args=("",))
        if check is not None:  # n° de TVA : peut proposer une autre version ou un autre modèle
            _render_model_check(check, templates)


def _render_doubts(doubts: list[Check], used: str, pdf: WizardPdf, templates: dict[str, dict]) -> None:
    """Lecture douteuse (contrôles graves sur les articles lus) : rappel discret de la nouvelle version, sans bloquer."""
    with st.container(border=True):
        st.markdown("🤔 **Cette facture est mal lue ?** Le fournisseur a peut-être changé sa mise en page. "
                    "Créez une nouvelle version du modèle : l'actuelle reste utilisable.")
        st.caption("Repéré : " + " · ".join(f"{c.label} — {c.detail}" for c in doubts[:DOUBTS_SHOWN]))
        _edit_button(used, pdf, templates, EDIT_DOUBT)


def render_model_header(choice: str, cards, templates: dict[str, dict]) -> None:
    """Rappel du modèle choisi (logo + nom) et retour à la grille des modèles."""
    card = next((c for c in cards if c.name == choice), None)
    c_logo, c_name, c_back = st.columns([1, 4, 1.4], vertical_alignment="center")
    c_logo.image(logo_image(card.name, card.logo) if card else card_symbol("AUTO"), width="stretch")
    c_name.subheader(f"Modèle : {choice}")
    c_back.button("← Changer de modèle", width="stretch", on_click=back_home, key="back-home")
    sources = supplier_sources(templates, choice)
    if len(sources) > 1:  # fournisseur avec des modèles PDF et CSV/XLSX : le type de facture se choisit ici
        st.segmented_control("Type de facture", sources, format_func=SOURCE_LABELS.get, required=True,
                             # type déjà fixé par le dépôt (_set_source) : pas de valeur par défaut en plus
                             default=None if f"source-{choice}" in ss else model_source(choice, templates),
                             key=f"source-{choice}", on_change=_pick_source,
                             args=(choice, templates), help="Le dépôt ci-dessous accepte les fichiers de ce type ; "
                                                            "les versions proposées sont celles de ce type.")
    current, versions = _model_versions(choice, templates)
    if len(versions) > 1:
        _render_versions(current, versions, templates)


def _render_versions(choice: str, versions: list[str], templates: dict[str, dict]) -> None:
    """Choix de la version du modèle (automatique par défaut) et archivage d'une version."""
    if ss.model_version not in versions:
        ss.model_version = ""
    options = ["", *versions]
    labels = {"": "Automatique : la version qui lit le mieux la facture",
              **{k: version_caption(templates[k], current=k == choice) for k in versions}}  # choice = version actuelle
    c_pick, c_manage = st.columns([3, 2], vertical_alignment="bottom")
    pick = c_pick.selectbox("Version du modèle", options, index=options.index(ss.model_version), format_func=labels.get,
                            help="Un fournisseur qui change la présentation de ses factures a plusieurs versions de son modèle : "
                                 "les anciennes restent utilisables pour ses anciennes factures.")
    ss.model_version = pick
    with c_manage.popover("🗂️ Archiver une version", width="stretch"):
        st.caption("Une version archivée n'est plus proposée ni utilisée par la détection. Elle n'est pas supprimée : "
                   f"pour la rétablir, « {SUPPLIERS_TITLE} » (accueil ou grille des modèles), colonne « Archivée » = non.")
        for k in versions:
            st.button(f"Archiver {labels[k]}", key=f"archive-{k}", on_click=_archive_version,
                      args=(templates[k]["supplier"], templates[k]["version"]))
    if ss.get("archive_error"):
        st.error(ss.pop("archive_error"))


def _render_model_check(check: ModelCheck, templates: dict[str, dict]) -> None:
    """Contrôle du modèle choisi (n° de TVA, autre fournisseur reconnu) : informe, ne bloque jamais."""
    getattr(st, check.level)(check.message)
    if check.suggestion:
        c_switch, c_info = st.columns([2, 3], vertical_alignment="center")
        target = templates.get(check.suggestion, {})
        if target.get("supplier") == ss.model:  # autre version du même modèle
            c_switch.button(f"🔁 Utiliser la version v{target.get('version', 1)}", on_click=_pick_version,
                            args=(check.suggestion,), key="switch-model")
        else:
            c_switch.button(f"🔁 Basculer sur le modèle « {check.suggestion} »", on_click=pick_model,
                            args=(templates, check.suggestion), key="switch-model")
        c_info.caption("Ou continuez avec votre choix : cette alerte ne bloque rien.")


# ----------------------------- Analyse de facture -----------------------------
def _drop_pdf() -> None:
    ss.preloaded_pdf = None


def _euros(amount: float) -> str:
    return f"{amount:,.2f} €".replace(",", " ")


def _render_type_breakdown(rows: list[TypeCount], units: int) -> None:
    """Étape 2 : une carte par type présent dans la facture (calcul dans converter/breakdown.py)."""
    if not rows:
        return
    total = sum(r.units for r in rows)
    check = f"✅ somme = {total} unités" if total == units else f"❌ somme = {total} unités ≠ {units}"
    st.markdown(f"**Répartition par type** · {len(rows)} type(s) · {check}")
    for start in range(0, len(rows), TYPE_GRID_COLUMNS):
        cols = st.columns(TYPE_GRID_COLUMNS)  # cases vides en fin de ligne : largeur des cartes constante
        for n, (col, r) in enumerate(zip(cols, rows[start : start + TYPE_GRID_COLUMNS]), start=start):
            # Non reconnu en rouge ; reconnu sans Type Shopify en gris (déjà détaillé dans les alertes)
            delta = "à configurer" if r.unknown else ("Type Shopify vide" if r.shopify_type_missing else None)
            with col, st.container(border=True, key=f"ws-card-type-{n}"):
                st.metric(f"{r.icon} {r.label}", r.units, delta=delta, delta_color="inverse" if r.unknown else "off",
                          delta_arrow="off")
                st.caption(f"{r.refs} réf. · {_euros(r.value)}")
    if rows[0].unknown:
        c_text, c_fix = st.columns([4, 1], vertical_alignment="center")
        c_text.caption(
            f"{rows[0].icon} {rows[0].refs} référence(s) sans famille : ajoutez un mot de leur désignation à la bonne "
            "famille (Catalogue produits → « 👕 Familles de produits »). La facture reste déposée."
        )
        c_fix.button("👕 Familles de produits", key="fix-unknown-families", width="stretch",
                     on_click=open_section, args=(S_FAMILIES,))
    if len(rows) >= TYPE_CHART_MIN:
        with st.expander("📊 Graphique de la répartition"):
            st.bar_chart({"Type": [f"{r.icon} {r.label}" for r in rows], "Unités": [r.units for r in rows]},
                         x="Type", y="Unités", horizontal=True, sort="-Unités")


def _alert_cells(row) -> list[str]:
    """Styler : fond orange sur les cellules État / Alertes d'une ligne en alerte."""
    return [ALERT_CELL if row[STATUS] else ""] * len(row)


def _render_lines_editor(lines, key: str) -> None:
    """Étape 2 : tableau éditable des lignes lues. État et Alertes sont calculés (lecture seule) ; Streamlit 1.66 ne
    colore (pandas Styler) que les colonnes en lecture seule, jamais la ligne entière. Les alertes ne sont affichées
    que dans ce tableau : colonne Alertes juste après État (affichage seulement, l'ordre des données ne change pas)."""
    locked = [STATUS, ALERTS, EXTRACTION_ALERTS]
    order = [STATUS, ALERTS, *(c for c in lines.columns if c not in (STATUS, ALERTS, EXTRACTION_ALERTS))]
    st.data_editor(
        lines.style.apply(_alert_cells, axis=1, subset=[STATUS, ALERTS]),
        num_rows="dynamic",
        width="stretch",
        hide_index=False,  # numéros de ligne affichés
        key=key,
        column_order=order,  # colonne cachée EXTRACTION_ALERTS absente de l'ordre affiché
        disabled=locked,
        column_config=mark_columns({
            STATUS: st.column_config.TextColumn(width="small", help="⚠️ N = nombre d'alertes de la ligne (détail dans Alertes)"),
            "SKU": st.column_config.TextColumn(required=True),
            "Description": st.column_config.TextColumn(width="large"),
            "Qté": st.column_config.NumberColumn(min_value=0, step=1, format="%d"),
            "PU HT (brut)": st.column_config.NumberColumn(format="%.2f €"),
            "PU Net": st.column_config.NumberColumn(format="%.2f €"),
            "Total": st.column_config.NumberColumn(format="%.2f €"),
            "Prix public TTC": st.column_config.NumberColumn(format="%.2f €"),
            "Taille": st.column_config.TextColumn(help="Taille telle qu'écrite sur la facture (convertie en FR à l'étape 3 si besoin). "
                                                      "Planche : largeur en pouces (ex. 8.25), lue dans « 8.25 x 32 » ; modifiable"),
            "Couleur": st.column_config.TextColumn(help="Couleur lue dans la colonne Couleur du modèle : placée en fin de titre, "
                                                        "prioritaire sur la couleur du nom. Vide = couleur cherchée dans la description."),
            ALERTS: st.column_config.TextColumn(width="large",
                                                help="Extraction et normalisation (non modifiables) : corrigez la ligne, "
                                                     "l'alerte disparaît. Cliquez sur la cellule pour lire le texte complet"),
            EXTRACTION_ALERTS: None,  # colonne cachée, relue par df_to_items
        }, disabled=locked, columns=lines.columns),
    )


def _render_overview(lines: int, handles: int, units: int, declared: int | None, value: float, alerts: int) -> None:
    """Étape 2 : vue d'ensemble (5 indicateurs) et rapprochement des unités, au-dessus du tableau."""
    st.markdown("**Vue d'ensemble**")
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Lignes lues", lines, border=True)
    m2.metric("Produits Shopify", handles, border=True)
    m3.metric(
        "Unités", units,
        delta=None if declared is None else ("= facture" if declared == units else f"facture : {declared}"),
        delta_color="off" if declared in (None, units) else "inverse",
        border=True,
    )
    m4.metric("Valeur d'achat", _euros(value), border=True)
    m5.metric("Alertes", alerts, delta="à vérifier" if alerts else "aucune", delta_color="inverse" if alerts else "off",
              border=True)
    if declared is None:
        st.caption(f"🔢 Total d'unités non trouvé dans la facture : vérifiez à la main qu'il vaut {units}.")
    elif declared == units:
        st.success(f"🔢 Total d'unités rapproché : {units} lues = {declared} annoncées par la facture.")
    else:
        st.error(f"🔢 Écart de quantité : {units} unités lues, la facture en annonce {declared}. Vérifiez les lignes.")


def render_convert(choice: str, data: AppData) -> None:
    templates, columns = data.templates, data.columns
    # dépôt libre (PDF, CSV, XLSX) pour tout fournisseur : le type de facture suit l'extension du fichier (_dropped)
    source = model_source(choice, templates) if choice != AUTO else ""
    types = [e for exts in SOURCE_EXTENSIONS.values() for e in exts]
    upload = st.file_uploader(f"Facture / BL fournisseur ({', '.join(t.upper() for t in types)})", type=types, key="invoice",
                              on_change=_dropped, args=(choice, templates))
    if upload is not None:  # gardée en session : survit au passage par l'accueil ou les Paramètres
        ss.preloaded_pdf = WizardPdf(upload.name, upload.getvalue())
    elif ss.get("preloaded_pdf"):  # facture reprise (assistant ou autre page) : le dépôt ci-dessus est vide
        c_file, c_drop = st.columns([4, 1], vertical_alignment="center")
        c_file.caption(f"📎 Facture en cours : **{ss.preloaded_pdf.name}**")
        c_drop.button("🗑️ Retirer cette facture", width="stretch", on_click=_drop_pdf, key="drop-pdf")
    pdf = ss.get("preloaded_pdf")  # la facture déposée ci-dessus, ou celle reprise de l'assistant
    if not pdf:
        st.info("👆 Déposez la facture pour commencer. Le fichier reste sur cette session et n'est pas conservé.")
        return

    if choice != AUTO:  # fichier sans modèle de son type chez ce fournisseur, ou autre type choisi à la main
        plan = drop_plan(templates, choice, pdf.name, source)
        if plan.action == DROP_CREATE:
            _render_missing_model(choice, pdf, plan, templates)
            return
        if plan.action in (DROP_MISMATCH, DROP_UNSUPPORTED):
            c_text, c_back = st.columns([4, 1.4], vertical_alignment="center")
            c_text.info(f"ℹ️ {plan.message}")
            if plan.action == DROP_MISMATCH:
                c_back.button(f"↩️ Revenir sur {SOURCE_LABELS[plan.source]}", width="stretch", key="back-source",
                              on_click=_set_source, args=(choice, plan.source, templates))
            return
        note = ss.get("source_note")
        if note and note[0] == choice:
            st.caption(note[1])
    if choice != AUTO:  # fournisseur avec deux types de facture : la version actuelle du type affiché
        choice, versions = _model_versions(choice, templates)
    else:
        versions = []
    forced = ss.model_version if ss.model_version in versions else ""
    try:
        with st.spinner("Analyse de la facture…"):
            if forced:  # version imposée
                analysis = _analyze(pdf.data, forced, data.profiles, templates, file_name=pdf.name)
            else:  # version automatique : la meilleure lecture parmi les versions du modèle
                analysis = _analyze(pdf.data, choice, data.profiles, templates, tuple(versions) if len(versions) > 1 else (),
                                    file_name=pdf.name)
    except Exception as exc:  # noqa: BLE001 - dernier filet de sécurité UI
        log.error("Erreur inattendue pendant l'analyse de %s : %s", pdf.name, exc, exc_info=True)
        st.error(f"Erreur inattendue pendant l'analyse : {exc}")
        return

    used = analysis.chosen.name if analysis.chosen and analysis.chosen.name in versions else (forced or choice)
    # modèle enregistré qui ne lit aucun article : encart « nouvelle version » à la place du message d'erreur
    unread = bool(analysis.error) and analysis.chosen is not None and not analysis.chosen.items and used in templates
    if analysis.error and not unread:
        st.error(analysis.error)
    if choice == AUTO and source_of_file(pdf.name) == SOURCE_TABULAR \
            and not (analysis.chosen and analysis.chosen.method == METHOD_TEMPLATE):
        _render_attach(pdf, templates, generic=not analysis.error)  # lecture générique affichée dessous
    if len(versions) > 1 and not analysis.error:
        st.caption(f"📑 Facture lue avec la version **{version_caption(templates[used], current=used == choice)}** du modèle"
                   + (" (choisie automatiquement)." if not forced else "."))
    read_with = analysis.chosen.name if analysis.chosen else used  # en détection automatique aussi
    # contrôle de sécurité : même analyse, détection automatique comprise
    check = check_model(used, templates, analysis) if choice != AUTO else None
    if unread:  # le contrôle du modèle y figure parmi les autres pistes
        _render_unread(used, pdf, templates, bool(forced) and len(versions) > 1, check)
    else:
        if check is not None:
            _render_model_check(check, templates)
        if used in templates:  # un seul bouton « nouvelle version » : rappel si la lecture est douteuse, discret sinon
            doubts = [] if analysis.error else reading_doubts(analysis, templates.get(read_with))
            if doubts:
                _render_doubts(doubts, used, pdf, templates)
            else:
                _, c_edit = st.columns([3, 2])
                _edit_button(used, pdf, templates, EDIT_OK, where=c_edit)
    if ss.opt_debug:
        # bandeau « modèle utilisé » : réservé au mode debug (création et modification : l'assistant)
        render_supplier_section(analysis, templates)
        with st.expander("🐞 Debug de l'extraction", expanded=bool(analysis.error)):
            render_debug(analysis, key=f"{pdf.name}-{pdf.size}")
    if analysis.error:
        return

    chosen = analysis.chosen
    template = templates.get(chosen.name, {}) if chosen.method == METHOD_TEMPLATE else {}
    # tailles : uniquement d'après le modèle fournisseur (détection automatique : aucune conversion)
    size_system, size_chart = template.get("size_system", ""), template.get("size_chart", "")
    st.subheader("Étape 2 · Vérifiez les lignes extraites")
    st.caption(
        f"Format utilisé : **{chosen.name}** ({chosen.describe()}) · Modifiez une cellule en double-cliquant, "
        "ajoutez une ligne avec ➕ en bas, supprimez en cochant la ligne puis 🗑️."
    )
    for note in analysis.notes:  # commentaires écrits dans un fichier tableur (« POUR ELIOT ») : jamais dans le CSV
        if note.startswith("💬"):
            st.info(note)
    if size_system:
        st.caption(f"📏 Tailles **{size_system}** converties en tailles françaises (réglage du modèle"
                   + (f", tableau par défaut « {size_chart} »" if size_chart else "") + ").")

    # Tableau de référence gardé en session ; les modifications en attente de l'éditeur y sont appliquées à chaque run,
    # ce qui permet de tout calculer AVANT d'afficher la vue d'ensemble et le tableau
    editor_key = f"editor-{pdf.name}-{pdf.size}-{chosen.name}"
    store = ss.get(f"{editor_key}-lines")
    if store is None:
        # planches : colonne Taille préremplie avec la largeur lue (« 8.125 X 31.7 » -> 8.125), modifiable
        lines = board_widths(analysis.items, data.rules, template.get("default_type", ""))
        store = ss[f"{editor_key}-lines"] = {"df": editor_frame(lines), "version": 0}
    current = apply_editor_edits(store["df"], ss.get(f"{editor_key}-v{store['version']}"))
    error = ""
    try:
        products = [
            normalize_item(i, data.rules, data.type_mapping, data.collections, ss.opt_coef, ss.opt_tva, size_system,
                           size_chart, data.size_charts, fallback_price=ss.opt_fallback_price,
                           default_vendor=template.get("default_vendor", ""), default_type=template.get("default_type", ""))
            for i in df_to_items(current)
        ]
        # totaux AVANT build_dataframe : consolidate() ajoute les quantités des lignes identiques au premier produit
        units, value = sum(p.qty for p in products), sum((p.cost or 0) * p.qty for p in products)
        breakdown = type_breakdown(products, data.rules.get("product_types", []))
        df = build_dataframe(products, columns)
        alerts = line_alerts(current, [p.warnings for p in products])  # après build : « lignes identiques » comprises
    except (KeyError, ValueError) as exc:
        error = f"Impossible de générer le CSV : {exc}"
    if not error and alerts_changed(current, alerts):
        # alertes apparues ou disparues : le tableau courant (saisies comprises) devient la référence et l'éditeur
        # repart de zéro sous une nouvelle clé ; sinon il garde ses modifications en attente (pas de rechargement)
        store["df"], store["version"] = with_alerts(current, alerts), store["version"] + 1

    if not error and not df.empty:
        _render_overview(len(products), df["URL handle"].nunique(), units, analysis.declared_units, value,
                         sum(len(a) for a in alerts))
    _render_lines_editor(store["df"], f"{editor_key}-v{store['version']}")
    if error:
        st.error(error)
        return
    if df.empty:
        st.warning("Le tableau est vide : ajoutez au moins une ligne.")
        return

    merged = merged_colors(products)
    if merged:  # effet voulu des couleurs regroupées : signalé pour qu'il ne surprenne pas
        st.info("🎨 **Couleurs regroupées** (écrites pareil dans le titre, donc même produit) : "
                + " · ".join(f"{', '.join(reads)} → **{color}**" for color, reads in merged.items())
                + ". Réglage : Paramètres Shopify → Données métier → ✂️ Mots du titre → 🎨 Couleurs.")

    _render_type_breakdown(breakdown, units)

    st.subheader("Étape 3 · Téléchargez le CSV")
    show_all = st.toggle(f"Afficher les {len(columns)} colonnes du template", value=False)
    st.caption(
        "✏️ Cliquez sur une cellule pour la modifier : les listes déroulantes (marque, type, tags, options, statut…) "
        "viennent de la configuration. Le CSV téléchargé reprend vos modifications. "
        "Si vous changez l'étape 2, les modifications de cette étape sont réinitialisées."
    )
    opts = dropdown_options(df, data.rules, data.type_mapping, data.collections, data.size_charts)
    cfg: dict = {c: st.column_config.TextColumn(c) for c in df.columns}
    for col in SELECT_COLUMNS:
        if col in df.columns:
            cfg[col] = st.column_config.SelectboxColumn(col, options=opts[col], width="medium" if col in ("Vendor", "Type") else "small")
    if "Tags" in df.columns:
        cfg["Tags"] = st.column_config.MultiselectColumn("Tags", options=opts["Tags"], width="large")
    for col in ("Price", "Cost per item"):
        if col in df.columns:
            cfg[col] = st.column_config.NumberColumn(col, min_value=0, step=0.01, format="%.2f")
    for col in ("Inventory quantity", "Weight value (grams)"):
        if col in df.columns:
            cfg[col] = st.column_config.NumberColumn(col, min_value=0, step=1, format="%d")
    if "Title" in df.columns:
        cfg["Title"] = st.column_config.TextColumn("Title", width="large")
    base_hash = hashlib.md5(df.to_csv(index=False).encode("utf-8")).hexdigest()
    locked = [c for c in DISABLED_COLUMNS if c in df.columns]
    edited_df = st.data_editor(
        to_editable(df),
        width="stretch",
        hide_index=True,
        num_rows="fixed",
        disabled=locked,
        column_order=list(df.columns) if show_all else [c for c in PREVIEW_COLUMNS if c in df.columns],
        column_config=mark_columns(cfg, disabled=locked, columns=df.columns),
        key=f"preview-{pdf.name}-{pdf.size}-{base_hash}",
    )
    df = from_editable(edited_df, list(df.columns))
    # Type obligatoire : un produit sans Type doit être signalé AVANT de générer le CSV (Type éventuellement modifié ci-dessus)
    first_rows = df[df["Title"].astype(str).str.strip() != ""] if "Title" in df.columns else df.iloc[0:0]
    untyped = sorted(set(first_rows.loc[first_rows["Type"].astype(str).str.strip() == "", "Title"])) if "Type" in df.columns else []
    confirmed = True
    if untyped:
        st.warning(
            f"**{len(untyped)} produit(s) sans Type Shopify** : choisissez un Type dans le tableau ci-dessus, complétez la "
            "fiche de leur famille (Catalogue produits → « 👕 Familles de produits »), "
            "ou confirmez pour télécharger quand même."
        )
        st.button("👕 Compléter les familles de produits", key="fix-untyped-families", on_click=open_section,
                  args=(S_FAMILIES,), help="La facture reste déposée : « Convertir une facture » y ramène.")
        with st.expander("Voir les produits sans Type"):
            st.markdown("\n".join(f"- {t}" for t in untyped))
        confirmed = st.checkbox("Je confirme : télécharger avec des Types vides", key=f"untyped-{pdf.name}-{pdf.size}")
    st.download_button(
        "📥 Télécharger le CSV Shopify",
        data=df.to_csv(index=False).encode("utf-8"),
        file_name=f"shopify_import_{date.today():%Y-%m-%d}.csv",
        mime="text/csv",
        type="primary",
        disabled=not confirmed,
    )
