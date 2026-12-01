"""Bandeau commun à toutes les pages (logo, titre, planche animée, aide) et fil d'Ariane."""
from __future__ import annotations

import base64
from pathlib import Path

import streamlit as st

from .etat import ANALYZE, HOME, SETTINGS, SETTINGS_SECTIONS, WIZARD, go, ss

BRAND_LOGO = Path(__file__).resolve().parent.parent / "assets" / "brand" / "wallstreet-logo.png"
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
        c_home.button("🏠 Accueil", width="stretch", on_click=go, args=(HOME,), key="go-home")
