"""Accueil (trois grandes entrées), grille des modèles fournisseurs (« Analyser une facture ») et page Fournisseurs."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import streamlit as st

from converter.analysis import AUTO
from converter.logos import logo_thumbnail, resolve_logo, symbol_image

from stockage.config import LOGO_DIR

from .assistant import WizardPdf, start_wizard
from .editeur_config import render_invoice_models
from .etat import (
    ANALYZE, SETTINGS, SETTINGS_TITLE, SUPPLIERS_PAGE, SUPPLIERS_TITLE, WIZARD, go, health_link, health_points,
    open_suppliers_page, ss,
)

GRID_COLUMNS = 5  # cases par ligne sur la page d'accueil


def _health_count(page: str) -> str:
    """Légende d'une carte de l'accueil : points de santé corrigés sur cette page (ou config illisible)."""
    health, error = health_points()
    if error:
        return "⚠️ Configuration illisible : détail dans Préférences → Santé de la configuration."
    n = sum(1 for h in health if (health_link(h) or ("", ""))[0] == page)
    return f"📋 {n} point(s) à compléter." if n else ""


def render_landing() -> None:
    """Accueil : trois grandes entrées, l'analyse de facture, les fournisseurs et le catalogue produits."""
    st.write("")
    c_analyze, c_suppliers, c_catalog = st.columns(3, gap="large")
    with c_analyze, st.container(border=True, key="ws-card-landing-analyze"):
        st.markdown("## 🧾 Convertir une facture")
        st.markdown("Choisissez le fournisseur, déposez le PDF, vérifiez les lignes, téléchargez le CSV prêt à importer.")
        if ss.model == WIZARD:  # travail en cours : « Convertir une facture » y ramène
            st.caption("En cours : assistant de création de modèle.")
        elif ss.model:
            pdf = f" · facture **{ss.preloaded_pdf.name}**" if ss.get("preloaded_pdf") else ""
            st.caption(f"En cours : modèle **{ss.model}**{pdf}.")
        st.button("Convertir une facture →", type="primary", width="stretch", on_click=go, args=(ANALYZE,),
                  key="landing-analyze")
    with c_suppliers, st.container(border=True, key="ws-card-landing-suppliers"):
        st.markdown(f"## {SUPPLIERS_TITLE}")
        st.markdown("Modèles de facture : comment lire le PDF de chaque fournisseur. Créer, modifier, archiver.")
        caption = _health_count(SUPPLIERS_PAGE)
        if caption:
            st.caption(caption)
        st.button("Fournisseurs →", width="stretch", on_click=open_suppliers_page, key="landing-suppliers")
    with c_catalog, st.container(border=True, key="ws-card-landing-settings"):
        st.markdown(f"## {SETTINGS_TITLE}")
        st.markdown("Familles de produits, marques, collections, tailles, mots du titre, prix et colonnes du CSV.")
        caption = _health_count(SETTINGS)
        if caption:
            st.caption(caption)
        st.button("Catalogue produits →", width="stretch", on_click=go, args=(SETTINGS,), key="landing-settings")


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
    """Bouton « 🚚 Fournisseurs » de la grille : ouvre la page des modèles de facture (le modèle ouvert est gardé)."""
    open_suppliers_page()


def use_model(templates: dict[str, dict], name: str, pdf: Optional[WizardPdf]) -> None:
    """Depuis l'assistant : ouvre le modèle (version automatique), avec la facture de l'assistant déjà déposée."""
    ss.model, ss.preloaded_pdf, ss.model_version = templates.get(name, {}).get("supplier", name), pdf, ""
    ss.pop("wiz", None)


def render_home(cards, templates: dict[str, dict]) -> None:
    """Grille des modèles fournisseurs (page « Analyser une facture »)."""
    # Même proportion que le fil d'Ariane : le bouton s'aligne sous « 🏠 Accueil »
    c_title, c_manage = st.columns([5, 1], vertical_alignment="center")
    c_title.subheader("Choisissez un modèle de facture de fournisseur")
    c_manage.button(SUPPLIERS_TITLE, width="stretch", on_click=open_suppliers, key="manage-suppliers",
                    help="Ajouter, renommer, archiver ou supprimer des modèles de facture.")
    st.caption(
        f"Ajoutez, modifiez ou archivez les modèles avec « {SUPPLIERS_TITLE} ». "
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


def _create_model() -> None:
    """« ➕ Créer un nouveau modèle » de la page Fournisseurs : l'assistant, dans « Analyser une facture »."""
    _start_wizard()
    go(ANALYZE)


def render_suppliers() -> None:
    """Page « 🚚 Fournisseurs » : les modèles de facture des fournisseurs (editeur_config.render_invoice_models).

    Quitter la page relance toute l'application : la config est relue et la grille montre aussitôt les modifications.
    """
    c_title, c_new, c_back = st.columns([4, 1.3, 1.3], vertical_alignment="center")
    c_title.subheader(SUPPLIERS_TITLE)
    c_new.button("➕ Créer un modèle", width="stretch", on_click=_create_model, key="suppliers-new",
                 help="Assistant pas à pas, à partir d'une facture exemple du fournisseur.")
    c_back.button("🧾 Convertir une facture", width="stretch", on_click=go, args=(ANALYZE,), key="suppliers-back")
    st.caption(
        "Modèles de facture des fournisseurs : comment lire le PDF de chacun (quelle colonne contient la quantité, "
        "le prix…). Enregistrez (💾) avant de quitter la page : les modifications non enregistrées sont perdues."
    )
    render_invoice_models()
