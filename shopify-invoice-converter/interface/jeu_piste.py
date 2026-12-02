"""Piste du bandeau : démo animée et mini-jeu de skate (sauter les obstacles, saut dosé par la durée de l'appui),
records partagés par l'équipe.

Composant bidirectionnel `st.components.v2` (HTML/CSS/JS en ligne, styles isolés dans un shadow root) :
- hors partie, la démo est l'animation CSS d'origine (aucun JavaScript ne tourne) ;
- pendant une partie, une boucle requestAnimationFrame déplace la planche et les obstacles (DOM + transform) ;
- en fin de partie seulement, et seulement pour un score du classement, le score remonte à Python par un « trigger »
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
     aria-label="Mini-jeu skate : cliquer ou appuyer sur Entrée pour jouer, puis Espace, flèche haut ou clic pour sauter les obstacles (maintenir pour sauter plus haut). L'orange se saute, le reste se roule.">
  <div class="ws-hdr-curb"></div>
  <!-- Scène de la démo (cachée pendant une partie) : placée pour que la planche y arrive au même instant quelle que soit la largeur -->
  <div class="ws-demo ws-game-post" style="left: 2%"></div>
  <div class="ws-demo ws-game-hydrant" style="left: 57%"></div>
  <div class="ws-demo ws-game-lid" style="left: calc(17.14% - 23px)"></div>
  <div class="ws-demo ws-game-walk" style="left: calc(25.71% - 4.5px); width: calc(27.15% - 12.7px)"></div>
  <div class="ws-demo ws-game-crack" style="left: 40%; bottom: 4px"></div>
  <div class="ws-demo ws-game-hole" style="left: calc(84.86% + 27.3px)"></div>
  <div class="ws-game-decor" aria-hidden="true"></div>
  <div class="ws-game-obstacles" aria-hidden="true"></div>
  <div class="ws-hdr-mover" aria-hidden="true"><span class="ws-hdr-deck"><span class="ws-hdr-plank"></span>
    <span class="ws-hdr-wheel ws-hdr-w1"></span><span class="ws-hdr-wheel ws-hdr-w2"></span></span></div>
  <div class="ws-game-msg" aria-live="polite"></div>
  <div class="ws-game-hud" aria-hidden="true"><span class="ws-game-hint"></span><span class="ws-game-score"></span></div>
  <div class="ws-game-entry" hidden>
    <label><span class="ws-game-rank">Top 50 !</span> <input type="text" maxlength="20" autocomplete="off" spellcheck="false" placeholder="Ton pseudo"
           aria-label="Ton pseudo (20 caractères maximum)"></label>
    <button type="button">OK</button>
  </div>
</div>
"""

# Styles de la piste (repris tels quels de l'ancien bandeau) + couches du jeu. Couleurs en currentColor : suivent le thème.
# Code du danger : pas d'orange = jamais mortel (fissure, plaque fermée, dessus du trottoir) ; l'orange se saute.
_CSS = """
:host { display: block; }
/* Piste : ligne de sol + trottoir ; overflow caché pour que la planche entre et sorte du cadre */
.ws-hdr-track { position: relative; height: 40px; overflow: hidden; cursor: pointer; border-radius: 4px;
                outline: none; user-select: none; -webkit-user-select: none; touch-action: manipulation;
                -webkit-tap-highlight-color: transparent; -webkit-touch-callout: none; isolation: isolate; }
/* Partie en cours : un appui long au doigt ne fait ni défiler, ni zoomer (hors partie, la page défile normalement) */
.ws-hdr-track:is([data-state="play"], [data-state="paused"]) { touch-action: none; }
.ws-hdr-track:focus-visible { box-shadow: inset 0 0 0 2px #ff5a1f; }
/* Ligne de sol sous tous les éléments (trou, fissures) : z-index -1 dans la piste isolée */
.ws-hdr-track::after { content: ""; position: absolute; left: 0; right: 0; bottom: 0; height: 2px;
                       background: currentColor; opacity: .3; z-index: -1; }
.ws-hdr-curb { position: absolute; left: calc(62.86% + 19.2px); bottom: 2px; width: 38px; height: 7px; border-radius: 2px 2px 0 0;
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
/* Démo : cahot sur la plaque, ollie court sur le trottoir, saut maintenu au-dessus du bloc, ollie court sur le trou */
@keyframes ws-hdr-ollie {
  0%, 5.8% { transform: none; }
  6% { transform: translateY(1px); }
  6.2%, 8% { transform: none; }
  8.6% { transform: translateY(-5px) rotate(-12deg); }
  9.6% { transform: translateY(-11px) rotate(0); }
  10.6% { transform: translateY(-6px) rotate(4deg); }
  10.9%, 18.5% { transform: translateY(-6px); }
  19.2% { transform: translateY(0) rotate(3deg); }
  19.5%, 21% { transform: none; }
  21.8% { transform: translateY(-8px) rotate(-14deg); }
  24.7% { transform: translateY(-20px) rotate(0); }
  27% { transform: translateY(-9px) rotate(6deg); }
  27.9%, 29.5% { transform: none; }
  30.2% { transform: translateY(-5px) rotate(-12deg); }
  31.4% { transform: translateY(-10px) rotate(0); }
  32.6% { transform: translateY(-4px) rotate(5deg); }
  33.3%, 100% { transform: none; }
}

/* Partie en cours : la démo CSS s'efface, la planche et les obstacles sont placés par le script */
.ws-hdr-track:not([data-state="demo"]) :is(.ws-hdr-mover, .ws-hdr-deck) { animation: none; }
.ws-hdr-track:not([data-state="demo"]) .ws-hdr-mover { transform: none; }
.ws-hdr-track:not([data-state="demo"]) > :is(.ws-hdr-curb, .ws-demo) { display: none; }
/* Obstacles, dans le style du trottoir : corps gris, dessus orange */
.ws-game-obstacles, .ws-game-decor { position: absolute; inset: 0; pointer-events: none; }
.ws-game-obstacles > *, .ws-game-decor > * { position: absolute; left: 0; bottom: 2px; will-change: transform; }
.ws-demo { position: absolute; bottom: 2px; }
.ws-game-cone { width: 14px; height: 15px; clip-path: polygon(36% 0, 64% 0, 100% 100%, 0 100%);
                background: linear-gradient(#ff5a1f 0 28%, color-mix(in srgb, currentColor 30%, transparent) 28%); }
.ws-game-rail { width: 46px; height: 6px; border-top: 3px solid #ff5a1f; border-radius: 2px 2px 0 0; }
.ws-game-rail::before, .ws-game-rail::after { content: ""; position: absolute; bottom: 0; width: 3px; height: 6px;
                                              background: color-mix(in srgb, currentColor 30%, transparent); }
.ws-game-rail::before { left: 5px; } .ws-game-rail::after { right: 5px; }
/* Trottoir surélevé (6 px) : bordure orange sur l'arête de montée (elle se saute) ; dessus et descente sans danger */
.ws-game-walk { height: 4px; border-top: 2px solid color-mix(in srgb, currentColor 55%, transparent);
                background: color-mix(in srgb, currentColor 18%, transparent); border-radius: 0 3px 0 0; }
.ws-game-walk::before { content: ""; position: absolute; left: 0; top: -2px; width: 10px; height: 6px; box-sizing: border-box;
                        border-top: 3px solid #ff5a1f; border-left: 2px solid #ff5a1f; border-radius: 2px 0 0 0; }
/* Au ras du sol, sans orange donc sans danger : plaque fermée et fissure (un simple cahot) */
.ws-game-lid { width: 22px; height: 3px; bottom: 1px; border-radius: 50%;
               background: repeating-linear-gradient(90deg, color-mix(in srgb, currentColor 60%, transparent) 0 4px,
                                                     color-mix(in srgb, currentColor 35%, transparent) 4px 6px); }
.ws-game-crack { width: 16px; height: 3px; bottom: 0; background: color-mix(in srgb, currentColor 60%, transparent);
                 clip-path: polygon(0 40%, 22% 0, 45% 55%, 70% 5%, 100% 45%, 100% 80%, 70% 45%, 45% 100%, 22% 40%, 0 85%); }
/* Plaque ouverte : trou hachuré orange, mortel ; le couvercle (gris) est posé à côté */
.ws-game-hole { width: 26px; height: 4px; bottom: 0;
                background: repeating-linear-gradient(-45deg, #ff5a1f 0 3px, color-mix(in srgb, currentColor 85%, transparent) 3px 6px); }
.ws-game-hole::after { content: ""; position: absolute; left: 30px; bottom: 2px; width: 18px; height: 2px; border-radius: 1px;
                       background: color-mix(in srgb, currentColor 40%, transparent); }
/* Décor de fond, très pâle et sans orange : jamais un obstacle */
.ws-game-hydrant { width: 6px; height: 10px; border-radius: 3px 3px 1px 1px; background: currentColor; opacity: .12; }
.ws-game-hydrant::before { content: ""; position: absolute; left: -2px; top: 4px; width: 10px; height: 2px; border-radius: 1px;
                           background: currentColor; }
.ws-game-post { width: 4px; height: 12px; border-radius: 2px 2px 0 0; background: currentColor; opacity: .12; }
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
# Les invariants de jouabilité (saut, obstacles, écarts) sont vérifiés par tests/configuration/test_records.py.
_JS = """
const PX_PER_M = 50, SPEED_START = 180, SPEED_GAIN = 4, SPEED_MAX = 440;
const JUMP_PEAK = 20, AIR_TIME = 0.58;                 // saut maximal (appui maintenu) : 20 px, 0,58 s en l'air ; 20 px = plafond des roues
const JUMP_MIN = 10, AIR_MIN = 0.38;                   // ollie court (appui bref) : 10 px, 0,38 s en l'air
const V0 = 4 * JUMP_MIN / AIR_MIN, G = 2 * V0 / AIR_MIN;
const HOLD_MAX = 0.2, HOLD_GRAV = 0.4;                 // appui pris en compte 0,2 s au plus ; gravité ×0,4 tant qu'il dure
const STEP = 1 / 120, BUFFER = 0.12, COYOTE = 0.08;    // pas fixe ; appui gardé avant la réception ; saut encore permis après un rebord
const BOARD_X = 48, HIT_L = 13, HIT_R = 43;            // planche pendant une partie ; zone de contact (roues)
const HIT_TOL = 3, LAND_TOL = 4, WHEELS = [15, 41];    // tolérance en hauteur ; réception sur un dessus ; centre des roues (trous)
const REACT = 0.3, PARALLAX = 0.5;                     // temps de réaction gardé après chaque motif ; vitesse relative du décor
const KINDS = [                                        // h : hauteur à franchir (px) ; land : on peut se poser dessus ; inset : contact réduit
  { cls: "ws-hdr-curb", w: 38, h: 10, weight: 30, from: 0, land: true },
  { cls: "ws-game-walk", w: 0, h: 6, weight: 20, from: 4, land: true, walk: true },
  { cls: "ws-game-rail", w: 46, h: 9, weight: 20, from: 6, land: true },
  { cls: "ws-game-cone", w: 14, h: 15, weight: 25, from: 8, inset: 3 },
  { cls: "ws-game-hole", w: 26, h: 0, weight: 15, from: 12, inset: 4, hole: true },
  { cls: "ws-hdr-curb", w: 38, h: 10, weight: 10, from: 25, land: true, pair: true },
];

function createGame(track) {
  const $ = (s) => track.querySelector(s);
  const deck = $(".ws-hdr-deck"), layer = $(".ws-game-obstacles"), msg = $(".ws-game-msg");
  const hint = $(".ws-game-hint"), scoreEl = $(".ws-game-score"), entry = $(".ws-game-entry");
  const input = entry.querySelector("input"), okBtn = entry.querySelector("button");
  const decorLayer = $(".ws-game-decor"), rankEl = $(".ws-game-rank");
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  let data = {}, send = null, state = "demo", raf = 0, last = 0, acc = 0, timers = [], idle = 0;
  let t = 0, dist = 0, speed = SPEED_START, y = 0, vy = 0, buffered = 0, obstacles = [], nextX = 0, width = 0;
  let grounded = true, leftAt = -1, holdT = 0, holdCut = true, jolt = 0, decor = [], nextDecor = 0, pointer = null;
  let score = 0, durationMs = 0, lastFlash = null, flashText = "", flashUntil = 0, hudText = "";
  const keys = new Set();  // touches de saut tenues (appui maintenu)

  const later = (fn, ms) => timers.push(setTimeout(fn, ms));
  const clearTimers = () => { timers.forEach(clearTimeout); timers = []; clearTimeout(idle); };
  const best = () => (data.best && data.best.score) || 0;
  const setState = (s) => { state = s; track.dataset.state = s; };
  // Appui en cours (clavier ou pointeur) : dose la hauteur du saut
  const holding = () => keys.size > 0 || pointer !== null;
  const release = () => { keys.clear(); pointer = null; };

  function hud() {
    let text;
    if (state === "play" || state === "paused" || state === "over") {
      const m = Math.floor(dist / PX_PER_M);
      const lead = state === "play" && t < 3 ? "maintenir = plus haut · " : "";  // rappel en début de partie
      text = `${lead}${m} m · record ${Math.max(m, best())} m`;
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
    decorLayer.replaceChildren(); decor = [];
    deck.style.transition = ""; deck.style.transform = "";
    setState("demo");  // la démo CSS repart de zéro (animations réappliquées)
    msg.textContent = reduced.matches ? "Cliquer pour jouer" : "";
    hud();
  }

  function start() {
    clearTimers();
    layer.replaceChildren(); obstacles = [];
    decorLayer.replaceChildren(); decor = [];
    t = 0; dist = 0; speed = SPEED_START; y = 0; vy = 0; buffered = 0; acc = 0;
    grounded = true; leftAt = -1; holdT = 0; holdCut = true; jolt = 0; release();
    width = track.clientWidth; nextX = Math.min(width, BOARD_X + 380);  // premier obstacle sans attendre
    nextDecor = Math.random() * 200;
    deck.style.transition = ""; msg.textContent = "";
    setState("play");
    place(); hud();
    last = performance.now(); raf = requestAnimationFrame(frame);
  }

  function pause() {
    cancelAnimationFrame(raf); raf = 0; release();
    setState("paused"); msg.textContent = "Pause — cliquer pour reprendre";
  }

  function resume() {
    msg.textContent = ""; setState("play");
    acc = 0; last = performance.now(); raf = requestAnimationFrame(frame);
  }

  // Élément de piste (obstacle, trottoir, trou) ; `w` donné pour le trottoir, de longueur variable
  function add(kind, x, w = kind.w) {
    const el = document.createElement("div");
    el.className = kind.cls;
    if (kind.walk) el.style.width = `${w}px`;
    layer.appendChild(el);
    obstacles.push({ el, x, w, h: kind.h, land: !!kind.land, inset: kind.inset || 0, hole: !!kind.hole, flat: false });
  }

  // Fissure ou plaque fermée, sur la chaussée (h = 0) ou sur le trottoir : un cahot, jamais un danger
  function flat(x, h) {
    const lid = Math.random() < 0.4, el = document.createElement("div");
    const w = lid ? 22 : 10 + Math.round(Math.random() * 18);
    el.className = lid ? "ws-game-lid" : "ws-game-crack";
    el.style.width = `${w}px`;
    if (h) el.style.bottom = `${lid ? h + 1 : h - 2}px`;
    layer.appendChild(el);
    obstacles.push({ el, x, w, h, land: false, inset: 0, hole: false, flat: true });
  }

  function spawn() {
    const pool = KINDS.filter((k) => t >= k.from);
    let r = Math.random() * pool.reduce((s, k) => s + k.weight, 0), kind = pool[0];
    for (const k of pool) { if ((r -= k.weight) < 0) { kind = k; break; } }
    // Vitesse quand la planche arrivera sur le motif (elle augmente pendant l'approche)
    const v = Math.min(SPEED_MAX, speed + SPEED_GAIN * Math.max(0, nextX - BOARD_X) / speed);
    let end;
    if (kind.walk) {
      const len = Math.round(v * (1.4 + Math.random() * 1.2));
      add(kind, nextX, len);
      // Dessus du trottoir : seulement fissures et plaques fermées
      for (let x = nextX + 50 + Math.random() * 60; x < nextX + len - 50; x += 90 + Math.random() * 160) flat(x, kind.h);
      end = nextX + len;
    } else if (kind.pair) {
      // Double bloc : trop écartés pour rouler de l'un à l'autre, il faut sauter du premier au second (ou les deux d'un coup)
      const x2 = nextX + kind.w + 40 + v * 0.2 + Math.random() * 30;
      add(kind, nextX); add(kind, x2);
      end = x2 + kind.w;
    } else {
      add(kind, nextX);
      end = nextX + kind.w;
    }
    // Écart toujours franchissable : saut le plus long, temps de réagir, puis une part de hasard
    const minGap = v * (AIR_TIME + REACT) + 40;
    const gap = Math.max(minGap, v * (0.9 + Math.random() * 1.1));
    if (Math.random() < 0.6) flat(end + gap * (0.3 + Math.random() * 0.4), 0);  // chaussée : fissure ou plaque fermée
    nextX = end + gap;
    width = track.clientWidth;
  }

  // Décor de fond (bouche d'incendie, potelet) : très pâle, à mi-vitesse, aucun effet sur le jeu
  function spawnDecor() {
    const el = document.createElement("div");
    el.className = Math.random() < 0.4 ? "ws-game-hydrant" : "ws-game-post";
    decorLayer.appendChild(el);
    decor.push({ el, x: nextDecor, w: 10 });
    nextDecor += 400 + Math.random() * 500;
  }

  // La zone de contact de la planche chevauche-t-elle l'élément (marge `inset` retirée) ?
  const over = (o) => o.x + o.inset < BOARD_X + HIT_R && o.x + o.w - o.inset > BOARD_X + HIT_L;

  // Sol sous la planche : chaussée (0), trottoir, ou dessus d'un bloc ou d'un rail atteint d'assez haut
  function support(from) {
    let s = 0;
    for (const o of obstacles) if (o.land && over(o) && from >= o.h - LAND_TOL) s = Math.max(s, o.h);
    return s;
  }

  function step(dt) {
    t += dt;
    speed = Math.min(SPEED_MAX, SPEED_START + SPEED_GAIN * t);
    const dx = speed * dt;
    dist += dx;
    // Obstacles : défilent vers la gauche, nouveaux à droite, retirés une fois sortis ; décor à mi-vitesse (parallaxe)
    nextX -= dx; nextDecor -= dx * PARALLAX;
    for (const o of obstacles) o.x -= dx;
    for (const d of decor) d.x -= dx * PARALLAX;
    const gone = (o) => o.x + o.w < -10 && (o.el.remove(), true);
    if (obstacles.some((o) => o.x + o.w < -10)) obstacles = obstacles.filter((o) => !gone(o));
    if (decor.some((d) => d.x + d.w < -10)) decor = decor.filter((d) => !gone(d));
    if (nextX <= width + 20) spawn();
    if (!reduced.matches && nextDecor <= width + 20) spawnDecor();
    // Saut : un appui récent part du sol, ou d'un rebord quitté depuis moins de COYOTE
    const from = y;
    jolt = Math.max(0, jolt - dt);
    if (buffered > 0) {
      buffered -= dt;
      if (grounded || t - leftAt <= COYOTE) {
        vy = V0; grounded = false; leftAt = -1; holdT = 0; holdCut = false; buffered = 0;
      }
    }
    // En l'air : gravité réduite tant que l'appui dure (au plus HOLD_MAX, sans viser plus haut que le plafond)
    if (!grounded) {
      const hold = !holdCut && holding() && vy > 0 && holdT < HOLD_MAX && y + vy * vy / (2 * G) < JUMP_PEAK;
      if (hold) holdT += dt; else holdCut = true;  // relâché une fois : le saut ne se rallonge plus
      vy -= (hold ? G * HOLD_GRAV : G) * dt;
      y += vy * dt;
      if (y > JUMP_PEAK) { y = JUMP_PEAK; vy = Math.min(vy, 0); }
    }
    // Réception sur la chaussée, le trottoir ou le dessus d'un obstacle bas ; rebord quitté : chute (coyote time)
    const floor = support(Math.max(from, y));
    if (grounded) {
      if (floor < y) { grounded = false; vy = 0; leftAt = t; holdCut = true; }
      else y = floor;
    } else if (vy <= 0 && y <= floor) {
      y = floor; vy = 0; grounded = true;
    }
    // Collision : flanc plus haut que les roues (HIT_TOL px de tolérance) ; trou sous une roue posée sur la chaussée
    for (const o of obstacles) {
      if (o.flat || !over(o)) continue;
      if (o.hole) {
        const inHole = (c) => BOARD_X + c > o.x + o.inset && BOARD_X + c < o.x + o.w - o.inset;
        if (grounded && y === 0 && WHEELS.some(inHole)) { crash(true); return; }
      } else if (y < o.h - HIT_TOL) { crash(); return; }
    }
    // Cahot : une roue passe sur une plaque fermée ou une fissure (purement visuel)
    if (grounded) {
      for (const o of obstacles) {
        const mid = o.x + o.w / 2;
        if (o.flat && o.h === y && WHEELS.some((c) => BOARD_X + c > mid && BOARD_X + c <= mid + dx)) jolt = 0.06;
      }
    }
  }

  function place() {
    // Inclinaison comme l'ollie de la démo : -14° à l'appel, 0 au sommet, jusqu'à +8° à la réception ; cahot d'1 px
    const tilt = grounded ? 0 : (vy > 0 ? -14 * Math.min(vy / V0, 1) : Math.min(8, -6 * vy / V0));
    const dy = -y + (jolt > 0 && !reduced.matches ? 1 : 0);
    deck.style.transform = `translate(${BOARD_X + 64}px, ${dy.toFixed(1)}px) rotate(${tilt.toFixed(1)}deg)`;
    for (const o of obstacles) o.el.style.transform = `translateX(${o.x.toFixed(1)}px)`;
    for (const d of decor) d.el.style.transform = `translateX(${d.x.toFixed(1)}px)`;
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

  function crash(hole = false) {
    setState("over"); release();
    score = Math.floor(dist / PX_PER_M); durationMs = Math.round(t * 1000);
    place(); hud();
    deck.style.transition = "transform .3s ease-out";
    // Dans un trou, la planche s'enfonce ; sinon elle bascule comme avant
    deck.style.transform = hole ? `translate(${BOARD_X + 70}px, 5px) rotate(${reduced.matches ? 0 : 8}deg)`
      : `translate(${BOARD_X + 78}px, 0) rotate(${reduced.matches ? 0 : 24}deg)`;
    msg.textContent = `${hole ? "Dans le trou" : "Gamelle"} ! ${score} m`;
    // Le pseudo n'est demandé que si le score entre au classement (seuil fourni par Python)
    const top = data.enabled !== false && send && score > 0 && score > (data.threshold || 0);
    later(top ? askPseudo : demo, top ? 1400 : 2800);
  }

  function askPseudo() {
    setState("entry");
    msg.textContent = `${score} m`;
    rankEl.textContent = `Top ${data.top || 50} !`;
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

  // Appui : gardé BUFFER s (saut dès que la planche touche un sol) ; sa durée dose ensuite la hauteur
  function ollie() { buffered = BUFFER; }

  function stop() {
    cancelAnimationFrame(raf); raf = 0; clearTimers();
    document.removeEventListener("visibilitychange", onVisibility);
    window.removeEventListener("blur", release);
  }

  // Clavier : seulement quand la piste elle-même a le focus (jamais les touches d'un champ de l'app)
  track.addEventListener("keydown", (e) => {
    if (e.target !== track) return;
    const space = e.key === " " || e.code === "Space";
    if (state === "play") {
      if (space || e.key === "ArrowUp" || e.key === "Enter") {
        e.preventDefault();  // y compris l'auto-repeat : Espace maintenue ne fait pas défiler la page
        if (!e.repeat) { keys.add(e.code || e.key); ollie(); }  // auto-repeat ignoré : seul l'appui maintenu compte
      }
    } else if (state === "demo" || state === "paused") {
      if (space || e.key === "Enter") { e.preventDefault(); if (!e.repeat) (state === "paused" ? resume : start)(); }
    } else if (space || e.key === "ArrowUp") {
      e.preventDefault();  // pas de défilement de page pendant « Gamelle ! »
    }
  });
  // Touche relâchée : fin de l'appui (le saut ne monte plus)
  track.addEventListener("keyup", (e) => { keys.delete(e.code || e.key); });
  track.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || !e.isPrimary || entry.contains(e.target)) return;
    e.preventDefault(); track.focus({ preventScroll: true });
    if (state === "play") {
      pointer = e.pointerId;
      try { track.setPointerCapture(e.pointerId); } catch { /* pointeur déjà relâché */ }
      ollie();
    } else if (state === "demo") start(); else if (state === "paused") resume();
  });
  // Fin d'appui au pointeur : relâché, annulé (geste système) ou capture perdue
  const onPointerEnd = (e) => { if (e.pointerId === pointer) pointer = null; };
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) track.addEventListener(type, onPointerEnd);
  // Appui long au doigt : pas de menu contextuel (le champ pseudo garde le sien)
  track.addEventListener("contextmenu", (e) => { if (!entry.contains(e.target)) e.preventDefault(); });
  // Focus perdu en plein appui (Tab, clic ailleurs, autre fenêtre) : relâchement implicite
  track.addEventListener("blur", release);
  window.addEventListener("blur", release);
  // Champ pseudo : Entrée valide, Échap abandonne ; ses touches ne remontent pas jusqu'à la piste
  input.addEventListener("keydown", (e) => {
    e.stopPropagation();
    if (e.key === "Enter") { e.preventDefault(); submit(); }
    else if (e.key === "Escape") { e.preventDefault(); cancel(); }
  });
  input.addEventListener("keyup", (e) => e.stopPropagation());
  input.addEventListener("input", armIdle);
  okBtn.addEventListener("click", submit);
  // Onglet caché : pause (aucun calcul en arrière-plan)
  const onVisibility = () => {
    if (!track.isConnected) return stop();
    if (document.hidden) release();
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
    """Fin de partie au classement : valide le score venu du navigateur puis l'enregistre (avant le rerun)."""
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
        "top": records.MAX_RECORDS,
        "enabled": enabled,
        "flash": ss.get("ws_game_flash"),
    }
    _GAME(key=GAME_KEY, data=data, height=TRACK_HEIGHT, on_record_change=_on_record)
