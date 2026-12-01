"""Navigation de l'interface (AppTest) : bandeau sans bouton Aide, vue « Gérer les fournisseurs » depuis la grille."""
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from interface.etat import ANALYZE, CATALOG_SCREENS, HOME, SETTINGS, SUPPLIERS

APP = str(Path(__file__).resolve().parents[2] / "app.py")


@pytest.fixture
def app(monkeypatch):
    """Application en fichiers JSON locaux (jamais le Google Sheet), en lecture seule : aucun test n'enregistre."""
    monkeypatch.setenv("CONFIG_BACKEND", "json")

    def run(page=HOME, model=None) -> AppTest:
        at = AppTest.from_file(APP, default_timeout=60)
        at.session_state["page"], at.session_state["model"] = page, model
        return at.run()

    return run


def _button(at: AppTest, key: str):
    return next(b for b in at.button if b.key == key)


def _trail(at: AppTest) -> str:
    """Fil d'Ariane : le texte markdown qui contient le séparateur « › »."""
    return next(m.value for m in at.markdown if " › " in m.value)


@pytest.mark.parametrize("page", [HOME, ANALYZE, SETTINGS])
def test_header_has_no_help_button(app, page):
    at = app(page)
    assert not at.exception
    assert not at.get("popover")  # sur ces pages, le seul popover était « ❓ Aide » du bandeau


def test_grid_opens_suppliers_view_and_back(app):
    at = app(ANALYZE)
    assert not at.exception
    _button(at, "manage-suppliers").click().run()
    assert at.session_state["model"] == SUPPLIERS
    assert not at.exception
    assert any("Gérer les fournisseurs" in s.value for s in at.subheader)
    assert _trail(at) == "🏠 Accueil › 🧾 Analyser une facture › **🗂️ Gérer les fournisseurs**"
    # Éditeur des modèles de facture présent (réutilisé de Données métier)
    assert any(b.key == "save_templates" for b in at.button)
    _button(at, "suppliers-back").click().run()
    assert at.session_state["model"] is None
    assert any(b.key == "manage-suppliers" for b in at.button)  # retour sur la grille


def test_suppliers_view_kept_when_going_through_home(app):
    at = app(ANALYZE, SUPPLIERS)
    _button(at, "go-home").click().run()
    assert at.session_state["page"] == HOME and at.session_state["model"] == SUPPLIERS
    assert not at.exception


# ----------------------------- Données métier -----------------------------
@pytest.mark.parametrize("section, screen", [(k, s) for k, s in CATALOG_SCREENS.items()])
def test_catalog_screens_render(app, section, screen):
    """Chaque écran du catalogue s'affiche depuis le menu de gauche, avec l'aide et l'essai d'une désignation."""
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["page"], at.session_state["settings_section"] = SETTINGS, section
    at.run()
    assert not at.exception
    assert at.session_state["w_section"] == section
    assert any(s.value == screen for s in at.subheader)
    assert any(e.label == "🔎 Essayer une désignation" for e in at.expander)
    assert not any(b.key == "save_templates" for b in at.button)  # modèles de facture : seulement dans « Gérer les fournisseurs »
    assert _trail(at) == f"🏠 Accueil › ⚙️ Paramètres Shopify › **{screen}**"


@pytest.mark.parametrize("business, expected", [
    ("🏷️ Marques", "brands"), ("📏 Tableaux de tailles", "sizes"), ("0 · Modèles de facture", "families"), (None, "families"),
])
def test_old_business_section_redirected(app, business, expected):
    """Session d'une version précédente (« Données métier » + sous-section) : l'écran retenu, sinon Familles."""
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["page"], at.session_state["settings_section"] = SETTINGS, "data"
    at.session_state["w_section"] = "data"  # ancien widget du menu
    if business:
        at.session_state["business_section"] = business
    at.run()
    assert not at.exception
    assert at.session_state["settings_section"] == expected


def test_manage_collections_link_opens_collections_screen(app):
    """« 🛍️ Gérer la liste » (fiche d'une famille) : ouvre l'écran Collections et le menu de gauche suit."""
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["page"], at.session_state["settings_section"] = SETTINGS, "families"
    at.run()
    _button(at, "fam_edit_wheels").click().run()
    next(b for b in at.button if b.key.startswith("fam_wheels") and b.key.endswith("goto_coll")).click().run()
    assert not at.exception
    assert at.session_state["settings_section"] == at.session_state["w_section"] == "collections"
    assert any(s.value == "🛍️ Collections Shopify" for s in at.subheader)


def test_family_form_opens_with_problems_shown(app):
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["page"], at.session_state["settings_section"] = SETTINGS, "families"
    at.run()
    _button(at, "fam_edit_wheels").click().run()
    assert not at.exception
    assert any("Type Shopify manquant" in e.value for e in at.error)  # bandeau rouge, sans bloquer l'enregistrement
    assert not next(b for b in at.button if b.key.endswith("_save") and b.key.startswith("fam_wheels")).disabled
