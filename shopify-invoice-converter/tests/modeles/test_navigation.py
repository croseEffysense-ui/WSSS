"""Navigation de l'interface (AppTest) : accueil à 3 cartes, pages Fournisseurs et Catalogue produits, Préférences
avec « Système et dépannage », liens directs et sessions d'une version précédente."""
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from interface.etat import (
    ANALYZE, CATALOG_SCREENS, HOME, PREFS, S_SHEET, SETTINGS, SUPPLIERS, SUPPLIERS_PAGE, SYSTEM_SECTIONS, health_link,
)

APP = str(Path(__file__).resolve().parents[2] / "app.py")


@pytest.fixture
def app(monkeypatch):
    """Application en fichiers JSON locaux (jamais le Google Sheet), en lecture seule : aucun test n'enregistre."""
    monkeypatch.setenv("CONFIG_BACKEND", "json")

    def run(page=HOME, model=None, **state) -> AppTest:
        at = AppTest.from_file(APP, default_timeout=60)
        at.session_state["page"], at.session_state["model"] = page, model
        for key, value in state.items():
            at.session_state[key] = value
        return at.run()

    return run


def _button(at: AppTest, key: str):
    return next(b for b in at.button if b.key == key)


def _trail(at: AppTest) -> str:
    """Fil d'Ariane : le texte markdown qui contient le séparateur « › »."""
    return next(m.value for m in at.markdown if " › " in m.value)


@pytest.mark.parametrize("page", [HOME, ANALYZE, SETTINGS, SUPPLIERS_PAGE, PREFS])
def test_header_has_no_help_button(app, page):
    at = app(page)
    assert not at.exception
    assert not at.get("popover")  # sur ces pages, le seul popover était « ❓ Aide » du bandeau


def test_landing_has_three_entries(app):
    at = app()
    assert {"landing-analyze", "landing-suppliers", "landing-settings"} <= {b.key for b in at.button}
    _button(at, "landing-suppliers").click().run()
    assert at.session_state["page"] == SUPPLIERS_PAGE and not at.exception


def test_grid_opens_suppliers_page_and_back(app):
    at = app(ANALYZE)
    assert not at.exception
    _button(at, "manage-suppliers").click().run()
    assert at.session_state["page"] == SUPPLIERS_PAGE and at.session_state["model"] is None
    assert not at.exception
    assert any(s.value == "🚚 Fournisseurs" for s in at.subheader)
    assert _trail(at) == "🏠 Accueil › **🚚 Fournisseurs**"
    assert any(b.key == "save_templates" for b in at.button)  # éditeur des modèles de facture
    _button(at, "suppliers-back").click().run()
    assert at.session_state["page"] == ANALYZE
    assert any(b.key == "manage-suppliers" for b in at.button)  # retour sur la grille


def test_suppliers_page_creates_model_with_wizard(app):
    at = app(SUPPLIERS_PAGE)
    _button(at, "suppliers-new").click().run()
    assert not at.exception
    assert at.session_state["page"] == ANALYZE and at.session_state["model"] == "__assistant__"


@pytest.mark.parametrize("page, expected", [(ANALYZE, SUPPLIERS_PAGE), (HOME, HOME)])
def test_old_suppliers_view_redirected(app, page, expected):
    """Session d'une version précédente (vue « Gérer les fournisseurs » de la grille) : la page Fournisseurs."""
    at = app(page, SUPPLIERS)
    assert not at.exception
    assert at.session_state["page"] == expected and at.session_state["model"] is None


# ----------------------------- Préférences → Système et dépannage -----------------------------
@pytest.mark.parametrize("section", list(SYSTEM_SECTIONS))
def test_system_sections_render_in_preferences(app, section):
    at = app(PREFS, prefs_section=section)
    assert not at.exception
    assert any(s.value == SYSTEM_SECTIONS[section] for s in at.subheader)
    assert _trail(at) == f"🏠 Accueil › ⚙️ Préférences › 🔧 Système et dépannage › **{SYSTEM_SECTIONS[section]}**"


@pytest.mark.parametrize("section", list(SYSTEM_SECTIONS))
def test_old_settings_system_section_moves_to_preferences(app, section):
    """« Paramètres Shopify » d'une version précédente ouvert sur Santé, Google Sheet ou Avancé : Préférences."""
    at = app(SETTINGS, settings_section=section, w_section=section)
    assert not at.exception
    assert at.session_state["page"] == PREFS and at.session_state["prefs_section"] == section


def test_preferences_menu_switches_between_mine_and_system(app):
    at = app(PREFS)
    assert any(s.value == "🎨 Mes préférences" for s in at.subheader)
    at.radio(key="w_prefs_system").set_value(S_SHEET).run()
    assert not at.exception and at.session_state["prefs_section"] == S_SHEET
    at.radio(key="w_prefs_mine").set_value("mine").run()
    assert not at.exception and at.session_state["prefs_section"] == "mine"


@pytest.mark.parametrize("point, expected", [
    ("👕 Familles de produits : 2 famille(s) sans Type Shopify : A, B", (SETTINGS, "families")),
    ("🛍️ Collections Shopify : aucune collection Shopify listée", (SETTINGS, "collections")),
    ("Tailles : tableau « X » : taille en double", (SETTINGS, "sizes")),
    ("Format « Y » ignoré : nom en double", (SUPPLIERS_PAGE, "")),
    ("Réglages : aucun de nos identifiants (n° de TVA, domaine)", (PREFS, S_SHEET)),
])
def test_health_points_lead_to_the_right_screen(point, expected):
    assert health_link(point) == expected


def test_health_fix_button_opens_catalog_screen(app):
    """Santé (Préférences) → « Corriger » : le bon écran du Catalogue produits (config de test : points présents)."""
    at = app(PREFS, prefs_section="health")
    fixes = [b for b in at.button if b.key.startswith("health-fix-")]
    assert fixes
    fixes[0].click().run()
    assert not at.exception
    assert at.session_state["page"] in (SETTINGS, SUPPLIERS_PAGE)


# ----------------------------- Catalogue produits -----------------------------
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
    assert _trail(at) == f"🏠 Accueil › 🏷️ Catalogue produits › **{screen}**"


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
