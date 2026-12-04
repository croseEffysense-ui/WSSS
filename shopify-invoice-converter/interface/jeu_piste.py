"""Piste du bandeau : démo animée et mini-jeu de skate (sauter les obstacles, saut dosé par la durée de l'appui,
manuals, tricks, grinds et combos, plusieurs niveaux), records partagés par l'équipe.

Composant bidirectionnel `st.components.v2` (HTML/CSS/JS en ligne, styles isolés dans un shadow root) :
- hors partie, la démo est l'animation CSS d'origine (aucun JavaScript ne tourne) ;
- pendant une partie, une boucle requestAnimationFrame déplace la planche et les obstacles (DOM + transform) ;
  JavaScript et CSS dans interface/jeu_piste.js et interface/jeu_piste.css ;
- en fin de partie seulement, et seulement pour un score du classement, le score remonte à Python par un « trigger »
  (valeur ponctuelle : présente au rerun qui suit, puis None). Python le valide (stockage/records.py) et l'enregistre.
Clé stable (GAME_KEY) et état de la partie gardé sur l'élément piste : un rerun ne coupe pas une partie en cours.
FRAGILE : API v2 récente, à revérifier après une mise à jour de Streamlit (comme interface/theme.py).
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

from streamlit.components.v2 import component

from stockage import records
from stockage.config import load_scores, refresh_store, save_scores

from .etat import ss

log = logging.getLogger("converter.app")

_DIR = Path(__file__).resolve().parent
GAME_KEY = "ws-hdr-game"  # clé du composant : ne pas changer (identité gardée d'un rerun à l'autre)
TRACK_HEIGHT = 64  # px : piste d'origine (40) + place pour la ligne haute et les figures
SAVE_COOLDOWN = 5.0  # s entre deux enregistrements d'une même session

# Piste : mêmes éléments et classes `ws-hdr-*` que l'ancien bandeau, plus les couches du jeu
_HTML = """
<div class="ws-hdr-track" data-state="demo" tabindex="0" role="group"
     aria-label="Mini-jeu skate : cliquer ou appuyer sur Entrée pour jouer, puis Espace, flèche haut ou clic pour sauter les obstacles (maintenir pour sauter plus haut). Flèche droite ou gauche tenue au sol : manual ; pressée en l'air : trick. L'orange se saute, le reste se roule.">
  <div class="ws-hdr-curb"></div>
  <!-- Scène de la démo (cachée pendant une partie) : placée pour que la planche y arrive au même instant quelle que soit la largeur
       (centre de la planche au keyframe k : k/35 de la largeur + 64k/35 − 36 px) -->
  <div class="ws-demo ws-game-post" style="left: 2%"></div>
  <div class="ws-demo ws-game-hydrant" style="left: 62%"></div>
  <div class="ws-demo ws-game-lid" style="left: calc(11.43% - 39.7px)"></div>
  <div class="ws-demo ws-game-walk" style="left: calc(21.14% - 22.5px); width: calc(21.71% + 13.9px)"></div>
  <div class="ws-demo ws-game-rail" style="left: calc(49.43% - 4.4px); width: calc(10.29% + 6.6px)"></div>
  <div class="ws-demo ws-game-hole" style="left: calc(89.43% + 8.2px)"></div>
  <div class="ws-demo ws-demo-label ws-demo-l1" aria-hidden="true" style="left: calc(31.43% - 45.9px)">Manual</div>
  <div class="ws-demo ws-demo-label ws-demo-l2" aria-hidden="true" style="left: calc(54.29% - 25.3px)">Grind</div>
  <div class="ws-demo ws-demo-label ws-demo-l3" aria-hidden="true" style="left: calc(78.57% - 15.7px)">Kickflip</div>
  <div class="ws-game-decor" aria-hidden="true"></div>
  <div class="ws-game-obstacles" aria-hidden="true"></div>
  <div class="ws-game-figs" aria-hidden="true"><span class="ws-game-trick"></span><span class="ws-game-combo"></span></div>
  <div class="ws-game-zones" aria-hidden="true"><span>‹</span><span>›</span></div>
  <div class="ws-game-gauge" aria-hidden="true" hidden><span></span></div>
  <div class="ws-hdr-mover" aria-hidden="true"><span class="ws-hdr-deck"><span class="ws-hdr-spin"><span class="ws-hdr-plank"></span>
    <span class="ws-hdr-wheel ws-hdr-w1"></span><span class="ws-hdr-wheel ws-hdr-w2"></span></span></span></div>
  <div class="ws-game-msg" aria-live="polite"></div>
  <div class="ws-game-hud" aria-hidden="true"><span class="ws-game-hint"></span><span class="ws-game-score"></span></div>
  <div class="ws-game-entry" hidden>
    <label><span class="ws-game-rank">Top 50 !</span> <input type="text" maxlength="20" autocomplete="off" spellcheck="false" placeholder="Ton pseudo"
           aria-label="Ton pseudo (20 caractères maximum)"></label>
    <button type="button">OK</button>
  </div>
</div>
"""

# Styles et boucle de jeu : fichiers voisins, lus une fois au chargement du module (coloration et diffs lisibles).
# Constantes de vitesse, d'échelle et barème des figures du JS : alignés sur stockage/records.py (validation du score).
# Les invariants de jouabilité sont vérifiés par tests/configuration/test_records.py.
_CSS = (_DIR / "jeu_piste.css").read_text(encoding="utf-8")
_JS = (_DIR / "jeu_piste.js").read_text(encoding="utf-8")

_GAME = component("ws_track_game", html=_HTML, css=_CSS, js=_JS, isolate_styles=True)


def _on_record() -> None:
    """Fin de partie au classement : valide le score venu du navigateur puis l'enregistre (avant le rerun)."""
    payload = (ss.get(GAME_KEY) or {}).get("record")
    if not isinstance(payload, dict):
        return
    now = time.monotonic()
    if now - ss.get("ws_game_last_save", -SAVE_COOLDOWN) < SAVE_COOLDOWN:
        log.warning("Mini-jeu : record ignoré (envois trop rapprochés)")
        return
    score, why = records.validate_score(payload.get("score"), payload.get("duration_ms"),
                                        payload.get("distance"), payload.get("figures"))
    if score is None:
        log.warning("Mini-jeu : score refusé (%s) : %r", why, payload)
        return
    pseudo = records.clean_pseudo(payload.get("pseudo")) or records.random_skater()
    try:
        refresh_store()  # relit les records : un collègue a pu en enregistrer un entre-temps
        current = load_scores()
        if not records.qualifies(current, score):
            log.info("Mini-jeu : %d pts n'entre plus dans le top %d", score, records.MAX_RECORDS)
            return
        board = records.add_score(current, pseudo, score, records.now_text())
        save_scores(board)
    except (OSError, ValueError) as exc:
        log.error("Mini-jeu : enregistrement du record impossible : %s", exc)
        return
    ss["ws_game_last_save"] = now
    place = next((i for i, r in enumerate(board, 1) if r["pseudo"].casefold() == pseudo.casefold()), 0)
    rank = f"{place}{'re' if place == 1 else 'e'} place"
    log.info("Mini-jeu : record de %s, %d pts (%s)", pseudo, score, rank)
    ss["ws_game_flash"] = {"id": int(time.time() * 1000), "text": f"🏆 {pseudo} · {score} pts · {rank}"}


def render_track_game() -> None:
    """Piste du bandeau (démo et mini-jeu). Ne renvoie une valeur qu'en fin de partie, traitée par _on_record."""
    try:
        board, enabled = load_scores(), True
    except (OSError, ValueError) as exc:  # onglet « scores » illisible : on joue quand même, sans records
        log.warning("Mini-jeu : records indisponibles : %s", exc)
        board, enabled = [], False
    data = {
        "best": board[0] if board else None,
        "threshold": records.threshold(board),
        "skaters": records.SKATERS,
        "top": records.MAX_RECORDS,
        "enabled": enabled,
        "flash": ss.get("ws_game_flash"),
    }
    _GAME(key=GAME_KEY, data=data, height=TRACK_HEIGHT, on_record_change=_on_record)
