"""Vue Préférences (roue crantée en haut à gauche) : apparence, records du mini-jeu, et « 🔧 Système et dépannage »
(santé, Google Sheet, outils avancés : interface/page_systeme.py) ; la connexion viendra ici."""
from __future__ import annotations

import logging
from typing import Optional

import pandas as pd
import streamlit as st

from stockage import records
from stockage.config import load_scores, save_scores

from .etat import P_MINE, PREFS_SECTIONS, S_HEALTH, SYSTEM_SECTIONS, health_points, ss
from .page_systeme import render_system
from .theme import THEMES, request_theme, theme_choice

log = logging.getLogger("converter.app")
MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}


def _pick_mine() -> None:
    ss.prefs_section = P_MINE


def _pick_system() -> None:
    ss.prefs_section = ss.w_prefs_system


def render_preferences(store_error: Optional[str]) -> None:
    """Menu à gauche (mes préférences, puis « 🔧 Système et dépannage »), section choisie à droite.

    Deux radios pour un seul choix (`prefs_section`) : chacune est recalée sur ce choix avant d'être affichée, ce qui
    suit aussi les liens directs (open_section).
    """
    health, error = health_points()
    count = " ⚠️" if error else (f" ({len(health)})" if health else "")
    ss.w_prefs_mine = P_MINE if ss.prefs_section == P_MINE else None
    ss.w_prefs_system = ss.prefs_section if ss.prefs_section in SYSTEM_SECTIONS else None
    c_menu, c_body = st.columns([1, 4], gap="large")
    with c_menu, st.container(border=True, key="settings-menu"):  # même style que le menu du Catalogue produits
        st.radio("Préférences", [P_MINE], key="w_prefs_mine", format_func=PREFS_SECTIONS.get,
                 label_visibility="collapsed", on_change=_pick_mine)
        st.markdown("**🔧 Système et dépannage**")
        st.caption("🔒 Bientôt réservé à la connexion (administrateur).")
        st.radio("Système et dépannage", list(SYSTEM_SECTIONS), key="w_prefs_system",
                 format_func=lambda s: SYSTEM_SECTIONS[s] + (count if s == S_HEALTH else ""),
                 label_visibility="collapsed", on_change=_pick_system)
    with c_body:
        st.subheader(PREFS_SECTIONS[ss.prefs_section])
        if ss.prefs_section == P_MINE:
            _my_preferences()
        else:
            render_system(ss.prefs_section, store_error)


def _my_preferences() -> None:
    """Deux cartes : le thème (clair, sombre ou comme l'ordinateur) et l'emplacement réservé au compte ;
    dessous, le tableau des records du mini-jeu du bandeau."""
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
    render_records()


def _ask_reset() -> None:
    ss["ws_game_confirm_reset"] = True


def _cancel_reset() -> None:
    ss.pop("ws_game_confirm_reset", None)


def _do_reset() -> None:
    """Remise à zéro confirmée : l'onglet « Records du jeu » (ou scores.json) ne garde que son en-tête."""
    ss.pop("ws_game_confirm_reset", None)
    try:
        save_scores([])
        ss.pop("ws_game_flash", None)
        log.info("Mini-jeu : records remis à zéro")
        st.toast("Records remis à zéro.", icon="🗑️")
    except (OSError, ValueError) as exc:
        log.error("Mini-jeu : remise à zéro impossible : %s", exc)
        st.toast(f"Remise à zéro impossible : {exc}", icon="⚠️")


def render_records() -> None:
    """Classement du mini-jeu (rang, pseudo, score, date), top 3 mis en valeur, remise à zéro avec confirmation."""
    with st.container(border=True, key="ws-card-prefs-records"):
        st.markdown(f"#### 🏆 Records du mini-jeu · top {records.MAX_RECORDS}")
        st.caption("Clique sur la piste du bandeau (ou Tab puis Entrée) pour jouer ; espace, flèche haut ou clic "
                   "pour sauter, maintenir pour sauter plus haut. L'orange se saute, le reste se roule. "
                   "Records partagés par toute l'équipe, une ligne par pseudo.")
        try:
            board = load_scores()
        except (OSError, ValueError) as exc:
            st.warning(f"Records indisponibles : {exc}")
            return
        if not board:
            st.info("Aucun record pour l'instant : à toi de lancer la première partie !")
            return
        table = pd.DataFrame([
            {"Rang": f"{MEDALS.get(i, '')} {i}".strip(), "Pseudo": r["pseudo"], "Score": f"{r['score']} pts",
             "Date": r["date"]}
            for i, r in enumerate(board, 1)
        ])
        # Top 3 en gras sur fond orange léger (lisible sur les deux thèmes)
        top3 = lambda row: ["font-weight: 700; background-color: rgba(255, 90, 31, .14)" if row.name < 3 else ""] * len(row)  # noqa: E731
        st.dataframe(table.style.apply(top3, axis=1), hide_index=True, width="stretch")
        if ss.get("ws_game_confirm_reset"):
            st.warning("Effacer les records de toute l'équipe ? Cette action est définitive.")
            c_yes, c_no, _ = st.columns([1, 1, 3])
            c_yes.button("Oui, tout effacer", type="primary", on_click=_do_reset, key="ws_game_reset_yes")
            c_no.button("Annuler", on_click=_cancel_reset, key="ws_game_reset_no")
        else:
            st.button("🗑️ Remettre les records à zéro", type="tertiary", on_click=_ask_reset, key="ws_game_reset")
