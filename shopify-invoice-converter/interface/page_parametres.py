"""Page « 🏷️ Catalogue produits » (ex-« Paramètres Shopify ») : menu des écrans à gauche, écran choisi à droite.

Santé, Google Sheet et Avancé sont passés dans Préférences → « 🔧 Système et dépannage » (interface/page_systeme.py).
"""
from __future__ import annotations

import streamlit as st

from stockage.config import template_columns

from .editeur_config import render_business_config
from .etat import CATALOG_SCREENS, SETTINGS, SETTINGS_SECTIONS, health_link, health_points, ss


def _keep_section() -> None:
    ss.settings_section = ss.w_section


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


def render_settings() -> None:
    """Page Catalogue produits : menu des écrans à gauche (avec leurs points de santé), écran choisi à droite."""
    health, _ = health_points()
    counts = {}
    for h in health:
        link = health_link(h)
        if link and link[0] == SETTINGS:
            counts[link[1]] = counts.get(link[1], 0) + 1
    if ss.get("w_section") not in SETTINGS_SECTIONS:  # widget oublié après un changement de page
        ss.w_section = ss.settings_section

    def label(s: str) -> str:
        """Libellé du menu + nombre de points de santé de l'écran."""
        return SETTINGS_SECTIONS[s] + (f" ({counts[s]})" if counts.get(s) else "")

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
        else:
            _conversion_settings()
