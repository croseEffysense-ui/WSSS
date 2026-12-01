"""Piste du bandeau : démo animée et mini-jeu de skate (sauter les obstacles), records partagés par l'équipe.

Composant bidirectionnel `st.components.v2` (HTML/CSS/JS en ligne, styles isolés dans un shadow root) :
- hors partie, la démo est l'animation CSS d'origine (aucun JavaScript ne tourne) ;
- pendant une partie, une boucle requestAnimationFrame déplace la planche et les obstacles (DOM + transform) ;
- en fin de partie seulement, et seulement pour un score du top 10, le score remonte à Python par un « trigger »
  (valeur ponctuelle : présente au rerun qui suit, puis None). Python le valide (stockage/records.py) et l'enregistre.
Clé stable (GAME_KEY) et état de la partie gardé sur l'élément piste : un rerun ne coupe pas une partie en cours.
FRAGILE : API v2 récente, à revérifier après une mise à jour de Streamlit (comme interface/theme.py).
"""
from __future__ import annotations

import logging
import time

from streamlit.components.v2 import component

from stockage import records
from stockage.config import load_scores, refresh_store, save_scores

from .etat import ss

log = logging.getLogger("converter.app")

GAME_KEY = "ws-hdr-game"  # clé du composant : ne pas changer (identité gardée d'un rerun à l'autre)
TRACK_HEIGHT = 40  # px, hauteur de la piste d'origine
SAVE_COOLDOWN = 5.0  # s entre deux enregistrements d'une même session

# Piste : mêmes éléments et classes `ws-hdr-*` que l'ancien bandeau, plus les couches du jeu
_HTML = """
<div class="ws-hdr-track" data-state="demo" tabindex="0" role="group"
     aria-label="Mini-jeu skate : cliquer ou appuyer sur Entrée pour jouer, puis Espace, flèche haut ou clic pour sauter les obstacles">
  <div class="ws-hdr-curb"></div>
  <div class="ws-game-obstacles" aria-hidden="true"></div>
  <div class="ws-hdr-mover" aria-hidden="true"><span class="ws-hdr-deck"><span class="ws-hdr-plank"></span>
    <span class="ws-hdr-wheel ws-hdr-w1"></span><span class="ws-hdr-wheel ws-hdr-w2"></span></span></div>
  <div class="ws-game-msg" aria-live="polite"></div>
  <div class="ws-game-hud" aria-hidden="true"><span class="ws-game-hint"></span><span class="ws-game-score"></span></div>
  <div class="ws-game-entry" hidden>
    <label>Top 10 ! <input type="text" maxlength="20" autocomplete="off" spellcheck="false" placeholder="Ton pseudo"
           aria-label="Ton pseudo (20 caractères maximum)"></label>
    <button type="button">OK</button>
  </div>
</div>
"""

# Styles de la piste (repris tels quels de l'ancien bandeau) + couches du jeu. Couleurs en currentColor : suivent le thème.
_CSS = """
:host { display: block; }
/* Piste : ligne de sol + trottoir ; overflow caché pour que la planche entre et sorte du cadre */
.ws-hdr-track { position: relative; height: 40px; overflow: hidden; cursor: pointer; border-radius: 4px;
                outline: none; user-select: none; -webkit-user-select: none; touch-action: manipulation;
                -webkit-tap-highlight-color: transparent; }
.ws-hdr-track:focus-visible { box-shadow: inset 0 0 0 2px #ff5a1f; }
.ws-hdr-track::after { content: ""; position: absolute; left: 0; right: 0; bottom: 0; height: 2px;
                       background: currentColor; opacity: .3; }
.ws-hdr-curb { position: absolute; left: 60%; bottom: 2px; width: 38px; height: 7px; border-radius: 2px 2px 0 0;
               border-top: 3px solid #ff5a1f; background: color-mix(in srgb, currentColor 30%, transparent); }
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
}
@keyframes ws-hdr-roll { 0% { transform: translateX(0); } 35%, 100% { transform: translateX(calc(100% + 64px)); } }
@keyframes ws-hdr-ollie {
  0%, 16% { transform: none; }
  18% { transform: translateY(-5px) rotate(-14deg); }
  21% { transform: translateY(-18px) rotate(0); }
  24% { transform: translateY(-5px) rotate(6deg); }
  25.5%, 100% { transform: none; }
}

/* Partie en cours : la démo CSS s'efface, la planche et les obstacles sont placés par le script */
.ws-hdr-track:not([data-state="demo"]) :is(.ws-hdr-mover, .ws-hdr-deck) { animation: none; }
.ws-hdr-track:not([data-state="demo"]) .ws-hdr-mover { transform: none; }
.ws-hdr-track:not([data-state="demo"]) > .ws-hdr-curb { display: none; }
/* Obstacles, dans le style du trottoir : corps gris, dessus orange */
.ws-game-obstacles { position: absolute; inset: 0; pointer-events: none; }
.ws-game-obstacles > * { position: absolute; left: 0; bottom: 2px; will-change: transform; }
.ws-game-cone { width: 14px; height: 15px; clip-path: polygon(36% 0, 64% 0, 100% 100%, 0 100%);
                background: linear-gradient(#ff5a1f 0 28%, color-mix(in srgb, currentColor 30%, transparent) 28%); }
.ws-game-rail { width: 46px; height: 6px; border-top: 3px solid #ff5a1f; border-radius: 2px 2px 0 0; }
.ws-game-rail::before, .ws-game-rail::after { content: ""; position: absolute; bottom: 0; width: 3px; height: 6px;
                                              background: color-mix(in srgb, currentColor 30%, transparent); }
.ws-game-rail::before { left: 5px; } .ws-game-rail::after { right: 5px; }
/* Score et record, discrets à droite ; messages (« Gamelle ! ») à côté de la planche */
.ws-game-hud { position: absolute; right: .3rem; top: 3px; font-size: .75rem; line-height: 1.2; white-space: nowrap;
               color: color-mix(in srgb, currentColor 75%, transparent); font-variant-numeric: tabular-nums;
               pointer-events: none; }
.ws-game-hint { opacity: 0; transition: opacity .2s; }
.ws-hdr-track[data-state="demo"]:is(:hover, :focus-visible) .ws-game-hint { opacity: 1; }
.ws-hdr-track[data-state="entry"] .ws-game-hud { display: none; }
.ws-game-msg { position: absolute; left: 120px; top: 50%; transform: translateY(-60%); pointer-events: none;
               white-space: nowrap; font: italic 900 .95rem/1.2 Impact, "Arial Black", system-ui, sans-serif;
               text-transform: uppercase; }
.ws-game-msg:empty { display: none; }
/* Saisie du pseudo, comme une borne d'arcade */
.ws-game-entry { position: absolute; right: .3rem; top: 50%; transform: translateY(-50%); display: flex;
                 align-items: center; gap: .35rem; font-size: .8rem; }
.ws-game-entry[hidden] { display: none; }
.ws-game-entry label { display: flex; align-items: center; gap: .35rem; font-weight: 700; }
.ws-game-entry input { width: 11rem; height: 26px; box-sizing: border-box; padding: 0 .4rem; border-radius: 5px;
                       border: 1px solid color-mix(in srgb, currentColor 35%, transparent); background: transparent;
                       color: inherit; font: inherit; font-weight: 400; }
.ws-game-entry input:focus { outline: 2px solid #ff5a1f; outline-offset: 0; }
.ws-game-entry button { height: 26px; padding: 0 .6rem; border: 0; border-radius: 5px; transform: skew(-8deg);
                        background: #ff5a1f; color: #fff; font: inherit; font-weight: 700; cursor: pointer; }
@media (max-width: 640px) { .ws-game-entry input { width: 7rem; } .ws-game-msg { left: 112px; } }
"""

# Boucle de jeu. Constantes de vitesse et d'échelle : alignées sur stockage/records.py (validation du score).
_JS = """
const PX_PER_M = 50, SPEED_START = 200, SPEED_GAIN = 6, SPEED_MAX = 520;
const JUMP_PEAK = 22, AIR_TIME = 0.55;                 // ollie : 22 px de haut, 0,55 s en l'air
const V0 = 4 * JUMP_PEAK / AIR_TIME, G = 2 * V0 / AIR_TIME;
const STEP = 1 / 120, BUFFER = 0.1;                    // pas fixe ; appui gardé 0,1 s avant la réception
const BOARD_X = 48, HIT_L = 10, HIT_R = 46;            // planche pendant une partie ; zone de contact (roues)
const KINDS = [                                        // h : hauteur à franchir (px)
  { cls: "ws-hdr-curb", w: 38, h: 10, weight: 45, from: 0 },
  { cls: "ws-game-cone", w: 14, h: 15, weight: 30, from: 0 },
  { cls: "ws-game-rail", w: 46, h: 9, weight: 25, from: 6 },
];

function createGame(track) {
  const $ = (s) => track.querySelector(s);
  const deck = $(".ws-hdr-deck"), layer = $(".ws-game-obstacles"), msg = $(".ws-game-msg");
  const hint = $(".ws-game-hint"), scoreEl = $(".ws-game-score"), entry = $(".ws-game-entry");
  const input = entry.querySelector("input"), okBtn = entry.querySelector("button");
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  let data = {}, send = null, state = "demo", raf = 0, last = 0, acc = 0, timers = [], idle = 0;
  let t = 0, dist = 0, speed = SPEED_START, y = 0, vy = 0, buffered = 0, obstacles = [], nextX = 0, width = 0;
  let score = 0, durationMs = 0, lastFlash = null, flashText = "", flashUntil = 0, hudText = "";

  const later = (fn, ms) => timers.push(setTimeout(fn, ms));
  const clearTimers = () => { timers.forEach(clearTimeout); timers = []; clearTimeout(idle); };
  const best = () => (data.best && data.best.score) || 0;
  const setState = (s) => { state = s; track.dataset.state = s; };

  function hud() {
    let text;
    if (state === "play" || state === "paused" || state === "over") {
      const m = Math.floor(dist / PX_PER_M);
      text = `${m} m · record ${Math.max(m, best())} m`;
    } else if (flashText && performance.now() < flashUntil) {
      text = flashText;
    } else {
      text = data.best ? `record ${data.best.score} m · ${data.best.pseudo}` : "";
    }
    if (text !== hudText) { hudText = text; scoreEl.textContent = text; }  // textContent : pseudo jamais interprété
    hint.textContent = state === "demo" && !reduced.matches ? (text ? "Cliquer pour jouer · " : "Cliquer pour jouer") : "";
  }

  function demo() {
    clearTimers();
    entry.hidden = true;
    layer.replaceChildren(); obstacles = [];
    deck.style.transition = ""; deck.style.transform = "";
    setState("demo");  // la démo CSS repart de zéro (animations réappliquées)
    msg.textContent = reduced.matches ? "Cliquer pour jouer" : "";
    hud();
  }

  function start() {
    clearTimers();
    layer.replaceChildren(); obstacles = [];
    t = 0; dist = 0; speed = SPEED_START; y = 0; vy = 0; buffered = 0; acc = 0;
    width = track.clientWidth; nextX = Math.min(width, BOARD_X + 380);  // premier obstacle sans attendre
    deck.style.transition = ""; msg.textContent = "";
    setState("play");
    place(); hud();
    last = performance.now(); raf = requestAnimationFrame(frame);
  }

  function pause() {
    cancelAnimationFrame(raf); raf = 0;
    setState("paused"); msg.textContent = "Pause — cliquer pour reprendre";
  }

  function resume() {
    msg.textContent = ""; setState("play");
    acc = 0; last = performance.now(); raf = requestAnimationFrame(frame);
  }

  function spawn() {
    const pool = KINDS.filter((k) => t >= k.from);
    let r = Math.random() * pool.reduce((s, k) => s + k.weight, 0), kind = pool[0];
    for (const k of pool) { if ((r -= k.weight) < 0) { kind = k; break; } }
    const el = document.createElement("div");
    el.className = kind.cls;
    layer.appendChild(el);
    obstacles.push({ el, x: nextX, w: kind.w, h: kind.h });
    // Écart toujours franchissable : de quoi atterrir et ressauter, puis une part de hasard
    const minGap = speed * AIR_TIME * 1.3 + 70;
    nextX += kind.w + Math.max(minGap, speed * (0.9 + Math.random() * 1.1));
    width = track.clientWidth;
  }

  function step(dt) {
    t += dt;
    speed = Math.min(SPEED_MAX, SPEED_START + SPEED_GAIN * t);
    const dx = speed * dt;
    dist += dx;
    // Saut : gravité constante ; un appui juste avant la réception repart aussitôt
    if (y > 0 || vy > 0) { vy -= G * dt; y += vy * dt; if (y <= 0) { y = 0; vy = 0; } }
    if (buffered > 0) { buffered -= dt; if (y === 0 && vy === 0) { vy = V0; buffered = 0; } }
    // Obstacles : défilent vers la gauche, nouveaux à droite, retirés une fois sortis
    nextX -= dx;
    for (const o of obstacles) o.x -= dx;
    while (obstacles.length && obstacles[0].x + obstacles[0].w < -10) obstacles.shift().el.remove();
    if (nextX <= width + 20) spawn();
    // Collision : roues contre obstacle, 2 px de tolérance en hauteur
    for (const o of obstacles) {
      if (o.x < BOARD_X + HIT_R && o.x + o.w > BOARD_X + HIT_L && y < o.h - 2) { crash(); return; }
    }
  }

  function place() {
    // Inclinaison comme l'ollie de la démo : -14° à l'appel, 0 au sommet, +6° à la réception
    const tilt = y > 0 ? (vy > 0 ? -14 * vy / V0 : -6 * vy / V0) : 0;
    deck.style.transform = `translate(${BOARD_X + 64}px, ${(-y).toFixed(1)}px) rotate(${tilt.toFixed(1)}deg)`;
    for (const o of obstacles) o.el.style.transform = `translateX(${o.x.toFixed(1)}px)`;
  }

  function frame(now) {
    raf = 0;
    if (!track.isConnected) return stop();
    if (state !== "play") return;
    acc += Math.min((now - last) / 1000, 0.1); last = now;  // au plus 0,1 s rattrapée d'un coup
    while (acc >= STEP && state === "play") { step(STEP); acc -= STEP; }
    if (state !== "play") return;
    place(); hud();
    raf = requestAnimationFrame(frame);
  }

  function crash() {
    setState("over");
    score = Math.floor(dist / PX_PER_M); durationMs = Math.round(t * 1000);
    place(); hud();
    deck.style.transition = "transform .3s ease-out";
    deck.style.transform = `translate(${BOARD_X + 78}px, 0) rotate(${reduced.matches ? 0 : 24}deg)`;
    msg.textContent = `Gamelle ! ${score} m`;
    // Le pseudo n'est demandé que si le score entre dans le top 10 (seuil fourni par Python)
    const top = data.enabled !== false && send && score > 0 && score > (data.threshold || 0);
    later(top ? askPseudo : demo, top ? 1400 : 2800);
  }

  function askPseudo() {
    setState("entry");
    msg.textContent = `${score} m`;
    const names = data.skaters || [];
    input.value = names.length ? names[Math.floor(Math.random() * names.length)] : "";
    entry.hidden = false;
    input.focus({ preventScroll: true }); input.select();
    armIdle();
  }

  // Sans réponse pendant 30 s, le record est gardé sous le nom proposé (comme une borne d'arcade)
  function armIdle() { clearTimeout(idle); idle = setTimeout(submit, 30000); }

  function submit() {
    if (state !== "entry") return;
    clearTimeout(idle);
    send("record", { score, duration_ms: durationMs, pseudo: input.value.slice(0, 20) });
    entry.hidden = true; setState("over"); msg.textContent = "Envoyé !";
    track.focus({ preventScroll: true });
    later(demo, 1500);
  }

  function cancel() {
    if (state !== "entry") return;
    track.focus({ preventScroll: true });
    demo();
  }

  function ollie() { buffered = BUFFER; }

  function stop() {
    cancelAnimationFrame(raf); raf = 0; clearTimers();
    document.removeEventListener("visibilitychange", onVisibility);
  }

  // Clavier : seulement quand la piste elle-même a le focus (jamais les touches d'un champ de l'app)
  track.addEventListener("keydown", (e) => {
    if (e.target !== track) return;
    const space = e.key === " " || e.code === "Space";
    if (state === "play") {
      if (space || e.key === "ArrowUp" || e.key === "Enter") { e.preventDefault(); ollie(); }
    } else if (state === "demo" || state === "paused") {
      if (space || e.key === "Enter") { e.preventDefault(); if (!e.repeat) (state === "paused" ? resume : start)(); }
    } else if (space || e.key === "ArrowUp") {
      e.preventDefault();  // pas de défilement de page pendant « Gamelle ! »
    }
  });
  track.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || entry.contains(e.target)) return;
    e.preventDefault(); track.focus({ preventScroll: true });
    if (state === "play") ollie(); else if (state === "demo") start(); else if (state === "paused") resume();
  });
  // Champ pseudo : Entrée valide, Échap abandonne ; ses touches ne remontent pas jusqu'à la piste
  input.addEventListener("keydown", (e) => {
    e.stopPropagation();
    if (e.key === "Enter") { e.preventDefault(); submit(); }
    else if (e.key === "Escape") { e.preventDefault(); cancel(); }
  });
  input.addEventListener("input", armIdle);
  okBtn.addEventListener("click", submit);
  // Onglet caché : pause (aucun calcul en arrière-plan)
  const onVisibility = () => {
    if (!track.isConnected) return stop();
    if (document.hidden && state === "play") pause();
  };
  document.addEventListener("visibilitychange", onVisibility);
  reduced.addEventListener?.("change", () => { if (state === "demo") demo(); });

  demo();
  return {
    // Appelée à chaque rendu (rerun) : on ne fait que mettre à jour les données, la partie continue
    update(newData, setTrigger) {
      data = newData || {}; send = setTrigger;
      const flash = data.flash;
      if (flash && flash.id !== lastFlash) {
        lastFlash = flash.id; flashText = flash.text; flashUntil = performance.now() + 6000;
        later(hud, 6050);
      }
      hud();
    },
  };
}

export default function ({ parentElement, data, setTriggerValue }) {
  const track = parentElement.querySelector(".ws-hdr-track");
  if (!track) return;
  // Une seule instance par élément piste : un rerun ne relance ni ne coupe la partie
  const game = track.__wsGame || (track.__wsGame = createGame(track));
  game.update(data, setTriggerValue);
}
"""

_GAME = component("ws_track_game", html=_HTML, css=_CSS, js=_JS, isolate_styles=True)


def _on_record() -> None:
    """Fin de partie dans le top 10 : valide le score venu du navigateur puis l'enregistre (avant le rerun)."""
    payload = (ss.get(GAME_KEY) or {}).get("record")
    if not isinstance(payload, dict):
        return
    now = time.monotonic()
    if now - ss.get("ws_game_last_save", -SAVE_COOLDOWN) < SAVE_COOLDOWN:
        log.warning("Mini-jeu : record ignoré (envois trop rapprochés)")
        return
    score, why = records.validate_score(payload.get("score"), payload.get("duration_ms"))
    if score is None:
        log.warning("Mini-jeu : score refusé (%s) : %r", why, payload)
        return
    pseudo = records.clean_pseudo(payload.get("pseudo")) or records.random_skater()
    try:
        refresh_store()  # relit les records : un collègue a pu en enregistrer un entre-temps
        current = load_scores()
        if not records.qualifies(current, score):
            log.info("Mini-jeu : %d m n'entre plus dans le top %d", score, records.MAX_RECORDS)
            return
        board = records.add_score(current, pseudo, score, records.now_text())
        save_scores(board)
    except (OSError, ValueError) as exc:
        log.error("Mini-jeu : enregistrement du record impossible : %s", exc)
        return
    ss["ws_game_last_save"] = now
    place = next((i for i, r in enumerate(board, 1) if r["pseudo"].casefold() == pseudo.casefold()), 0)
    rank = f"{place}{'re' if place == 1 else 'e'} place"
    log.info("Mini-jeu : record de %s, %d m (%s)", pseudo, score, rank)
    ss["ws_game_flash"] = {"id": int(time.time() * 1000), "text": f"🏆 {pseudo} · {score} m · {rank}"}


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
        "enabled": enabled,
        "flash": ss.get("ws_game_flash"),
    }
    _GAME(key=GAME_KEY, data=data, height=TRACK_HEIGHT, on_record_change=_on_record)
