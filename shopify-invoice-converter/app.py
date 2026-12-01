"""Interface Streamlit : choix du modèle fournisseur puis conversion facture/BL -> CSV Shopify.

Point d'entrée : réglages de la page, journal, connexion à la config, chargement de la config et choix de la page.
Les pages sont dans interface/ ; le métier dans converter/ ; la config et son stockage dans stockage/.
"""
from __future__ import annotations

import logging
from functools import partial

import streamlit as st

from converter.analysis import AUTO
from converter.logos import model_cards
from converter.sizes import DOC_SIZES, chart_names, charts_from_doc

from stockage.config import load_formats, load_json, set_store, template_columns
from stockage.journal import setup_logging

from interface.accueil import back_home, render_home, render_landing, render_suppliers, use_model
from interface.assistant import render_wizard
from interface.bandeau import render_breadcrumb, render_header, render_prefs_button
from interface.etat import (
    HOME, PREFS, S_FAMILIES, S_SHEET, SETTINGS, SUPPLIERS_PAGE, WIZARD, AppData, init_session, init_store, open_section, ss,
)
from interface.page_analyse import render_convert, render_model_header
from interface.page_parametres import render_settings
from interface.page_preferences import render_preferences
from interface.theme import apply_theme

setup_logging()  # idempotent : console + fichier logs/ + tampon mémoire affiché dans l'interface
log = logging.getLogger("converter.app")

st.set_page_config(page_title="Wall Street Skateshop Shopify Tools", page_icon="🛍️", layout="wide")
apply_theme()  # thème choisi et feuille de style commune (interface/theme.py)

init_session()
store, store_error = init_store()
set_store(store)  # None -> fichiers JSON locaux de secours

# ----------------------------- En-tête -----------------------------
render_prefs_button()
render_header()
render_breadcrumb()

# Préférences : indépendantes de la configuration
# Préférences (et « Système et dépannage ») : indépendantes de la configuration, le diagnostic y reste accessible
if ss.page == PREFS:
    render_preferences(store_error)
    st.stop()

# Avant le chargement de la config : Catalogue produits et Fournisseurs restent accessibles si la config est invalide.
if ss.page == SETTINGS:
    render_settings()
    st.stop()
if ss.page == SUPPLIERS_PAGE:
    render_suppliers()
    st.stop()

data = AppData()
config_error = None
try:
    data.rules = load_json("product_rules.json")
    data.type_mapping = load_json("product_type_mapping.json")
    data.collections = load_json("collections.json")
    data.formats_doc = load_json("supplier_formats.json")
    sizes_doc = load_json(DOC_SIZES)
    data.size_charts, data.size_chart_names = charts_from_doc(sizes_doc), chart_names(sizes_doc)
    data.profiles, data.templates, _format_problems = load_formats()
except (OSError, ValueError) as exc:  # inclut FileNotFoundError et StorageError
    log.error("Chargement de la configuration impossible : %s", exc, exc_info=True)
    config_error = str(exc)
    st.error(f"Configuration invalide : {exc}. Corrigez-la dans le Catalogue produits (détail : Préférences → Santé).")
    st.button("🏷️ Corriger dans le Catalogue produits", type="primary", on_click=open_section, args=(S_FAMILIES,),
              key="fix-config")
if store_error:
    c_err, c_diag = st.columns([4, 1], vertical_alignment="center")
    c_err.error("Google Sheets indisponible : mode fichiers locaux.")
    c_diag.button("📚 Voir le diagnostic", width="stretch", on_click=open_section, args=(S_SHEET,), key="sheet-diag",
                  help="Préférences → Système et dépannage → Base de données Google Sheet")
if ss.page == HOME:
    render_landing()
    st.stop()
if config_error:  # l'analyse a besoin d'une config valide
    st.stop()

try:
    data.columns = template_columns(ss.opt_template)
except (OSError, ValueError) as exc:  # template personnalisé illisible : on revient à celui du dépôt
    log.warning("Template Shopify personnalisé illisible (%s) : template du dépôt utilisé", exc)
    st.warning(f"Template Shopify personnalisé illisible ({exc}) : le template du dépôt est utilisé.")
    ss.opt_template, ss.opt_template_name = None, ""
    data.columns = template_columns()

# ----------------------------- Mise en page -----------------------------
model_cards_list = model_cards(data.formats_doc, data.profiles, data.templates)
if ss.model not in (None, AUTO, WIZARD) and ss.model not in {c.name for c in model_cards_list}:
    st.info(f"Le modèle « {ss.model} » n'existe plus dans la configuration : choisissez-en un autre.")
    ss.model = None
if ss.model is None:
    render_home(model_cards_list, data.templates)
elif ss.model == WIZARD:
    render_wizard(on_exit=back_home, on_use=partial(use_model, data.templates))
else:
    render_model_header(ss.model, model_cards_list, data.templates)
    render_convert(ss.model, data)
