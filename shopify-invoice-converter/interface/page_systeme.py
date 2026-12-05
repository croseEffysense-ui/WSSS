"""« 🔧 Système et dépannage » (Préférences) : santé de la configuration, Google Sheet, outils avancés.

Sections sorties de l'ancienne page « Paramètres Shopify » (devenue Catalogue produits) : elles concernent
l'administrateur, pas le catalogue. Réservées à la connexion quand elle existera ; visibles par tous en attendant.
"""
from __future__ import annotations

import os
from typing import Optional

import streamlit as st

from stockage.config import get_store
from stockage.sources import FORMAT_OLD

from .editeur_config import render_raw_json
from .etat import (
    S_HEALTH, S_SHEET, SETTINGS, SUPPLIERS_PAGE, SUPPLIERS_TITLE, SETTINGS_TITLE, health_link, health_points, init_store,
    log, open_health_link, read_secrets, ss,
)
from .onglets_diagnostic import render_diagnostics


def _advanced_settings() -> None:
    ss.opt_debug = st.toggle(
        "🐞 Mode debug",
        value=ss.opt_debug,
        key="w_debug",
        help="Affiche sous la facture déposée tout ce que l'application en extrait (texte, colonnes, lignes, méthodes testées).",
    )
    st.caption("Pour cette session seulement : désactivé à nouveau au rechargement de la page.")
    st.divider()
    st.markdown("**🧾 JSON brut de la configuration**")
    render_raw_json()


def _storage_settings(store_error: Optional[str]) -> None:
    if store_error:
        st.error(f"Google Sheets indisponible : {store_error}")
        st.caption("Mode de secours : fichiers JSON locaux. Le diagnostic ci-dessous localise le blocage.")
        if st.button("🔁 Réessayer la connexion", help="Après correction des secrets ou du partage du Sheet"):
            init_store.clear()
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
        # Ex-bandeau du bas de « Données métier » (doublon du lien ci-dessus), regroupé ici
        st.caption("Les modifications faites dans l'application y sont enregistrées : partagées avec toute l'équipe. "
                   "Les personnes qui modifient le Sheet directement sont prises en compte sous ~30 s (ou via « Recharger »).")
        if getattr(active, "format", None) == FORMAT_OLD:  # Sheet pas encore migré : lecture seule
            st.warning("Ce Sheet est encore à l'**ancien format** (brands, product_types, type_mapping…) : l'application le "
                       "lit, mais n'y enregistre plus la configuration. Faites-le migrer : README « Migrer le Google Sheet ».")
    elif not store_error:
        st.info(f"{active.description}")
        st.caption("Pour partager la config en équipe, connectez un Google Sheet (voir README).")
    st.divider()
    secrets, secrets_error = read_secrets()
    render_diagnostics(secrets, dict(os.environ), secrets_error)


def _health_settings() -> None:
    st.caption(
        "Points de la configuration métier à compléter ou à corriger (familles de produits, marques, collections, "
        f"tableaux de tailles, modèles de facture). « Corriger » ouvre le bon écran ({SETTINGS_TITLE}, "
        f"{SUPPLIERS_TITLE}…) : ce diagnostic se met à jour à chaque enregistrement."
    )
    health, error = health_points()
    if error:
        st.error(f"Configuration illisible : {error}")
        return
    if not health:
        st.success("Configuration complète ✅")
        return
    st.warning(f"**{len(health)} point(s) de configuration à compléter**")
    where = {SETTINGS: SETTINGS_TITLE, SUPPLIERS_PAGE: SUPPLIERS_TITLE}
    for n, h in enumerate(health):
        c_text, c_fix = st.columns([5, 1], vertical_alignment="center")
        c_text.markdown(f"- {h}")
        link = health_link(h)
        if link:
            page, _ = link
            c_fix.button("Corriger", key=f"health-fix-{n}", on_click=open_health_link, args=(h,), width="stretch",
                         help=where.get(page, "📚 Google Sheet : onglet Réglages"))


def render_system(section: str, store_error: Optional[str]) -> None:
    """Une section de « Système et dépannage » (page Préférences, menu de gauche)."""
    if section == S_HEALTH:
        _health_settings()
    elif section == S_SHEET:
        _storage_settings(store_error)
    else:
        _advanced_settings()
