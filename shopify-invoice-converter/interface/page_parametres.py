"""Page « Paramètres Shopify » : menu des sections à gauche, section choisie à droite."""
from __future__ import annotations

import os
from typing import Optional

import streamlit as st

from stockage.config import get_store, template_columns

from .editeur_config import BUSINESS_SECTIONS, _badge, render_business_config, render_raw_json
from .etat import (
    ANALYZE, CATALOG_SCREENS, S_CONVERT, S_HEALTH, S_SHEET, SETTINGS_SECTIONS, SUPPLIERS, catalog_section,
    health_points, init_store, log, open_section, read_secrets, ss,
)
from .onglets_diagnostic import render_diagnostics


def _keep_section() -> None:
    ss.settings_section = ss.w_section


def _advanced_settings() -> None:
    ss.opt_debug = st.toggle(
        "🐞 Mode debug",
        value=ss.opt_debug,
        key="w_debug",
        help="Affiche sous le PDF déposé tout ce que l'application en extrait (texte, colonnes, lignes, méthodes testées).",
    )
    st.caption("Pour cette session seulement : désactivé à nouveau au rechargement de la page.")
    st.divider()
    st.markdown("**🧾 JSON brut de la configuration**")
    render_raw_json()


def _conversion_settings() -> None:
    # Clés opt_* : gardées en session, ni enregistrées dans la config ni partagées avec l'équipe
    st.info("Réglages valables pour cette session seulement : ils reviennent aux valeurs par défaut au rechargement "
            "de la page et ne changent rien pour les autres postes.")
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
    st.markdown("**🧩 Template Shopify**")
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
    elif not store_error:
        st.info(f"{active.description}")
        st.caption("Pour partager la config en équipe, connectez un Google Sheet (voir README).")
    st.divider()
    secrets, secrets_error = read_secrets()
    render_diagnostics(secrets, dict(os.environ), secrets_error)


def _health_settings() -> None:
    st.caption(
        "Points de la configuration métier à compléter ou à corriger (familles de produits, marques, collections, "
        "tableaux de tailles, modèles de facture). « Corriger » ouvre le bon écran du menu : "
        "ce diagnostic se met à jour à chaque enregistrement."
    )
    health, error = health_points()
    if error:
        st.error(f"Configuration illisible : {error}")
        return
    if not health:
        st.success("Configuration complète ✅")
        return
    st.warning(f"**{len(health)} point(s) de configuration à compléter**")
    for n, h in enumerate(health):
        screen = next((s for s in BUSINESS_SECTIONS if h.startswith(s)), "")
        c_text, c_fix = st.columns([5, 1], vertical_alignment="center")
        c_text.markdown(f"- {h}")
        if screen:
            c_fix.button("Corriger", key=f"health-fix-{n}", on_click=open_section, args=(catalog_section(screen),),
                         width="stretch")
        elif "format" in h.lower() or "modèle" in h.lower():
            c_fix.button("Corriger", key=f"health-fix-{n}", on_click=_open_suppliers, width="stretch",
                         help="🗂️ Gérer les fournisseurs")


def _open_suppliers() -> None:
    """Callback : vue « 🗂️ Gérer les fournisseurs » (modèles de facture) de la page Analyser une facture."""
    ss.page, ss.model = ANALYZE, SUPPLIERS


def render_settings(store_error: Optional[str]) -> None:
    """Page Paramètres Shopify : menu des sections à gauche, section choisie à droite."""
    health, error = health_points()
    count = " ⚠️" if error else (f" ({len(health)})" if health else "")
    if ss.get("w_section") not in SETTINGS_SECTIONS:  # widget oublié après un changement de page
        ss.w_section = ss.settings_section

    def label(s: str) -> str:
        """Libellé du menu : nombre de points de santé sur Santé et sur chaque écran du catalogue."""
        if s in CATALOG_SCREENS:
            return _badge(SETTINGS_SECTIONS[s], health)
        return SETTINGS_SECTIONS[s] + (count if s == S_HEALTH else "")

    c_menu, c_body = st.columns([1, 4], gap="large")
    with c_menu, st.container(border=True, key="settings-menu"):  # clé : menu stylé par interface/theme.py
        st.radio(
            "Section", list(SETTINGS_SECTIONS), key="w_section", on_change=_keep_section, label_visibility="collapsed",
            format_func=label,
        )
    with c_body:
        st.subheader(SETTINGS_SECTIONS[ss.settings_section])
        if ss.settings_section in CATALOG_SCREENS:
            render_business_config(CATALOG_SCREENS[ss.settings_section])
        elif ss.settings_section == S_CONVERT:
            _conversion_settings()
        elif ss.settings_section == S_HEALTH:
            _health_settings()
        elif ss.settings_section == S_SHEET:
            _storage_settings(store_error)
        else:
            _advanced_settings()
