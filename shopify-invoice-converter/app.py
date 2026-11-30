"""Interface Streamlit : choix du modèle fournisseur puis conversion facture/BL -> CSV Shopify."""
from __future__ import annotations

import base64
import hashlib
import logging
import os
from datetime import date
from pathlib import Path

import streamlit as st

from converter.analysis import AUTO, METHOD_TEMPLATE, Analysis, analyze
from converter.config import (
    CONFIG_DIR, LOGO_DIR, config_health, get_store, load_formats, load_json, save_json, set_store, template_columns,
)
from converter.breakdown import TypeCount, type_breakdown
from converter.config_ui import render_business_config, render_raw_json
from converter.debug_ui import render_debug, render_supplier_section
from converter.template_wizard_ui import WizardPdf, render_wizard, start_wizard
from converter.diagnostics import secrets_toml_problem
from converter.diagnostics_ui import render_diagnostics
from converter.formats import archive_version, supplier_versions, version_caption
from converter.logs import setup_logging
from converter.logos import logo_thumbnail, model_cards, resolve_logo, symbol_image
from converter.model_check import ModelCheck, check_model
from converter.models import df_to_items, items_to_df
from converter.normalizer import normalize_item
from converter.preview_edit import DISABLED_COLUMNS, SELECT_COLUMNS, dropdown_options, from_editable, to_editable
from converter.shopify_builder import build_dataframe
from converter.sizes import DOC_SIZES, SIZE_SYSTEMS, chart_names, charts_from_doc
from converter.storage import DOC_FORMATS, LocalJsonStore, StorageError, build_store

SIZES_FROM_FORMAT = "Selon le format fournisseur"
SIZES_FR = "FR / EU (aucune conversion)"
NO_CHART = "—"
GRID_COLUMNS = 5  # cases par ligne sur la page d'accueil
TYPE_GRID_COLUMNS = 5  # cartes par ligne dans la répartition par type (étape 2)
TYPE_CHART_MIN = 3  # graphique de la répartition proposé à partir de ce nombre de types

PREVIEW_COLUMNS = [
    "Title", "URL handle", "Vendor", "Type", "Tags", "SKU", "Barcode",
    "Option1 name", "Option1 value", "Option2 name", "Option2 value",
    "Price", "Cost per item", "Inventory quantity",
]

setup_logging()  # idempotent : console + fichier logs/ + tampon mémoire affiché dans l'interface
log = logging.getLogger("converter.app")

st.set_page_config(page_title="Wall Street Skateshop Shopify Tools", page_icon="🛍️", layout="wide")


# ----------------------------- Helpers -----------------------------
def _read_secrets() -> tuple[dict, str | None]:
    """Lit les secrets Streamlit. Retourne (secrets, message d'erreur). Ne masque plus les erreurs."""
    secrets: dict = {}
    try:
        for key in ("gcp_service_account", "config_sheet"):
            if key in st.secrets:
                secrets[key] = dict(st.secrets[key])
    except FileNotFoundError:
        # Streamlit lève la MÊME erreur pour « fichier absent » et « TOML invalide » : on les distingue.
        problem = secrets_toml_problem()
        if problem:
            log.error("secrets.toml présent mais invalide : %s", problem)
            return {}, f"secrets.toml invalide — {problem}"
        log.info("Aucun fichier secrets.toml trouvé (mode local si aucune variable d'environnement)")
    except Exception as exc:  # noqa: BLE001 - TOML invalide, etc. : on le journalise ET on l'affiche
        log.error("Lecture des secrets Streamlit impossible : %s: %s", type(exc).__name__, exc, exc_info=True)
        return {}, f"{type(exc).__name__}: {exc}"
    log.info("Secrets Streamlit lus : sections %s", sorted(secrets))
    return secrets, None


@st.cache_resource(show_spinner="Connexion à la base de configuration…")
def _init_store():
    """Crée le backend de config une seule fois par processus. Retourne (store | None, message d'erreur | None)."""
    secrets, secrets_error = _read_secrets()
    if secrets_error:
        return None, f"Secrets illisibles : {secrets_error}"
    try:
        store = build_store(secrets, os.environ, LocalJsonStore(CONFIG_DIR))
        log.info("Backend de configuration actif : %s", store.description)
        return store, None
    except StorageError as exc:
        log.error("Échec de connexion à la base de configuration : %s", exc)
        return None, str(exc)


@st.cache_data(show_spinner=False)
def _analyze(file_bytes: bytes, choice: str, profiles: dict[str, list[str]], templates: dict[str, dict],
             versions: tuple[str, ...] = ()) -> Analysis:
    """Analyse complète du PDF (toutes méthodes + traces pour le mode debug), mise en cache par contenu."""
    return analyze(file_bytes, choice, profiles, templates, versions)


def _size_settings(chosen, key: str) -> tuple[str, str]:
    """(système des tailles du document, tableau par défaut) : d'après le modèle fournisseur, modifiables ici."""
    template = templates.get(chosen.name, {}) if chosen.method == METHOD_TEMPLATE else {}
    c_sys, c_chart = st.columns(2)
    choice = c_sys.selectbox(
        "Tailles du document",
        [SIZES_FROM_FORMAT, SIZES_FR, *SIZE_SYSTEMS],
        key=f"sizes-{key}",
        help="Tailles US/UK converties en tailles françaises avec le tableau associé au type de produit "
        "(Paramètres Shopify → Données métier → Tailles). Une taille écrite « US 9 » est toujours convertie ; S, M, L… jamais.",
    )
    system = {SIZES_FROM_FORMAT: template.get("size_system", ""), SIZES_FR: ""}.get(choice, choice)
    options = [NO_CHART, *size_chart_names]
    default = template.get("size_chart", "")
    chart = c_chart.selectbox(
        "Tableau de tailles si le type de produit n'en a pas",
        options,
        index=options.index(default) if default in options else 0,
        key=f"chart-{key}",
        disabled=not system,
        help="Ex. « Chaussures » pour un fournisseur de chaussures dont les désignations ne disent pas « shoe ».",
    )
    if system:
        st.caption(f"📏 Tailles **{system}** converties en tailles françaises à l'étape 3 (colonne Option1 value du CSV).")
    return system, "" if chart == NO_CHART else chart


@st.cache_data(show_spinner=False)
def _card_image(path: str, name: str, mtime: float) -> bytes:
    """Miniature homogène d'un logo (ou pastille d'initiales), recalculée si le fichier change (`mtime`)."""
    return logo_thumbnail(Path(path) if path else None, name)


def _logo_image(name: str, logo: str) -> bytes:
    """Logo du fournisseur au format des cartes ; pastille d'initiales si absent ou illisible."""
    path = resolve_logo(logo, name, LOGO_DIR)
    try:
        mtime = path.stat().st_mtime if path else 0.0
    except OSError:
        path, mtime = None, 0.0
    return _card_image(str(path) if path else "", name, mtime)


@st.cache_data(show_spinner=False)
def _symbol_image(symbol: str) -> bytes:
    return symbol_image(symbol)


# ----------------------------- Réglages (conservés pendant la session) -----------------------------
# Les réglages vivent dans la page « Paramètres Shopify » : leurs valeurs sont gardées dans la session (clés opt_*)
# pour survivre au changement de page (Streamlit oublie les widgets d'une page quittée).
ss = st.session_state
for _key, _default in {"opt_debug": False, "opt_fallback_price": False, "opt_coef": 2.4, "opt_tva": 20.0,
                       "opt_template": None, "opt_template_name": ""}.items():
    ss.setdefault(_key, _default)
# Page affichée : accueil (2 boutons), analyse de facture (grille, assistant, analyse) ou Paramètres Shopify
HOME, ANALYZE, SETTINGS = "accueil", "analyser", "parametres"
# Sections de la page Paramètres Shopify (clé -> libellé du menu)
S_DATA, S_CONVERT, S_HEALTH, S_SHEET, S_ADVANCED = "data", "convert", "health", "sheet", "advanced"
SETTINGS_SECTIONS = {
    S_DATA: "🗂️ Données métier",
    S_CONVERT: "💶 Réglages de conversion",
    S_HEALTH: "📋 Santé de la configuration",
    S_SHEET: "📚 Base de données Google Sheet",
    S_ADVANCED: "🛠️ Avancé",
}
if ss.get("page") not in (HOME, ANALYZE, SETTINGS):
    ss.page = HOME
if ss.get("settings_section") not in SETTINGS_SECTIONS:
    ss.settings_section = S_DATA
# Modèle choisi sur la page d'accueil (None = accueil, WIZARD = assistant de création) et facture déjà déposée dans
# l'assistant, reprise par l'écran d'analyse (« Utiliser ce modèle maintenant avec cette facture »)
WIZARD = "__assistant__"
ss.setdefault("model", None)
ss.setdefault("model_version", "")  # version imposée du modèle (clé) ; vide = automatique (celle qui lit le mieux)
ss.setdefault("preloaded_pdf", None)

store, store_error = _init_store()
set_store(store)  # None -> fichiers JSON locaux de secours


def _go(page: str) -> None:
    """Change de page. Le modèle ouvert et le PDF déposé sont conservés : « Analyser une facture » y ramène."""
    ss.page = page


def _open_section(section: str) -> None:
    """Ouvre une section de la page Paramètres Shopify (depuis l'accueil ou un lien interne)."""
    ss.page, ss.settings_section, ss.w_section = SETTINGS, section, section


def _keep_section() -> None:
    ss.settings_section = ss.w_section


def _advanced_settings() -> None:
    ss.opt_debug = st.toggle(
        "🐞 Mode debug",
        value=ss.opt_debug,
        key="w_debug",
        help="Affiche sous le PDF déposé tout ce que l'application en extrait (texte, colonnes, lignes, méthodes testées).",
    )
    st.divider()
    st.markdown("**🧾 JSON brut de la configuration**")
    render_raw_json()


def _conversion_settings() -> None:
    st.markdown("**💶 Prix de vente de secours**")
    ss.opt_fallback_price = st.toggle(
        "Calculer un prix quand le prix public TTC est absent de la facture",
        value=ss.opt_fallback_price,
        key="w_fallback_price",
        help="Désactivé (recommandé) : un prix absent de la facture reste vide dans le CSV, il n'est jamais inventé.",
    )
    st.caption("Si activé : prix = coût × coefficient × (1 + TVA), avec une alerte sur chaque ligne concernée.")
    c_coef, c_tva = st.columns(2)
    ss.opt_coef = c_coef.number_input(
        "Coefficient multiplicateur", 1.0, 10.0, float(ss.opt_coef), 0.1, key="w_coef", disabled=not ss.opt_fallback_price,
    )
    ss.opt_tva = c_tva.number_input(
        "Taux de TVA (%)", 0.0, 30.0, float(ss.opt_tva), 0.5, key="w_tva", disabled=not ss.opt_fallback_price,
    )
    st.divider()
    st.markdown("**🧩 Template Shopify (avancé)**")
    st.caption("Fichier CSV dont les colonnes (et leur ordre) définissent le CSV généré. Par défaut : le template du dépôt.")
    upload = st.file_uploader("Remplacer le template", type=["csv"], key="w_template")
    if upload is not None:
        ss.opt_template, ss.opt_template_name = upload.getvalue(), upload.name
    if ss.opt_template:
        try:
            st.success(f"Template personnalisé : **{ss.opt_template_name}** ({len(template_columns(ss.opt_template))} colonnes)")
        except (OSError, ValueError) as exc:
            st.error(f"Template illisible : {exc}")
        if st.button("↩️ Revenir au template par défaut", key="w_template_reset"):
            ss.opt_template, ss.opt_template_name = None, ""
            st.rerun()
    else:
        st.caption(f"Template utilisé : template du dépôt ({len(template_columns())} colonnes).")


def _storage_settings() -> None:
    if store_error:
        st.error(f"Google Sheets indisponible : {store_error}")
        st.caption("Mode de secours : fichiers JSON locaux. Le diagnostic ci-dessous localise le blocage.")
        if st.button("🔁 Réessayer la connexion", help="Après correction des secrets ou du partage du Sheet"):
            _init_store.clear()
            log.info("Nouvelle tentative de connexion demandée par l'utilisateur")
            st.rerun()
    active = get_store()
    if active.url:
        st.success(f"Connecté à {active.description}")
        c_open, c_reload = st.columns(2)
        c_open.link_button("📄 Ouvrir le Google Sheet", active.url, width="stretch")
        if c_reload.button("🔄 Recharger", width="stretch", help="Relit le Google Sheet (utile après une modification directe)"):
            active.refresh()
            st.rerun()
    elif not store_error:
        st.info(f"{active.description}")
        st.caption("Pour partager la config en équipe, connectez un Google Sheet (voir README).")
    st.divider()
    secrets, secrets_error = _read_secrets()
    render_diagnostics(secrets, dict(os.environ), secrets_error)


def _health_points() -> tuple[list[str], str | None]:
    """(points de configuration à compléter, erreur de lecture éventuelle) : calcul dans converter/config.py."""
    try:
        return config_health(
            load_json("product_rules.json"), load_json("product_type_mapping.json"), load_json("collections.json"),
            load_json("supplier_formats.json"), load_json(DOC_SIZES),
        ), None
    except (OSError, ValueError) as exc:
        return [], str(exc)


def _health_settings() -> None:
    st.caption(
        "Points de la configuration métier à compléter ou à corriger (marques, types, Product Types, collections, "
        "modèles de facture, tailles). Corrigez-les dans la section « 🗂️ Données métier » : ce diagnostic "
        "se met à jour à chaque enregistrement."
    )
    st.button("🗂️ Ouvrir les données métier", on_click=_open_section, args=(S_DATA,), key="health-to-data")
    health, error = _health_points()
    if error:
        st.error(f"Configuration illisible : {error}")
        return
    if not health:
        st.success("Configuration complète ✅")
        return
    st.warning(f"**{len(health)} point(s) de configuration à compléter**")
    st.markdown("\n".join(f"- {h}" for h in health))


def render_settings() -> None:
    """Page Paramètres Shopify : menu des sections à gauche, section choisie à droite."""
    health, error = _health_points()
    count = " ⚠️" if error else (f" ({len(health)})" if health else "")
    if ss.get("w_section") not in SETTINGS_SECTIONS:  # widget oublié après un changement de page
        ss.w_section = ss.settings_section
    c_menu, c_body = st.columns([1, 4], gap="large")
    with c_menu, st.container(border=True):
        st.radio(
            "Section", list(SETTINGS_SECTIONS), key="w_section", on_change=_keep_section, label_visibility="collapsed",
            format_func=lambda s: SETTINGS_SECTIONS[s] + (count if s == S_HEALTH else ""),
        )
    with c_body:
        st.subheader(SETTINGS_SECTIONS[ss.settings_section])
        if ss.settings_section == S_DATA:
            render_business_config()
        elif ss.settings_section == S_CONVERT:
            _conversion_settings()
        elif ss.settings_section == S_HEALTH:
            _health_settings()
        elif ss.settings_section == S_SHEET:
            _storage_settings()
        else:
            _advanced_settings()


def render_landing() -> None:
    """Accueil : deux grandes entrées, l'analyse de facture et les paramètres."""
    st.write("")
    c_analyze, c_settings = st.columns(2, gap="large")
    with c_analyze, st.container(border=True):
        st.markdown("## 🧾 Analyser une facture")
        st.markdown("Choisissez le fournisseur, déposez le PDF, vérifiez les lignes, téléchargez le CSV prêt à importer.")
        if ss.model == WIZARD:  # travail en cours : « Analyser une facture » y ramène
            st.caption("En cours : assistant de création de modèle.")
        elif ss.model:
            pdf = f" · facture **{ss.preloaded_pdf.name}**" if ss.get("preloaded_pdf") else ""
            st.caption(f"En cours : modèle **{ss.model}**{pdf}.")
        st.button("Analyser une facture →", type="primary", width="stretch", on_click=_go, args=(ANALYZE,),
                  key="landing-analyze")
    with c_settings, st.container(border=True):
        st.markdown("## ⚙️ Paramètres Shopify")
        st.markdown("Marques, types, collections, modèles de facture, Google Sheet, diagnostic et réglages.")
        health, error = _health_points()
        if error:
            st.caption("⚠️ Configuration illisible : à corriger ici.")
        elif health:
            st.caption(f"📋 {len(health)} point(s) de configuration à compléter.")
        st.button("Paramètres Shopify →", width="stretch", on_click=_go, args=(SETTINGS,), key="landing-settings")


BRAND_LOGO = Path(__file__).parent / "assets" / "brand" / "wallstreet-logo.png"
HEADER_TAGLINE = "Factures fournisseurs → CSV Shopify"


@st.cache_data(show_spinner=False)
def _brand_logo_b64(path: str, mtime: float) -> str:
    """Logo du shop encodé en base64 (st.html ne lit pas les fichiers locaux), recalculé si le fichier change."""
    return base64.b64encode(Path(path).read_bytes()).decode("ascii")


def render_header() -> None:
    """Bandeau commun à toutes les pages : logo, titre, accroche, planche animée et bouton Aide.

    HTML/CSS injecté via st.html : classes préfixées `ws-hdr-` pour ne rien toucher d'autre, couleurs en
    `currentColor` pour suivre le thème clair/sombre, aucune ressource externe. Fragilité : dépend du rendu
    de st.html (DOM principal, HTML filtré par Streamlit : SVG et scripts supprimés, d'où la planche en CSS) ;
    à revérifier après une mise à jour de Streamlit.
    """
    try:
        logo = f'<img class="ws-hdr-logo" alt="Wall Street Skateshop" src="data:image/png;base64,' \
               f'{_brand_logo_b64(str(BRAND_LOGO), BRAND_LOGO.stat().st_mtime)}">'
    except OSError:  # logo absent : le bandeau s'affiche sans
        logo = ""

    # Mise en page et animations. Tout est dans @media (prefers-reduced-motion: no-preference) :
    # si le système demande moins d'animations, la planche reste posée, immobile.
    css = """
    <style>
    .ws-hdr { display: flex; flex-wrap: wrap; align-items: center; gap: .4rem 1rem; }
    .ws-hdr-logo { height: clamp(52px, 6vw, 80px); border-radius: 10px; outline: 1px solid rgba(128,128,128,.35); }
    .ws-hdr-title { margin: 0; padding: 0; font: italic 900 clamp(1.4rem, 3vw, 2.3rem)/1.05 Impact, "Arial Black", system-ui, sans-serif;
                    text-transform: uppercase; letter-spacing: .01em; }
    /* « Shopify Tools » en étiquette penchée, comme le cartouche STREET du logo */
    .ws-hdr-tag { display: inline-block; margin-left: .15em; padding: .02em .35em; border-radius: 5px; transform: skew(-8deg);
                  background: #ff5a1f; color: #fff; white-space: nowrap; }
    .ws-hdr-tagline { margin-top: .3rem; opacity: .7; font-size: .95rem; }
    /* Piste : ligne de sol + trottoir ; overflow caché pour que la planche entre et sorte du cadre */
    .ws-hdr-track { position: relative; flex-basis: 100%; height: 40px; overflow: hidden; }
    .ws-hdr-track::after { content: ""; position: absolute; left: 0; right: 0; bottom: 0; height: 2px;
                           background: currentColor; opacity: .2; }
    .ws-hdr-curb { position: absolute; left: 60%; bottom: 2px; width: 38px; height: 7px; border-radius: 2px 2px 0 0;
                   border-top: 3px solid #ff5a1f; background: rgba(128,128,128,.35); }
    /* Planche : `mover` traverse la piste, `deck` fait l'ollie au passage du trottoir */
    .ws-hdr-mover { position: absolute; inset: 0; transform: translateX(calc(8% + 64px)); }
    .ws-hdr-deck { position: absolute; left: -64px; bottom: 2px; width: 56px; height: 18px; }
    .ws-hdr-plank { position: absolute; left: 7px; right: 7px; top: 5px; height: 4px; border-radius: 2px;
                    background: currentColor; }
    .ws-hdr-plank::before, .ws-hdr-plank::after { content: ""; position: absolute; top: 0; width: 9px; height: 4px;
                                                  border-radius: 2px; background: currentColor; }
    .ws-hdr-plank::before { left: -7px; transform-origin: right center; transform: rotate(25deg); }
    .ws-hdr-plank::after { right: -7px; transform-origin: left center; transform: rotate(-25deg); }
    .ws-hdr-wheel { position: absolute; bottom: 0; width: 8px; height: 8px; border-radius: 50%; background: #ff5a1f; }
    .ws-hdr-w1 { left: 11px; } .ws-hdr-w2 { left: 37px; }
    @media (prefers-reduced-motion: no-preference) {
      /* Un passage de ~5 s toutes les 16 s, départ après 3 s pour ne pas rejouer dès qu'on clique */
      .ws-hdr-mover { transform: translateX(0); animation: ws-hdr-roll 16s linear 3s infinite backwards; }
      .ws-hdr-deck { animation: ws-hdr-ollie 16s linear 3s infinite; }
      /* Survol du bandeau : le logo fait un kickflip */
      .ws-hdr:hover .ws-hdr-logo { animation: ws-hdr-kickflip .7s ease-out; }
    }
    @keyframes ws-hdr-roll { 0% { transform: translateX(0); } 35%, 100% { transform: translateX(calc(100% + 64px)); } }
    @keyframes ws-hdr-ollie {
      0%, 16% { transform: none; }
      18% { transform: translateY(-5px) rotate(-14deg); }
      21% { transform: translateY(-18px) rotate(0); }
      24% { transform: translateY(-5px) rotate(6deg); }
      25.5%, 100% { transform: none; }
    }
    @keyframes ws-hdr-kickflip { 0% { transform: none; } 50% { transform: translateY(-6px) rotateY(180deg); }
                                 100% { transform: rotateY(360deg); } }
    @media (max-width: 640px) { .ws-hdr-tagline { font-size: .85rem; } }
    </style>
    """
    # Planche dessinée en CSS (st.html filtre le SVG) : plateau à kicktails + deux roues orange
    board = ('<span class="ws-hdr-deck"><span class="ws-hdr-plank"></span>'
             '<span class="ws-hdr-wheel ws-hdr-w1"></span><span class="ws-hdr-wheel ws-hdr-w2"></span></span>')
    c_title, c_buttons = st.columns([3, 1], vertical_alignment="center")
    with c_title:
        st.html(
            css + '<div class="ws-hdr">' + logo
            + '<div><h1 class="ws-hdr-title">Wall Street Skateshop <span class="ws-hdr-tag">Shopify Tools</span></h1>'
            + f'<div class="ws-hdr-tagline">{HEADER_TAGLINE}</div></div>'
            + '<div class="ws-hdr-track" aria-hidden="true"><div class="ws-hdr-curb"></div>'
            + f'<div class="ws-hdr-mover">{board}</div></div></div>'
        )
    with c_buttons:
        with st.popover("❓ Aide", width="stretch"):
            st.markdown(
                "1. **Choisissez** le modèle de facture du fournisseur (ou la détection automatique). Fournisseur absent : "
                "« ➕ Créer un nouveau modèle » vous guide pas à pas.\n"
                "2. **Déposez** la facture ou le BL (PDF texte) : un contrôle vérifie que le PDF correspond bien à ce fournisseur.\n"
                "3. **Vérifiez** les lignes extraites ; corrigez dans le tableau si besoin.\n"
                "4. **Téléchargez** le CSV et importez-le dans Shopify.\n\n"
                "Les alertes ⚠️ indiquent ce qui mérite un coup d'œil (marque inconnue, total incohérent…).\n\n"
                "Réglages, configuration et diagnostic : page **⚙️ Paramètres Shopify**, depuis l'accueil 🏠."
            )


def render_breadcrumb() -> None:
    """Fil d'Ariane (page courante en gras) et retour à l'accueil, sur toutes les pages sauf l'accueil."""
    trail = ["🏠 Accueil"]
    if ss.page == ANALYZE:
        step = {None: "Choix du modèle", WIZARD: "Assistant de création de modèle"}.get(ss.model, f"Modèle {ss.model}")
        trail += ["🧾 Analyser une facture", step]
    elif ss.page == SETTINGS:
        trail += ["⚙️ Paramètres Shopify", SETTINGS_SECTIONS[ss.settings_section]]
    c_trail, c_home = st.columns([5, 1], vertical_alignment="center")
    c_trail.markdown(" › ".join([*trail[:-1], f"**{trail[-1]}**"]))
    if ss.page != HOME:
        c_home.button("🏠 Accueil", width="stretch", on_click=_go, args=(HOME,), key="go-home")


debug, coef, tva = ss.opt_debug, ss.opt_coef, ss.opt_tva

# ----------------------------- En-tête -----------------------------
render_header()
render_breadcrumb()

# Avant le chargement de la config : Paramètres Shopify reste accessible même si la config est invalide.
if ss.page == SETTINGS:
    render_settings()
    st.stop()

config_error = None
try:
    rules = load_json("product_rules.json")
    type_mapping = load_json("product_type_mapping.json")
    collections = load_json("collections.json")
    formats_doc = load_json("supplier_formats.json")
    sizes_doc = load_json(DOC_SIZES)
    size_charts, size_chart_names = charts_from_doc(sizes_doc), chart_names(sizes_doc)
    profiles, templates, _format_problems = load_formats()
except (OSError, ValueError) as exc:  # inclut FileNotFoundError et StorageError
    log.error("Chargement de la configuration impossible : %s", exc, exc_info=True)
    config_error = str(exc)
    st.error(f"Configuration invalide : {exc}. Corrigez-la dans la page Paramètres Shopify.")
    st.button("⚙️ Corriger dans Paramètres Shopify", type="primary", on_click=_open_section, args=(S_DATA,),
              key="fix-config")
if store_error:
    st.error("Google Sheets indisponible : mode fichiers locaux. Détail dans Paramètres Shopify → Base de données Google Sheet.")
if ss.page == HOME:
    render_landing()
    st.stop()
if config_error:  # l'analyse a besoin d'une config valide
    st.stop()

try:
    columns = template_columns(ss.opt_template)
except (OSError, ValueError) as exc:  # template personnalisé illisible : on revient à celui du dépôt
    log.warning("Template Shopify personnalisé illisible (%s) : template du dépôt utilisé", exc)
    st.warning(f"Template Shopify personnalisé illisible ({exc}) : le template du dépôt est utilisé.")
    ss.opt_template, ss.opt_template_name = None, ""
    columns = template_columns()


# ----------------------------- Analyser une facture : choix du modèle -----------------------------
def _pick_model(name: str) -> None:
    """Ouvre un modèle : un fournisseur (version automatique), ou une version précise (« Carhartt WIP · v1 »)."""
    supplier = templates.get(name, {}).get("supplier", name)
    ss.model, ss.model_version = supplier, "" if name == supplier else name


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


def _back_home() -> None:
    """« ← Changer de modèle » et sortie de l'assistant : retour à la grille des modèles (pas à l'accueil)."""
    ss.model, ss.preloaded_pdf, ss.model_version = None, None, ""  # le PDF déposé est oublié avec l'écran d'analyse
    ss.pop("wiz", None)


def _start_wizard() -> None:
    """Case « ➕ Créer un nouveau modèle » : ouvre l'assistant (template_wizard_ui.py)."""
    start_wizard()
    ss.model = WIZARD


def _edit_model(name: str, pdf_name: str, data: bytes) -> None:
    """« ✏️ Modifier ce modèle » : l'assistant s'ouvre avec ce modèle et la facture déjà déposée."""
    start_wizard(name, WizardPdf(pdf_name, data))
    ss.model = WIZARD


def _use_model(name: str, pdf: WizardPdf | None) -> None:
    """Depuis l'assistant : ouvre le modèle (version automatique), avec la facture de l'assistant déjà déposée."""
    ss.model, ss.preloaded_pdf, ss.model_version = templates.get(name, {}).get("supplier", name), pdf, ""
    ss.pop("wiz", None)


def render_home(cards) -> None:
    """Grille des modèles fournisseurs (page « Analyser une facture »)."""
    st.subheader("Choisissez un modèle de facture de fournisseur")
    st.caption(
        "Modèles enregistrés dans Paramètres Shopify → Données métier → Modèles de facture. "
        "« Détection automatique » teste tous les modèles et retient le plus cohérent."
    )
    # (image, libellé du bouton, callback, argument) : créer, détection automatique, puis un modèle par fournisseur
    entries = [
        (_symbol_image("+"), "➕ Créer un nouveau modèle", _start_wizard, None),
        (_symbol_image("AUTO"), AUTO, _pick_model, AUTO),
        *((_logo_image(c.name, c.logo), c.name + (f" ({c.versions} versions)" if c.versions > 1 else ""), _pick_model, c.name)
          for c in cards),
    ]
    for start in range(0, len(entries), GRID_COLUMNS):
        cols = st.columns(GRID_COLUMNS)  # cases vides en fin de ligne : largeur des cartes constante
        for n, (col, (image, label, callback, arg)) in enumerate(zip(cols, entries[start : start + GRID_COLUMNS]), start=start):
            with col, st.container(border=True):
                st.image(image, width="stretch")
                st.button(label, key=f"home-card-{n}", width="stretch", on_click=callback, args=() if arg is None else (arg,))


def render_model_header(choice: str, cards) -> None:
    """Rappel du modèle choisi (logo + nom) et retour à la grille des modèles."""
    card = next((c for c in cards if c.name == choice), None)
    c_logo, c_name, c_back = st.columns([1, 4, 1.4], vertical_alignment="center")
    c_logo.image(_logo_image(card.name, card.logo) if card else _symbol_image("AUTO"), width="stretch")
    c_name.subheader(f"Modèle : {choice}")
    c_back.button("← Changer de modèle", width="stretch", on_click=_back_home, key="back-home")
    versions = supplier_versions(templates).get(choice, [])
    if len(versions) > 1:
        render_versions(choice, versions)


def render_versions(choice: str, versions: list[str]) -> None:
    """Choix de la version du modèle (automatique par défaut) et archivage d'une version."""
    if ss.model_version not in versions:
        ss.model_version = ""
    options = ["", *versions]
    labels = {"": "Automatique : la version qui lit le mieux la facture",
              **{k: version_caption(templates[k], current=k == choice) for k in versions}}
    c_pick, c_manage = st.columns([3, 2], vertical_alignment="bottom")
    pick = c_pick.selectbox("Version du modèle", options, index=options.index(ss.model_version), format_func=labels.get,
                            help="Un fournisseur qui change la présentation de ses factures a plusieurs versions de son modèle : "
                                 "les anciennes restent utilisables pour ses anciennes factures.")
    ss.model_version = pick
    with c_manage.popover("🗂️ Archiver une version", width="stretch"):
        st.caption("Une version archivée n'est plus proposée ni utilisée par la détection. Elle n'est pas supprimée : "
                   "pour la rétablir, Paramètres Shopify → Données métier → Modèles de facture, colonne « Archivée ».")
        for k in versions:
            st.button(f"Archiver {labels[k]}", key=f"archive-{k}", on_click=_archive_version,
                      args=(templates[k]["supplier"], templates[k]["version"]))
    if ss.get("archive_error"):
        st.error(ss.pop("archive_error"))


def render_model_check(check: ModelCheck) -> None:
    """Contrôle du modèle choisi (n° de TVA, autre fournisseur reconnu) : informe, ne bloque jamais."""
    getattr(st, check.level)(check.message)
    if check.suggestion:
        c_switch, c_info = st.columns([2, 3], vertical_alignment="center")
        target = templates.get(check.suggestion, {})
        if target.get("supplier") == ss.model:  # autre version du même modèle
            c_switch.button(f"🔁 Utiliser la version v{target.get('version', 1)}", on_click=_pick_version,
                            args=(check.suggestion,), key="switch-model")
        else:
            c_switch.button(f"🔁 Basculer sur le modèle « {check.suggestion} »", on_click=_pick_model,
                            args=(check.suggestion,), key="switch-model")
        c_info.caption("Ou continuez avec votre choix : cette alerte ne bloque rien.")


# ----------------------------- Analyse de facture -----------------------------
class _PreloadedPdf:
    """Facture reprise de l'assistant, présentée comme un fichier déposé (name, size, getvalue)."""

    def __init__(self, pdf: WizardPdf):
        self.name, self.size, self._data = pdf.name, len(pdf.data), pdf.data

    def getvalue(self) -> bytes:
        return self._data


def _preloaded() -> _PreloadedPdf | None:
    return _PreloadedPdf(ss.preloaded_pdf) if ss.get("preloaded_pdf") else None


def _drop_pdf() -> None:
    ss.preloaded_pdf = None


def _euros(amount: float) -> str:
    return f"{amount:,.2f} €".replace(",", " ")


def render_type_breakdown(rows: list[TypeCount], units: int) -> None:
    """Étape 2 : une carte par type présent dans la facture (calcul dans converter/breakdown.py)."""
    if not rows:
        return
    total = sum(r.units for r in rows)
    check = f"✅ somme = {total} unités" if total == units else f"❌ somme = {total} unités ≠ {units}"
    st.markdown(f"**Répartition par type** · {len(rows)} type(s) · {check}")
    for start in range(0, len(rows), TYPE_GRID_COLUMNS):
        cols = st.columns(TYPE_GRID_COLUMNS)  # cases vides en fin de ligne : largeur des cartes constante
        for col, r in zip(cols, rows[start : start + TYPE_GRID_COLUMNS]):
            # Non reconnu en rouge ; reconnu sans Type Shopify en gris (déjà détaillé dans les alertes)
            delta = "à configurer" if r.unknown else ("Type Shopify vide" if r.shopify_type_missing else None)
            with col, st.container(border=True):
                st.metric(f"{r.icon} {r.label}", r.units, delta=delta, delta_color="inverse" if r.unknown else "off",
                          delta_arrow="off")
                st.caption(f"{r.refs} réf. · {_euros(r.value)}")
    if rows[0].unknown:
        st.caption(
            f"{rows[0].icon} {rows[0].refs} référence(s) sans type : ajoutez un mot-clé de leur désignation dans "
            "Paramètres Shopify → Données métier → « 2 · Types de produit »."
        )
    if len(rows) >= TYPE_CHART_MIN:
        with st.expander("📊 Graphique de la répartition"):
            st.bar_chart({"Type": [f"{r.icon} {r.label}" for r in rows], "Unités": [r.units for r in rows]},
                         x="Type", y="Unités", horizontal=True, sort="-Unités")


def render_convert(choice: str) -> None:
    upload = st.file_uploader("Facture / BL fournisseur (PDF)", type=["pdf"], key="invoice")
    if upload is not None:  # gardée en session : survit au passage par l'accueil ou les Paramètres
        ss.preloaded_pdf = WizardPdf(upload.name, upload.getvalue())
    elif ss.get("preloaded_pdf"):  # facture reprise (assistant ou autre page) : le dépôt ci-dessus est vide
        c_file, c_drop = st.columns([4, 1], vertical_alignment="center")
        c_file.caption(f"📎 Facture en cours : **{ss.preloaded_pdf.name}**")
        c_drop.button("🗑️ Retirer cette facture", width="stretch", on_click=_drop_pdf, key="drop-pdf")
    pdf = upload or _preloaded()
    if not pdf:
        st.info("👆 Déposez un PDF pour commencer. Le fichier reste sur cette session et n'est pas conservé.")
        return

    versions = supplier_versions(templates).get(choice, [])
    forced = ss.model_version if ss.model_version in versions else ""
    try:
        with st.spinner("Analyse du PDF…"):
            if forced:  # version imposée
                analysis = _analyze(pdf.getvalue(), forced, profiles, templates)
            else:  # version automatique : la meilleure lecture parmi les versions du modèle
                analysis = _analyze(pdf.getvalue(), choice, profiles, templates, tuple(versions) if len(versions) > 1 else ())
    except Exception as exc:  # noqa: BLE001 - dernier filet de sécurité UI
        log.error("Erreur inattendue pendant l'analyse de %s : %s", pdf.name, exc, exc_info=True)
        st.error(f"Erreur inattendue pendant l'analyse : {exc}")
        return

    if analysis.error:
        st.error(analysis.error)
    used = analysis.chosen.name if analysis.chosen and analysis.chosen.name in versions else (forced or choice)
    if len(versions) > 1 and not analysis.error:
        st.caption(f"📑 Facture lue avec la version **{version_caption(templates[used], current=used == choice)}** du modèle"
                   + (" (choisie automatiquement)." if not forced else "."))
    read_with = analysis.chosen.name if analysis.chosen else used  # en détection automatique aussi
    forced_checks = (templates.get(read_with) or {}).get("forced_checks") or []
    if forced_checks and not analysis.error:  # modèle enregistré en forçant un contrôle : rappelé à chaque usage
        st.warning("⚠️ Ce modèle a été enregistré en **forçant** des contrôles de l'assistant. Vérifiez ces points sur "
                   "cette facture :\n\n" + "\n".join(f"- {f}" for f in forced_checks))
    if choice != AUTO:  # contrôle de sécurité : même analyse, détection automatique comprise
        render_model_check(check_model(used, templates, analysis))
    if used in templates:
        st.button("✏️ Modifier ce modèle avec cette facture", key="edit-model", on_click=_edit_model,
                  args=(used, pdf.name, pdf.getvalue()),
                  help="Ouvre l'assistant : colonnes, n° de TVA, tailles… avec les contrôles avant enregistrement.")
    if debug:
        # bandeau « modèle utilisé » : réservé au mode debug (création et modification : l'assistant)
        render_supplier_section(analysis, templates, f"{pdf.name}-{pdf.size}")
        with st.expander("🐞 Debug de l'extraction", expanded=bool(analysis.error)):
            render_debug(analysis, key=f"{pdf.name}-{pdf.size}")
    if analysis.error:
        return

    chosen = analysis.chosen
    st.subheader("Étape 2 · Vérifiez les lignes extraites")
    st.caption(
        f"Format utilisé : **{chosen.name}** ({chosen.describe()}) · Modifiez une cellule en double-cliquant, "
        "ajoutez une ligne avec ➕ en bas, supprimez en cochant la ligne puis 🗑️."
    )
    edited = st.data_editor(
        items_to_df(analysis.items),
        num_rows="dynamic",
        width="stretch",
        key=f"editor-{pdf.name}-{pdf.size}-{chosen.name}",
        disabled=["Alertes"],
        column_config={
            "SKU": st.column_config.TextColumn(required=True),
            "Description": st.column_config.TextColumn(width="large"),
            "Qté": st.column_config.NumberColumn(min_value=0, step=1, format="%d"),
            "PU HT (brut)": st.column_config.NumberColumn(format="%.2f €"),
            "PU Net": st.column_config.NumberColumn(format="%.2f €"),
            "Total": st.column_config.NumberColumn(format="%.2f €"),
            "Prix public TTC": st.column_config.NumberColumn(format="%.2f €"),
            "Taille": st.column_config.TextColumn(help="Taille telle qu'écrite sur la facture (convertie en FR à l'étape 3 si besoin)"),
            "Alertes": st.column_config.TextColumn(help="Détectées à l'extraction (non modifiables)"),
        },
    )

    size_system, size_chart = _size_settings(chosen, f"{pdf.name}-{pdf.size}")
    template = templates.get(chosen.name, {}) if chosen.method == METHOD_TEMPLATE else {}
    try:
        products = [
            normalize_item(i, rules, type_mapping, collections, coef, tva, size_system, size_chart, size_charts,
                           fallback_price=ss.opt_fallback_price, default_vendor=template.get("default_vendor", ""),
                           default_type=template.get("default_type", ""))
            for i in df_to_items(edited)
        ]
        df = build_dataframe(products, columns)
    except (KeyError, ValueError) as exc:
        st.error(f"Impossible de générer le CSV : {exc}")
        return
    if df.empty:
        st.warning("Le tableau est vide : ajoutez au moins une ligne.")
        return

    issues = [{"SKU": p.sku, "Alerte": w} for p in products for w in p.warnings]
    units, declared = sum(p.qty for p in products), analysis.declared_units
    st.markdown("**Vue d'ensemble**")
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Lignes lues", len(products), border=True)
    m2.metric("Produits Shopify", df["URL handle"].nunique(), border=True)
    m3.metric(
        "Unités", units,
        delta=None if declared is None else ("= facture" if declared == units else f"facture : {declared}"),
        delta_color="off" if declared in (None, units) else "inverse",
        border=True,
    )
    m4.metric("Valeur d'achat", _euros(sum((p.cost or 0) * p.qty for p in products)), border=True)
    m5.metric("Alertes", len(issues), delta="à vérifier" if issues else "aucune", delta_color="inverse" if issues else "off",
              border=True)

    if declared is None:
        st.caption(f"🔢 Total d'unités de la facture non trouvé dans le PDF : vérifiez à la main qu'il vaut {units}.")
    elif declared == units:
        st.success(f"🔢 Total d'unités rapproché : {units} lues = {declared} annoncées par la facture.")
    else:
        st.error(f"🔢 Écart de quantité : {units} unités lues, la facture en annonce {declared}. Vérifiez les lignes.")

    render_type_breakdown(type_breakdown(products, rules.get("product_types", [])), units)

    if issues:
        grouped: dict[str, list[str]] = {}
        for i in issues:
            grouped.setdefault(i["Alerte"], []).append(i["SKU"])
        with st.expander(f"⚠️ {len(issues)} alerte(s) à vérifier ({len(grouped)} cause(s) différente(s))", expanded=True):
            st.caption("Chaque cause est listée une seule fois, avec les produits concernés et ce qu'il faut faire.")
            for msg, skus in grouped.items():
                shown = ", ".join(dict.fromkeys(skus))
                st.warning(f"{msg}\n\n**Produits concernés ({len(skus)})** : {shown}")

    st.subheader("Étape 3 · Téléchargez le CSV")
    show_all = st.toggle(f"Afficher les {len(columns)} colonnes du template", value=False)
    st.caption(
        "✏️ Cliquez sur une cellule pour la modifier : les listes déroulantes (marque, type, tags, options, statut…) "
        "viennent de la configuration. Le CSV téléchargé reprend vos modifications. "
        "Si vous changez l'étape 2, les modifications de cette étape sont réinitialisées."
    )
    opts = dropdown_options(df, rules, type_mapping, collections, size_charts)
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
    edited_df = st.data_editor(
        to_editable(df),
        width="stretch",
        hide_index=True,
        num_rows="fixed",
        disabled=[c for c in DISABLED_COLUMNS if c in df.columns],
        column_order=list(df.columns) if show_all else [c for c in PREVIEW_COLUMNS if c in df.columns],
        column_config=cfg,
        key=f"preview-{pdf.name}-{pdf.size}-{base_hash}",
    )
    df = from_editable(edited_df, list(df.columns))
    # Type obligatoire : un produit sans Type doit être signalé AVANT de générer le CSV (Type éventuellement modifié ci-dessus)
    first_rows = df[df["Title"].astype(str).str.strip() != ""] if "Title" in df.columns else df.iloc[0:0]
    untyped = sorted(set(first_rows.loc[first_rows["Type"].astype(str).str.strip() == "", "Title"])) if "Type" in df.columns else []
    confirmed = True
    if untyped:
        st.warning(
            f"**{len(untyped)} produit(s) sans Type Shopify** : choisissez un Type dans le tableau ci-dessus, complétez "
            "« 2 · Types de produit » et « 5 · Type Shopify » (Paramètres Shopify → Données métier), "
            "ou confirmez pour télécharger quand même."
        )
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


# ----------------------------- Mise en page -----------------------------
model_cards_list = model_cards(formats_doc, profiles, templates)
if ss.model not in (None, AUTO, WIZARD) and ss.model not in {c.name for c in model_cards_list}:
    st.info(f"Le modèle « {ss.model} » n'existe plus dans la configuration : choisissez-en un autre.")
    ss.model = None
if ss.model is None:
    render_home(model_cards_list)
elif ss.model == WIZARD:
    render_wizard(on_exit=_back_home, on_use=_use_model)
else:
    render_model_header(ss.model, model_cards_list)
    render_convert(ss.model)
