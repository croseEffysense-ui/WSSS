"""Habillage visuel commun : feuille de style, choix du thème clair/sombre et repères des tableaux éditables.

Point d'entrée unique du style (avec .streamlit/config.toml) : apply_theme() est appelée une fois par app.py.
Les couleurs de base de chaque thème sont dans config.toml ; ce module ajoute la mise en relief des zones
d'interaction (champs, boutons, dépôt de PDF, onglets, cartes) que la config ne sait pas faire.

Sélecteurs : `data-testid` de Streamlit et classes `st-key-<clé>` (créées par le paramètre `key` des conteneurs).
Aucune classe générée (`.st-emotion-cache-…`). Les sélecteurs marqués FRAGILE dépendent de détails internes :
à revérifier après une mise à jour de Streamlit (version fixée dans requirements.txt).
"""
from __future__ import annotations

from collections.abc import Iterable

import streamlit as st

from .etat import ss

# Choix du thème (valeurs attendues par Streamlit) -> libellé affiché dans la vue Préférences
THEMES = {"Light": "☀️ Clair", "Dark": "🌙 Sombre", "System": "💻 Comme l'ordinateur"}
DEFAULT_THEME = "Light"
# Le choix vit dans le navigateur (stockage de Streamlit). Le cookie n'est qu'un indice pour pré-cocher la vue
# Préférences : rien ne dépend de lui, car il n'arrive pas toujours jusqu'à Python (hébergement, navigateur strict)
THEME_COOKIE = "ws_theme"
# Marqueur posé une fois par navigateur : le thème Clair n'est imposé qu'au tout premier passage
INIT_MARK = "ws-theme-init"

# Couleurs reprises par le CSS, alignées sur config.toml. `focus` : contour clavier (≥ 3:1 sur le fond)
PALETTES = {
    "light": {"frame": "#7A7067", "surface": "#FFFFFF", "panel": "#F3EDE6", "soft": "#E2D9CF", "focus": "#CC4412",
              "tint": "rgba(204, 68, 18, .08)", "tint-strong": "rgba(204, 68, 18, .16)", "shadow": "rgba(31, 26, 23, .10)"},
    "dark": {"frame": "#8F857B", "surface": "#241F1C", "panel": "#2A2420", "soft": "#3A332E", "focus": "#FF7A45",
             "tint": "rgba(255, 122, 69, .10)", "tint-strong": "rgba(255, 122, 69, .20)", "shadow": "rgba(0, 0, 0, .45)"},
}
PRIMARY, PRIMARY_HOVER = "#CC4412", "#A8360C"  # boutons principaux, identiques dans les deux thèmes

# Repères des colonnes de tableaux éditables (le tableau est dessiné en canvas : le CSS ne peut pas le colorer)
EDITABLE_MARK, LOCKED_MARK = "✏️", "🔒"


def _vars(palette: dict[str, str]) -> str:
    return " ".join(f"--ws-{name}: {value};" for name, value in palette.items())


def _css() -> str:
    """Feuille de style ; les variables --ws-* suivent le thème affiché (attribut data-ws-theme posé par _WATCH_JS)."""
    root = (f":root {{ {_vars(PALETTES['light'])} }}\n"
            f':root[data-ws-theme="dark"] {{ {_vars(PALETTES["dark"])} }}')
    return f"""
<style>
{root}
/* Bloc invisible qui porte le script du thème : retiré de la mise en page */
.st-key-ws-theme-js {{ display: none; }}
/* Roue crantée des Préférences (en haut à gauche) : icône bien visible, collée au bandeau */
.st-key-go-prefs {{ margin-bottom: -1rem; }}
.st-key-go-prefs button {{ min-height: 2.5rem; padding: 0 .5rem; }}
.st-key-go-prefs button :is(p, span) {{ font-size: 1.6rem; line-height: 1; }}

/* ---------- Focus clavier : contour orange épais sur tout élément atteint avec Tab ---------- */
.stApp :is(button, a, input, textarea, [role="tab"], [role="button"], [tabindex]:not([data-testid="stMain"])):focus-visible {{
  outline: 3px solid var(--ws-focus) !important; outline-offset: 2px;
}}

/* ---------- Champs et listes : bordure (config.toml), survol, focus marqué ----------
   FRAGILE : [data-baseweb] vient de la bibliothèque BaseWeb utilisée par Streamlit */
.stApp :is([data-baseweb="input"], [data-baseweb="textarea"], [data-baseweb="select"] > div):hover {{
  border-color: currentColor;
}}
.stApp :is([data-baseweb="input"], [data-baseweb="textarea"], [data-baseweb="select"] > div):focus-within {{
  border-color: var(--ws-focus) !important; box-shadow: 0 0 0 3px var(--ws-tint-strong);
}}
/* Libellés des champs un peu plus marqués */
[data-testid="stWidgetLabel"] p {{ font-weight: 600; }}

/* ---------- Boutons : principal orange plein, secondaires en contour ---------- */
[data-testid="stBaseButton-primary"] {{ font-weight: 600; box-shadow: 0 1px 3px var(--ws-shadow); }}
[data-testid="stBaseButton-primary"]:hover:not(:disabled) {{
  background: {PRIMARY_HOVER}; border-color: {PRIMARY_HOVER}; color: #fff;
}}
:is([data-testid="stBaseButton-secondary"], [data-testid="stPopoverButton"]) {{ background: var(--ws-surface); }}
/* Survol : contour orange et fond teinté ; le texte garde sa couleur (l'orange seul manque de contraste en sombre) */
:is([data-testid="stBaseButton-secondary"], [data-testid="stPopoverButton"]):hover:not(:disabled) {{
  border-color: var(--ws-focus); background: var(--ws-tint); color: inherit;
}}
[data-testid="stBaseButton-tertiary"]:hover:not(:disabled) {{ background: var(--ws-tint); color: inherit; }}
/* Désactivé : pointillés et texte atténué mais lisible (pas de délavage complet) */
[data-testid^="stBaseButton-"]:disabled {{
  background: var(--ws-panel) !important; border: 1px dashed currentColor !important; color: inherit !important;
  opacity: .7; cursor: not-allowed; box-shadow: none;
}}

/* ---------- Dépôt de PDF : grande zone, cadre pointillé orange ---------- */
[data-testid="stFileUploaderDropzone"] {{
  min-height: 9rem; padding: 1.5rem; border: 2px dashed var(--ws-focus); border-radius: .75rem;
  background: var(--ws-tint); flex-direction: column; justify-content: center; align-items: center; gap: .6rem;
}}
/* Invite en français au-dessus du bouton (Streamlit n'affiche que « Upload ») ; le libellé du champ reste lu */
[data-testid="stFileUploaderDropzone"]::before {{
  content: "📄 Glissez le fichier ici, ou cliquez sur le bouton"; font-size: 1.05rem; font-weight: 600;
}}
[data-testid="stFileUploaderDropzone"]:is(:hover, :focus-within) {{ background: var(--ws-tint-strong); }}
[data-testid="stFileUploaderDropzoneInstructions"] {{ font-size: 1.05rem; }}
[data-testid="stFileUploader"] [data-testid="stWidgetLabel"] p {{ font-size: 1.05rem; }}

/* ---------- Onglets (st.tabs) : onglet actif en gras, fond teinté ---------- */
[data-testid="stTabs"] [role="tab"] {{ padding: .4rem .9rem; border-radius: .5rem .5rem 0 0; }}
[data-testid="stTabs"] [role="tab"]:hover {{ background: var(--ws-tint); }}
[data-testid="stTabs"] [role="tab"][aria-selected="true"] {{
  background: var(--ws-tint-strong); color: inherit; font-weight: 600;
}}

/* ---------- Sous-sections des Données métier (st.segmented_control) : section active orange plein ----------
   Rôles d'accessibilité (radio / aria-checked) : stables ; le survol garde le fond teinté de Streamlit */
[data-testid="stButtonGroup"] [role="radio"][aria-checked="true"] {{
  background: {PRIMARY}; border-color: {PRIMARY}; color: #fff; font-weight: 600;
}}
[data-testid="stButtonGroup"] [role="radio"][aria-checked="true"]:hover {{ background: {PRIMARY_HOVER}; color: #fff; }}

/* ---------- Menu des Paramètres (st.radio dans le conteneur `settings-menu`) ----------
   FRAGILE : structure interne du radio (label qui contient l'input) */
.st-key-settings-menu {{ background: var(--ws-panel); }}
.st-key-settings-menu [role="radiogroup"] label {{ width: 100%; padding: .35rem .5rem; border-radius: .5rem; }}
.st-key-settings-menu [role="radiogroup"] label:hover {{ background: var(--ws-tint); }}
.st-key-settings-menu [role="radiogroup"] label:has(input:checked) {{
  background: var(--ws-tint-strong); box-shadow: inset 3px 0 0 {PRIMARY}; font-weight: 600;
}}

/* ---------- Cartes (conteneurs `ws-card-…`) : fond franc, ombre légère ; cartes cliquables soulevées au survol ---------- */
[class*="st-key-ws-card-"] {{ background: var(--ws-surface); box-shadow: 0 1px 3px var(--ws-shadow); }}
[class*="st-key-ws-card-home-"]:hover {{ border-color: var(--ws-focus) !important; box-shadow: 0 6px 16px var(--ws-shadow); }}

/* ---------- Messages : liseré de la couleur du message pour les repérer d'un coup d'œil ---------- */
[data-testid="stAlertContainer"] {{ border-left: 4px solid currentColor; }}

/* ---------- Tableaux éditables : cadre extérieur aussi visible que celui des champs ---------- */
[data-testid="stDataFrame"] {{ outline: 1px solid var(--ws-frame); border-radius: .5rem; }}

/* ---------- Mouvements : seulement si le système ne demande pas moins d'animations ---------- */
@media (prefers-reduced-motion: no-preference) {{
  [data-testid^="stBaseButton-"], [class*="st-key-ws-card-home-"], [data-testid="stFileUploaderDropzone"] {{
    transition: background-color .15s, border-color .15s, box-shadow .15s, transform .15s;
  }}
  [data-testid^="stBaseButton-"]:active:not(:disabled) {{ transform: translateY(1px); }}
  [class*="st-key-ws-card-home-"]:hover {{ transform: translateY(-2px); }}
}}
</style>
"""


# ----------------------------- Choix du thème -----------------------------
def theme_choice() -> str:
    """Thème à pré-cocher dans Préférences : le cookie s'il est arrivé, sinon le thème affiché, sinon Clair."""
    value = st.context.cookies.get(THEME_COOKIE)
    if value in THEMES:
        return value
    return "Dark" if st.context.theme.type == "dark" else DEFAULT_THEME


def request_theme(choice: str) -> None:
    """Bouton « Appliquer ce thème » : le changement est fait au prochain passage par apply_theme()."""
    ss["_theme_pending"] = choice


def _theme_script(body: str) -> None:
    """Exécute un script dans la page, dans un bloc masqué (.st-key-ws-theme-js) qui ne prend aucune place.

    FRAGILE : Streamlit mémorise le thème dans le stockage du navigateur sous la clé
    `stActiveTheme-<chemin de la page>-v2` (valeurs "Light", "Dark", "System"). Si une version de Streamlit change
    cette clé, le choix n'est plus appliqué (l'app reste utilisable, sur le thème par défaut).
    """
    script = f"""<script>(() => {{
      const key = `stActiveTheme-${{window.location.pathname}}-v2`;
      const store = window.localStorage;
      {body}
    }})();</script>"""
    with st.container(key="ws-theme-js"):
        st.html(script, unsafe_allow_javascript=True)


# Premier passage sur ce navigateur : thème Clair imposé une seule fois. Streamlit enregistre de lui-même
# « System » au premier chargement, d'où un marqueur propre à l'app. Il est posé avant le rechargement :
# jamais deux rechargements de suite ; si le stockage est bloqué, rien n'est rechargé.
_FIRST_VISIT_JS = f"""
      try {{
        if (!store.getItem("{INIT_MARK}")) {{
          let current = null;
          try {{ current = JSON.parse(store.getItem(key)); }} catch (e) {{}}
          store.setItem("{INIT_MARK}", "1");
          store.setItem(key, JSON.stringify("{DEFAULT_THEME}"));
          const dark = window.matchMedia("(prefers-color-scheme: dark)").matches;
          if (current === "Dark" || (current !== "{DEFAULT_THEME}" && dark)) {{ window.location.reload(); return; }}
        }}
      }} catch (e) {{}}
"""

# Thème réellement affiché, déduit de la couleur de fond de l'app et recopié sur <html data-ws-theme="…"> :
# le CSS suit ainsi tous les changements (Préférences, menu ⋮ de Streamlit, mode de l'ordinateur).
# Vérifié toutes les 0,7 s (coût négligeable), une seule surveillance par onglet.
_WATCH_JS = r"""
      if (!window.__wsThemeWatch) {
        const detect = () => {
          const app = document.querySelector('[data-testid="stApp"]') || document.body;
          const rgb = (getComputedStyle(app).backgroundColor.match(/\d+/g) || [255, 255, 255]).map(Number);
          const light = (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255 > 0.5;
          document.documentElement.dataset.wsTheme = light ? "light" : "dark";
        };
        detect();
        window.__wsThemeWatch = window.setInterval(detect, 700);
      }
"""


def _switch_theme(choice: str) -> None:
    """Enregistre le thème choisi dans le navigateur puis recharge la page pour l'appliquer."""
    _theme_script(f"""
      try {{ store.setItem("{INIT_MARK}", "1"); store.setItem(key, JSON.stringify("{choice}")); }} catch (e) {{}}
      document.cookie = "{THEME_COOKIE}={choice}; path=/; max-age=31536000; SameSite=Lax";
      window.location.reload();
    """)


def apply_theme() -> None:
    """Applique le style de l'app ; appelée une fois par exécution depuis app.py, juste après set_page_config."""
    pending = ss.pop("_theme_pending", None)
    if pending in THEMES:
        _switch_theme(pending)
    else:
        _theme_script(_FIRST_VISIT_JS + _WATCH_JS)
    st.html(_css())  # uniquement du <style> : Streamlit ne lui réserve aucune place


# ----------------------------- Tableaux éditables -----------------------------
def mark_columns(config: dict, disabled: Iterable[str] = (), columns: Iterable[str] | None = None) -> dict:
    """column_config complété : ✏️ devant le titre des colonnes modifiables, 🔒 devant celles en lecture seule.

    `columns` : colonnes du tableau, si certaines n'ont pas de réglage dans `config` (par défaut : celles de `config`).
    Seul le titre affiché change : les noms de colonnes des données restent les mêmes. Une colonne réglée à None
    (masquée) reste masquée.
    """
    out = dict(config)
    locked = set(disabled)
    for col in (config if columns is None else columns):
        conf = out.get(col, {})
        if conf is None:
            continue
        conf = {"label": conf} if isinstance(conf, str) else dict(conf)
        conf["label"] = f"{LOCKED_MARK if col in locked else EDITABLE_MARK} {conf.get('label') or col}"
        out[col] = conf
    return out
