"""Accueil (deux grandes entrées) et grille des modèles fournisseurs de la page « Analyser une facture »."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import streamlit as st

from converter.analysis import AUTO
from converter.logos import logo_thumbnail, resolve_logo, symbol_image

from stockage.config import LOGO_DIR

from .assistant import WizardPdf, start_wizard
from .editeur_config import render_invoice_models
from .etat import ANALYZE, SETTINGS, SUPPLIERS, WIZARD, go, health_points, ss

GRID_COLUMNS = 5  # cases par ligne sur la page d'accueil


def render_landing() -> None:
    """Accueil : deux grandes entrées, l'analyse de facture et les paramètres."""
    st.write("")
    c_analyze, c_settings = st.columns(2, gap="large")
    with c_analyze, st.container(border=True, key="ws-card-landing-analyze"):
        st.markdown("## 🧾 Analyser une facture")
        st.markdown("Choisissez le fournisseur, déposez le PDF, vérifiez les lignes, téléchargez le CSV prêt à importer.")
        if ss.model == WIZARD:  # travail en cours : « Analyser une facture » y ramène
            st.caption("En cours : assistant de création de modèle.")
        elif ss.model == SUPPLIERS:
            st.caption("En cours : gestion des fournisseurs.")
        elif ss.model:
            pdf = f" · facture **{ss.preloaded_pdf.name}**" if ss.get("preloaded_pdf") else ""
            st.caption(f"En cours : modèle **{ss.model}**{pdf}.")
        st.button("Analyser une facture →", type="primary", width="stretch", on_click=go, args=(ANALYZE,),
                  key="landing-analyze")
    with c_settings, st.container(border=True, key="ws-card-landing-settings"):
        st.markdown("## ⚙️ Paramètres Shopify")
        st.markdown("Familles de produits, marques, collections, tailles, Google Sheet, diagnostic et réglages.")
        health, error = health_points()
        if error:
            st.caption("⚠️ Configuration illisible : à corriger ici.")
        elif health:
            st.caption(f"📋 {len(health)} point(s) de configuration à compléter.")
        st.button("Paramètres Shopify →", width="stretch", on_click=go, args=(SETTINGS,), key="landing-settings")


# ----------------------------- Images des cartes -----------------------------
@st.cache_data(show_spinner=False)
def _card_image(path: str, name: str, mtime: float) -> bytes:
    """Miniature homogène d'un logo (ou pastille d'initiales), recalculée si le fichier change (`mtime`)."""
    return logo_thumbnail(Path(path) if path else None, name)


def logo_image(name: str, logo: str) -> bytes:
    """Logo du fournisseur au format des cartes ; pastille d'initiales si absent ou illisible."""
    path = resolve_logo(logo, name, LOGO_DIR)
    try:
        mtime = path.stat().st_mtime if path else 0.0
    except OSError:
        path, mtime = None, 0.0
    return _card_image(str(path) if path else "", name, mtime)


@st.cache_data(show_spinner=False)
def card_symbol(symbol: str) -> bytes:
    return symbol_image(symbol)


# ----------------------------- Navigation entre la grille et un modèle -----------------------------
def pick_model(templates: dict[str, dict], name: str) -> None:
    """Ouvre un modèle : un fournisseur (version automatique), ou une version précise (« Carhartt WIP · v1 »)."""
    supplier = templates.get(name, {}).get("supplier", name)
    ss.model, ss.model_version = supplier, "" if name == supplier else name


def back_home() -> None:
    """« ← Changer de modèle » et sortie de l'assistant : retour à la grille des modèles (pas à l'accueil)."""
    ss.model, ss.preloaded_pdf, ss.model_version = None, None, ""  # le PDF déposé est oublié avec l'écran d'analyse
    ss.pop("wiz", None)


def _start_wizard() -> None:
    """Case « ➕ Créer un nouveau modèle » : ouvre l'assistant (interface/assistant.py)."""
    start_wizard()
    ss.model = WIZARD


def open_suppliers() -> None:
    """Bouton « 🗂️ Gérer les fournisseurs » de la grille : ouvre la vue des modèles de facture."""
    ss.model = SUPPLIERS


def use_model(templates: dict[str, dict], name: str, pdf: Optional[WizardPdf]) -> None:
    """Depuis l'assistant : ouvre le modèle (version automatique), avec la facture de l'assistant déjà déposée."""
    ss.model, ss.preloaded_pdf, ss.model_version = templates.get(name, {}).get("supplier", name), pdf, ""
    ss.pop("wiz", None)


def render_home(cards, templates: dict[str, dict]) -> None:
    """Grille des modèles fournisseurs (page « Analyser une facture »)."""
    # Même proportion que le fil d'Ariane : le bouton s'aligne sous « 🏠 Accueil »
    c_title, c_manage = st.columns([5, 1], vertical_alignment="center")
    c_title.subheader("Choisissez un modèle de facture de fournisseur")
    c_manage.button("🗂️ Gérer les fournisseurs", width="stretch", on_click=open_suppliers, key="manage-suppliers",
                    help="Ajouter, renommer, archiver ou supprimer des modèles de facture.")
    st.caption(
        "Ajoutez, modifiez ou archivez les modèles avec « 🗂️ Gérer les fournisseurs ». "
        "« Détection automatique » teste tous les modèles et retient le plus cohérent."
    )
    # (image, libellé du bouton, callback, arguments) : créer, détection automatique, puis un modèle par fournisseur
    entries = [
        (card_symbol("+"), "➕ Créer un nouveau modèle", _start_wizard, ()),
        (card_symbol("AUTO"), AUTO, pick_model, (templates, AUTO)),
        *((logo_image(c.name, c.logo), c.name + (f" ({c.versions} versions)" if c.versions > 1 else ""), pick_model,
           (templates, c.name)) for c in cards),
    ]
    for start in range(0, len(entries), GRID_COLUMNS):
        cols = st.columns(GRID_COLUMNS)  # cases vides en fin de ligne : largeur des cartes constante
        for n, (col, (image, label, callback, args)) in enumerate(zip(cols, entries[start : start + GRID_COLUMNS]), start=start):
            # Clé `ws-card-home-…` : carte cliquable mise en relief par interface/theme.py
            with col, st.container(border=True, key=f"ws-card-home-{n}"):
                st.image(image, width="stretch")
                st.button(label, key=f"home-card-{n}", width="stretch", on_click=callback, args=args)


def render_suppliers() -> None:
    """Vue « Gérer les fournisseurs » : les modèles de facture des fournisseurs (editeur_config.render_invoice_models).

    Le retour relance toute la page : la config est relue et la grille montre aussitôt les modifications enregistrées.
    """
    c_title, c_back = st.columns([5, 1], vertical_alignment="center")
    c_title.subheader("🗂️ Gérer les fournisseurs")
    c_back.button("← Retour aux modèles", width="stretch", on_click=back_home, key="suppliers-back")
    st.caption(
        "Modèles de facture des fournisseurs : comment lire le PDF de chacun (quelle colonne contient la quantité, "
        "le prix…). Enregistrez (💾) avant de revenir : les modifications non enregistrées sont perdues."
    )
    render_invoice_models()
