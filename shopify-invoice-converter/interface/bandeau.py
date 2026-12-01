"""Bandeau commun à toutes les pages (logo, titre, planche animée) et fil d'Ariane."""
from __future__ import annotations

import base64
from pathlib import Path

import streamlit as st

from .etat import (
    ANALYZE, HOME, PREFS, PREFS_SECTIONS, SETTINGS, SETTINGS_SECTIONS, SETTINGS_TITLE, SUPPLIERS_PAGE, SUPPLIERS_TITLE,
    SYSTEM_SECTIONS, WIZARD, go, ss,
)
from .jeu_piste import render_track_game

BRAND_LOGO = Path(__file__).resolve().parent.parent / "assets" / "brand" / "wallstreet-logo.png"
HEADER_TAGLINE = "Factures fournisseurs → CSV Shopify"


@st.cache_data(show_spinner=False)
def _brand_logo_b64(path: str, mtime: float) -> str:
    """Logo du shop encodé en base64 (st.html ne lit pas les fichiers locaux), recalculé si le fichier change."""
    return base64.b64encode(Path(path).read_bytes()).decode("ascii")


def render_header() -> None:
    """Bandeau commun à toutes les pages, sur toute la largeur : logo, titre, accroche et planche animée.

    La piste (planche, trottoir, mini-jeu) est un composant à part, juste dessous : interface/jeu_piste.py.
    Les deux sont regroupés dans le conteneur `ws-hdr` (6 px d'écart, comme l'ancien espacement du bandeau).

    HTML/CSS injecté via st.html : classes préfixées `ws-hdr-` pour ne rien toucher d'autre, couleurs en
    `currentColor` (et ses mélanges color-mix) pour suivre le thème clair/sombre, aucune ressource externe. Fragilité : dépend du rendu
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
    .ws-hdr-logo { height: clamp(52px, 6vw, 80px); border-radius: 10px;
                   outline: 1px solid color-mix(in srgb, currentColor 25%, transparent); }
    .ws-hdr-title { margin: 0; padding: 0; font: italic 900 clamp(1.4rem, 3vw, 2.3rem)/1.05 Impact, "Arial Black", system-ui, sans-serif;
                    text-transform: uppercase; letter-spacing: .01em; }
    /* « Shopify Tools » en étiquette penchée, comme le cartouche STREET du logo */
    .ws-hdr-tag { display: inline-block; margin-left: .15em; padding: .02em .35em; border-radius: 5px; transform: skew(-8deg);
                  background: #ff5a1f; color: #fff; white-space: nowrap; }
    /* Texte atténué par mélange plutôt qu'opacité : contraste ≥ 7:1 sur les deux thèmes */
    .ws-hdr-tagline { margin-top: .3rem; color: color-mix(in srgb, currentColor 75%, transparent); font-size: .95rem; }
    /* Piste, trottoir et planche : déplacés avec le mini-jeu dans interface/jeu_piste.py */
    @media (prefers-reduced-motion: no-preference) {
      /* Survol du bandeau (piste comprise) : le logo fait un kickflip */
      .st-key-ws-hdr:hover .ws-hdr-logo { animation: ws-hdr-kickflip .7s ease-out; }
    }
    @keyframes ws-hdr-kickflip { 0% { transform: none; } 50% { transform: translateY(-6px) rotateY(180deg); }
                                 100% { transform: rotateY(360deg); } }
    @media (max-width: 640px) { .ws-hdr-tagline { font-size: .85rem; } }
    </style>
    """
    # Planche dessinée en CSS (st.html filtre le SVG) : plateau à kicktails + deux roues orange.
    # Elle vit désormais dans la piste du mini-jeu (interface/jeu_piste.py), avec le même dessin.
    with st.container(key="ws-hdr", gap=6):
        st.html(
            css + '<div class="ws-hdr">' + logo
            + '<div><h1 class="ws-hdr-title">Wall Street Skateshop <span class="ws-hdr-tag">Shopify Tools</span></h1>'
            + f'<div class="ws-hdr-tagline">{HEADER_TAGLINE}</div></div></div>'
        )
        render_track_game()


def render_prefs_button() -> None:
    """Roue crantée en haut à gauche, sur toutes les pages : ouvre la vue Préférences (thème, système ; connexion à venir)."""
    st.button(":material/settings:", key="go-prefs", type="tertiary", on_click=go, args=(PREFS,),
              help="Préférences : thème, records, système et dépannage (connexion à venir)")


def render_breadcrumb() -> None:
    """Fil d'Ariane (page courante en gras) et retour à l'accueil, sur toutes les pages sauf l'accueil."""
    trail = ["🏠 Accueil"]
    if ss.page == ANALYZE:
        step = {None: "Choix du modèle", WIZARD: "Assistant de création de modèle"}.get(ss.model, f"Modèle {ss.model}")
        trail += ["🧾 Convertir une facture", step]
    elif ss.page == SUPPLIERS_PAGE:
        trail += [SUPPLIERS_TITLE]
    elif ss.page == SETTINGS:
        trail += [SETTINGS_TITLE, SETTINGS_SECTIONS[ss.settings_section]]
    elif ss.page == PREFS:
        trail += ["⚙️ Préférences"]
        if ss.prefs_section in SYSTEM_SECTIONS:
            trail += ["🔧 Système et dépannage"]
        trail += [PREFS_SECTIONS[ss.prefs_section]]
    c_trail, c_home = st.columns([5, 1], vertical_alignment="center")
    c_trail.markdown(" › ".join([*trail[:-1], f"**{trail[-1]}**"]))
    if ss.page != HOME:
        c_home.button("🏠 Accueil", width="stretch", on_click=go, args=(HOME,), key="go-home")
