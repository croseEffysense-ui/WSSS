"""Vue Préférences (roue crantée en haut à gauche) : apparence de l'application ; la connexion viendra ici."""
from __future__ import annotations

import streamlit as st

from .etat import ss
from .theme import THEMES, request_theme, theme_choice


def render_preferences() -> None:
    """Deux cartes : le thème (clair, sombre ou comme l'ordinateur) et l'emplacement réservé au compte."""
    st.subheader("Préférences")
    c_look, c_account = st.columns(2, gap="large")
    with c_look, st.container(border=True, key="ws-card-prefs-theme"):
        st.markdown("#### 🎨 Apparence")
        current = theme_choice()
        choice = st.radio("Thème de l'application", list(THEMES), index=list(THEMES).index(current),
                          format_func=THEMES.get, key="w_theme")
        st.caption("Choix mémorisé sur cet ordinateur, dans ce navigateur.")
        # Le thème s'applique en rechargeant la page : le travail en cours de la session est perdu
        if ss.get("preloaded_pdf") or ss.get("wiz"):
            st.warning("La page va se recharger : la facture déposée et l'assistant en cours seront à reprendre.")
        # Toujours actif : la case pré-cochée n'est qu'une estimation (le choix est gardé par le navigateur)
        st.button("Appliquer ce thème", type="primary", on_click=request_theme, args=(choice,), key="apply-theme")
    with c_account, st.container(border=True, key="ws-card-prefs-account"):
        st.markdown("#### 👤 Compte")
        st.info("Bientôt : connexion pour retrouver vos préférences sur tous les postes.")
