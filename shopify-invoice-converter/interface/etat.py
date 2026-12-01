"""État partagé par les pages : navigation, réglages gardés en session, connexion à la config, données chargées."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
import streamlit as st

from converter.sizes import DOC_SIZES

from stockage.config import CONFIG_DIR, config_health, load_json
from stockage.diagnostic import secrets_toml_problem
from stockage.fiches_config import SCREEN_BRANDS, SCREEN_COLLECTIONS, SCREEN_FAMILIES, SCREEN_SIZES, SCREEN_WORDS
from stockage.sources import LocalJsonStore, StorageError, build_store

log = logging.getLogger("converter.app")

# Page affichée : accueil (2 boutons), analyse de facture (grille, assistant, analyse) ou Paramètres Shopify
HOME, ANALYZE, SETTINGS = "accueil", "analyser", "parametres"
# Vue Préférences (roue crantée en haut à gauche) : thème de l'application ; la connexion viendra ici
PREFS = "preferences"
# Sections de la page Paramètres Shopify (clé -> libellé du menu)
S_DATA, S_CONVERT, S_HEALTH, S_SHEET, S_ADVANCED = "data", "convert", "health", "sheet", "advanced"
# Écrans du catalogue, au premier niveau du menu (ex-sous-sections de « 🗂️ Données métier »)
S_FAMILIES, S_BRANDS, S_COLL, S_SIZES, S_WORDS = "families", "brands", "collections", "sizes", "words"
CATALOG_SCREENS = {
    S_FAMILIES: SCREEN_FAMILIES,
    S_BRANDS: SCREEN_BRANDS,
    S_COLL: SCREEN_COLLECTIONS,
    S_SIZES: SCREEN_SIZES,
    S_WORDS: SCREEN_WORDS,
}
SETTINGS_SECTIONS = {
    **CATALOG_SCREENS,
    # S_DATA: "🗂️ Données métier",  # remplacée par les écrans du catalogue ; ancienne clé redirigée (catalog_section)
    S_CONVERT: "💶 Prix et colonnes du CSV",
    S_HEALTH: "📋 Santé de la configuration",
    S_SHEET: "📚 Base de données Google Sheet",
    S_ADVANCED: "🛠️ Avancé",
}
# Modèle choisi sur la page d'accueil (None = accueil, WIZARD = assistant de création)
WIZARD = "__assistant__"
# Vue « Gérer les fournisseurs » (modèles de facture), sous-vue de la grille comme l'assistant
SUPPLIERS = "__fournisseurs__"

ss = st.session_state


def init_session() -> None:
    """Valeurs par défaut de la session.

    Les réglages vivent dans la page « Paramètres Shopify » : leurs valeurs sont gardées dans la session (clés opt_*)
    pour survivre au changement de page (Streamlit oublie les widgets d'une page quittée).
    """
    for key, default in {"opt_debug": False, "opt_fallback_price": False, "opt_coef": 2.4, "opt_tva": 20.0,
                         "opt_template": None, "opt_template_name": ""}.items():
        ss.setdefault(key, default)
    if ss.get("page") not in (HOME, ANALYZE, SETTINGS, PREFS):
        ss.page = HOME
    if ss.get("settings_section") == S_DATA:  # « Données métier » d'une version précédente : son écran retenu
        ss.settings_section = catalog_section(ss.get("business_section", ""))
    if ss.get("settings_section") not in SETTINGS_SECTIONS:
        ss.settings_section = S_FAMILIES
    # Modèle choisi et facture déjà déposée dans l'assistant, reprise par l'écran d'analyse
    # (« Utiliser ce modèle maintenant avec cette facture »)
    ss.setdefault("model", None)
    ss.setdefault("model_version", "")  # version imposée du modèle (clé) ; vide = automatique (celle qui lit le mieux)
    ss.setdefault("preloaded_pdf", None)


def go(page: str) -> None:
    """Change de page. Le modèle ouvert et le PDF déposé sont conservés : « Analyser une facture » y ramène."""
    ss.page = page


def catalog_section(screen: str) -> str:
    """Clé de section d'un écran du catalogue d'après son libellé (« 👕 Familles de produits ») ; Familles sinon."""
    return next((k for k, s in CATALOG_SCREENS.items() if s == screen), S_FAMILIES)


def open_section(section: str, business: str = "") -> None:
    """Ouvre une section de la page Paramètres Shopify (depuis l'accueil ou un lien interne).

    `business` : libellé d'un écran du catalogue (ex. « 👕 Familles de produits »), forme des anciens appels
    open_section(S_DATA, écran) ; S_DATA seul ouvre Familles.
    """
    if section == S_DATA or business:
        section = catalog_section(business)
    ss.page, ss.settings_section, ss.w_section = SETTINGS, section, section


# ----------------------------- Connexion à la configuration -----------------------------
def read_secrets() -> tuple[dict, str | None]:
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
def init_store():
    """Crée le backend de config une seule fois par processus. Retourne (store | None, message d'erreur | None)."""
    secrets, secrets_error = read_secrets()
    if secrets_error:
        return None, f"Secrets illisibles : {secrets_error}"
    try:
        store = build_store(secrets, os.environ, LocalJsonStore(CONFIG_DIR))
        log.info("Backend de configuration actif : %s", store.description)
        return store, None
    except StorageError as exc:
        log.error("Échec de connexion à la base de configuration : %s", exc)
        return None, str(exc)


def health_points() -> tuple[list[str], str | None]:
    """(points de configuration à compléter, erreur de lecture éventuelle) : calcul dans stockage/config.py."""
    try:
        return config_health(
            load_json("product_rules.json"), load_json("product_type_mapping.json"), load_json("collections.json"),
            load_json("supplier_formats.json"), load_json(DOC_SIZES),
        ), None
    except (OSError, ValueError) as exc:
        return [], str(exc)


# ----------------------------- Données chargées pour l'analyse -----------------------------
@dataclass
class AppData:
    """Configuration métier chargée une fois par exécution, partagée par la grille et l'écran d'analyse."""

    rules: dict = field(default_factory=dict)
    type_mapping: dict = field(default_factory=dict)
    collections: dict = field(default_factory=dict)
    formats_doc: dict = field(default_factory=dict)
    size_charts: dict = field(default_factory=dict)
    size_chart_names: list[str] = field(default_factory=list)
    profiles: dict[str, list[str]] = field(default_factory=dict)
    templates: dict[str, dict] = field(default_factory=dict)
    columns: list[str] = field(default_factory=list)  # colonnes du template Shopify
