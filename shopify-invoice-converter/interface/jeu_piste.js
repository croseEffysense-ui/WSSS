// Boucle de jeu de la piste du bandeau, chargée telle quelle par interface/jeu_piste.py (composant st.components.v2).
// Constantes de vitesse et d'échelle, barème des figures : alignés sur stockage/records.py (validation du score).
// Les invariants de jouabilité (saut, obstacles, niveaux, écarts, tricks) sont vérifiés par tests/configuration/test_records.py.
const PX_PER_M = 50, SPEED_START = 180, SPEED_GAIN = 4, SPEED_MAX = 440;
const JUMP_PEAK = 20, AIR_TIME = 0.58;                 // saut maximal (appui maintenu) : 20 px au-dessus du sol de départ, 0,58 s en l'air
const JUMP_MIN = 10, AIR_MIN = 0.38;                   // ollie court (appui bref) : 10 px, 0,38 s en l'air
const V0 = 4 * JUMP_MIN / AIR_MIN, G = 2 * V0 / AIR_MIN;
const HOLD_MAX = 0.2, HOLD_GRAV = 0.4;                 // appui pris en compte 0,2 s au plus ; gravité ×0,4 tant qu'il dure
const STEP = 1 / 120, BUFFER = 0.12, COYOTE = 0.08;    // pas fixe ; appui gardé avant la réception ; saut encore permis après un rebord
const BOARD_X = 48, HIT_L = 13, HIT_R = 43;            // planche pendant une partie ; zone de contact (roues)
const HIT_TOL = 3, LAND_TOL = 4, WHEELS = [15, 41];    // tolérance en hauteur ; réception sur un dessus ; centre des roues (trous)
const REACT = 0.3, PARALLAX = 0.5;                     // temps de réaction gardé après chaque motif ; vitesse relative du décor
const CEIL = 43;                                       // plafond absolu des roues : piste de 64 px − planche (19 px) − 2
const STEP_H = 10, LEDGE_H = 22, RISE_MAX = 12;        // niveaux : marche N1, plateforme N2 ; arête montante la plus haute
const KINDS = [                                        // h : hauteur à franchir (px) ; land : on peut se poser dessus ; inset : contact réduit
  { cls: "ws-hdr-curb", w: 38, h: 10, weight: 30, from: 0, land: true },
  { cls: "ws-game-walk", w: 0, h: 6, weight: 20, from: 4, land: true, walk: true },
  { cls: "ws-game-rail", w: 0, h: 9, weight: 20, from: 6, land: true, rail: true },
  { cls: "ws-game-cone", w: 14, h: 15, weight: 25, from: 8, inset: 3 },
  { cls: "ws-game-kicker", w: 48, h: 12, weight: 10, from: 10, land: true, ramp: true },
  { cls: "ws-game-hole", w: 26, h: 0, weight: 15, from: 12, inset: 4, hole: true },
  { cls: "ws-game-bench", w: 64, h: 16, weight: 12, from: 16, land: true },
  { cls: "ws-game-ledge", w: 0, h: 22, weight: 14, from: 20, land: true, ledge: true },
  { cls: "ws-hdr-curb", w: 38, h: 10, weight: 10, from: 25, land: true, pair: true },
];
// Figures : un trick par saut, choisi par la flèche pressée en l'air (saut encore tenu = grand trick)
const TRICKS = [                                       // turn : durée de la rotation (s) ; rx / ry : rotation du deck (°)
  { name: "Shove-it", dir: -1, big: false, turn: 0.26, pts: 2, rx: 0, ry: 180 },
  { name: "Kickflip", dir: 1, big: false, turn: 0.3, pts: 3, rx: 360, ry: 0 },
  { name: "Shove 360", dir: -1, big: true, turn: 0.42, pts: 5, rx: 0, ry: 360 },
  { name: "Flip 360", dir: 1, big: true, turn: 0.46, pts: 8, rx: 360, ry: 360 },
];
const TRICK_EARLY = 0.1, FLAT_TOL = 0.15;              // flèche prise jusqu'à 0,1 s avant le décollage ; réception propre à 15 % près
const MANUAL_PTS = 2, NOSE_PTS = 3, MANUAL_MIN = 0.3;  // pts/s ; durée minimale pour compter
const MANUAL_MAX = 1.5, JOLT_COST = 0.25, SWITCH_COST = 0.35;  // jauge d'équilibre : pleine en 1,5 s ; cahot ; manual ↔ nose
const GRIND_PTS = 0.02, GRIND_EXIT = 2, GRIND_MIN = 0.25, RAIL_MIN = 120;  // pts/px ; sortie sautée ; rail le plus court (px)
const HIGH_AT = 6, BONUS_HIGH = 1.5, LINE_AT = 20, BONUS_LINE = 2;        // bonus de hauteur (px au-dessus de la chaussée)
const COMBO_STEP = 0.5, COMBO_MAX = 4, ROLL_GRACE = 0.25;  // +×0,5 par maillon ; plafond ; sol à vide toléré avant encaissement

// Temps en l'air le plus long d'un saut parti de `h` px au-dessus de la chaussée (sommet h + JUMP_PEAK, plafonné)
const airFrom = (h) => AIR_TIME - Math.sqrt(2 * JUMP_PEAK / G) + Math.sqrt(2 * Math.min(h + JUMP_PEAK, CEIL) / G);
// Multiplicateur de combo après n maillons
const mult = (n) => Math.min(COMBO_MAX, 1 + COMBO_STEP * (n - 1));
const bonus = (h) => (h >= LINE_AT ? BONUS_LINE : h >= HIGH_AT ? BONUS_HIGH : 1);
const fmt = (x) => String(Math.round(x * 10) / 10).replace(".", ",");

function createGame(track) {
  const $ = (s) => track.querySelector(s);
  const deck = $(".ws-hdr-deck"), spin = $(".ws-hdr-spin"), layer = $(".ws-game-obstacles"), msg = $(".ws-game-msg");
  const hint = $(".ws-game-hint"), scoreEl = $(".ws-game-score"), entry = $(".ws-game-entry");
  const input = entry.querySelector("input"), okBtn = entry.querySelector("button");
  const decorLayer = $(".ws-game-decor"), rankEl = $(".ws-game-rank");
  const trickEl = $(".ws-game-trick"), comboEl = $(".ws-game-combo"), gauge = $(".ws-game-gauge");
  const gaugeFill = gauge.firstElementChild;
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  let data = {}, send = null, state = "demo", raf = 0, last = 0, acc = 0, timers = [], idle = 0;
  let t = 0, dist = 0, speed = SPEED_START, y = 0, vy = 0, buffered = 0, obstacles = [], nextX = 0, width = 0;
  let grounded = true, leftAt = -1, holdT = 0, holdCut = true, jolt = 0, decor = [], nextDecor = 0, pointer = null;
  let score = 0, distM = 0, durationMs = 0, lastFlash = null, flashText = "", flashUntil = 0, hudText = "";
  // Figures : sol de départ du saut, support sous la planche, manual (1 = roues avant levées, -1 = nose), trick en cours
  let base = 0, under = null, lean = 0, manualT = 0, manualPot = 0, balance = 0, trick = null, armed = null, locked = false;
  let rail = null, grindT = 0, grindPx = 0, pot = 0, links = 0, rollT = -1, figures = 0;
  let labelText = "", labelUntil = 0, shown = { trick: "", combo: "" };
  const keys = new Set();  // touches de saut tenues (appui maintenu)
  const dirs = [];         // flèches tenues (clavier ou doigt) : { src, dir }, la dernière pressée l'emporte

  const later = (fn, ms) => timers.push(setTimeout(fn, ms));
  const clearTimers = () => { timers.forEach(clearTimeout); timers = []; clearTimeout(idle); };
  const best = () => (data.best && data.best.score) || 0;
  const setState = (s) => { state = s; track.dataset.state = s; };
  // Appui en cours (clavier ou pointeur) : dose la hauteur du saut
  const holding = () => keys.size > 0 || pointer !== null;
  const heldDir = () => (dirs.length ? dirs[dirs.length - 1].dir : 0);
  const release = () => { keys.clear(); pointer = null; dirs.length = 0; };
  const drop = (src) => { for (let i = dirs.length - 1; i >= 0; i--) if (dirs[i].src === src) dirs.splice(i, 1); };

  function hud() {
    let text;
    if (state === "play" || state === "paused" || state === "over") {
      const total = Math.floor(dist / PX_PER_M) + figures;
      // Rappels en début de partie
      const lead = state !== "play" ? "" : t < 3 ? "maintenir = plus haut · " : t < 7 ? "← → : figures · " : "";
      text = `${lead}${total} pts · record ${Math.max(total, best())}`;
    } else if (flashText && performance.now() < flashUntil) {
      text = flashText;
    } else {
      text = data.best ? `record ${data.best.score} pts · ${data.best.pseudo}` : "";
    }
    if (text !== hudText) { hudText = text; scoreEl.textContent = text; }  // textContent : pseudo jamais interprété
    hint.textContent = state === "demo" && !reduced.matches ? (text ? "Cliquer pour jouer · " : "Cliquer pour jouer") : "";
  }

  // Remise à plat de la planche et des figures (début de partie, démo)
  function resetBoard() {
    base = 0; under = null; lean = 0; manualT = 0; manualPot = 0; balance = 0; trick = null; armed = null; locked = false;
    rail = null; grindT = 0; grindPx = 0; pot = 0; links = 0; rollT = -1; figures = 0; labelText = ""; labelUntil = 0;
    deck.style.transition = ""; deck.style.transform = ""; deck.style.transformOrigin = ""; deck.classList.remove("ws-grind");
    spin.style.transform = ""; gauge.hidden = true;
    trickEl.textContent = comboEl.textContent = ""; shown = { trick: "", combo: "" };
  }

  function demo() {
    clearTimers();
    entry.hidden = true;
    layer.replaceChildren(); obstacles = [];
    decorLayer.replaceChildren(); decor = [];
    resetBoard();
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
    resetBoard();
    width = track.clientWidth; nextX = Math.min(width, BOARD_X + 380);  // premier obstacle sans attendre
    nextDecor = Math.random() * 200;
    msg.textContent = "";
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

  // Élément de piste (obstacle, trottoir, trou) ; `w` donné pour les éléments de longueur variable, `at` : niveau du pied
  function add(kind, x, w = kind.w, at = 0) {
    const el = document.createElement("div");
    el.className = kind.cls;
    if (!kind.w) el.style.width = `${w}px`;
    if (at) el.style.bottom = `${2 + at}px`;
    layer.appendChild(el);
    obstacles.push({ el, x, w, h: at + kind.h, land: !!kind.land, inset: kind.inset || 0, hole: !!kind.hole,
                     flat: false, rail: !!kind.rail, ramp: !!kind.ramp });
  }

  // Marche ou plateforme pleine (hauteur h depuis la chaussée) ; `down` : marche de descente, sans arête à sauter
  function block(x, w, h, down = false) {
    const el = document.createElement("div");
    el.className = down ? "ws-game-ledge ws-down" : "ws-game-ledge";
    el.style.width = `${w}px`; el.style.height = `${h}px`;
    layer.appendChild(el);
    obstacles.push({ el, x, w, h, land: true, inset: 0, hole: false, flat: false, rail: false, ramp: false });
  }

  // Fissure ou plaque fermée, sur la chaussée (h = 0) ou sur un dessus : un cahot, jamais un danger
  function flat(x, h) {
    const lid = Math.random() < 0.4, el = document.createElement("div");
    const w = lid ? 22 : 10 + Math.round(Math.random() * 18);
    el.className = lid ? "ws-game-lid" : "ws-game-crack";
    el.style.width = `${w}px`;
    if (h) el.style.bottom = `${lid ? h + 1 : h - 2}px`;
    layer.appendChild(el);
    obstacles.push({ el, x, w, h, land: false, inset: 0, hole: false, flat: true, rail: false, ramp: false });
  }

  function spawn() {
    const pool = KINDS.filter((k) => t >= k.from);
    let r = Math.random() * pool.reduce((s, k) => s + k.weight, 0), kind = pool[0];
    for (const k of pool) { if ((r -= k.weight) < 0) { kind = k; break; } }
    // Vitesse quand la planche arrivera sur le motif (elle augmente pendant l'approche)
    const v = Math.min(SPEED_MAX, speed + SPEED_GAIN * Math.max(0, nextX - BOARD_X) / speed);
    // Place pour se poser (saut le plus long) puis réagir, comme entre deux motifs
    const room = v * (AIR_TIME + REACT) + 40;
    let end, endH = kind.h;
    if (kind.walk) {
      const len = Math.round(v * (1.4 + Math.random() * 1.2));
      add(kind, nextX, len);
      // Dessus du trottoir : seulement fissures et plaques fermées
      for (let x = nextX + 50 + Math.random() * 60; x < nextX + len - 50; x += 90 + Math.random() * 160) flat(x, kind.h);
      end = nextX + len;
    } else if (kind.rail) {
      // Rail de longueur variable : on s'y pose d'un ollie, on glisse, on en sort en sautant (ou en bout de rail)
      const len = Math.max(RAIL_MIN, Math.round(v * (0.35 + Math.random() * 0.5)));
      add(kind, nextX, len);
      end = nextX + len;
    } else if (kind.ledge) {
      // Ligne haute : marche N1, plateforme N2 (arête de RISE_MAX px au plus depuis la marche), parfois un rail dessus,
      // puis marche de descente. Chaque marche laisse la place de se poser puis de réagir.
      const up = Math.round(room + Math.random() * v * 0.4), x2 = nextX + up;
      const withRail = Math.random() < 0.6;
      const len = withRail ? Math.max(RAIL_MIN, Math.round(v * (0.4 + Math.random() * 0.4))) : 0;
      const top = Math.round(withRail ? room + len + v * (0.4 + Math.random() * 0.3) : v * (1.2 + Math.random() * 1.0));
      block(nextX, up, STEP_H); block(x2, top, LEDGE_H);
      const down = Math.round(v * 0.3) + 30;
      block(x2 + top, down, STEP_H, true);
      if (withRail) add(KINDS.find((k) => k.rail), x2 + room, len, LEDGE_H);
      else for (let x = x2 + 60 + Math.random() * 60; x < x2 + top - 50; x += 120 + Math.random() * 160) flat(x, LEDGE_H);
      end = x2 + top + down;
      endH = withRail ? LEDGE_H + KINDS.find((k) => k.rail).h : LEDGE_H;  // on peut quitter le motif d'aussi haut
    } else if (kind.pair) {
      // Double bloc : trop écartés pour rouler de l'un à l'autre, il faut sauter du premier au second (ou les deux d'un coup)
      const x2 = nextX + kind.w + 40 + v * 0.2 + Math.random() * 30;
      add(kind, nextX); add(kind, x2);
      end = x2 + kind.w;
    } else {
      add(kind, nextX);
      end = nextX + kind.w;
    }
    // Écart toujours franchissable : saut le plus long depuis le plus haut point du motif, temps de réagir, puis du hasard
    const minGap = v * (airFrom(endH) + REACT) + 40;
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
  // Hauteur du tremplin sous le milieu de la planche (null hors de la pente)
  const rampAt = (o) => {
    const c = BOARD_X + (HIT_L + HIT_R) / 2 - o.x;
    return c < 0 || c > o.w ? null : o.h * c / o.w;
  };

  // Sol sous la planche : chaussée (0), trottoir, marche, tremplin, ou dessus d'un bloc ou d'un rail atteint d'assez haut.
  // `under` retient l'élément qui porte la planche (null : la chaussée).
  function support(from) {
    let s = 0;
    under = null;
    for (const o of obstacles) {
      if (!o.land || !over(o)) continue;
      const h = o.ramp ? rampAt(o) : o.h;
      if (h !== null && from >= h - LAND_TOL && h > s) { s = h; under = o; }
    }
    return s;
  }

  // Figure réussie : sa valeur (bonus de hauteur compris) va dans le pot du combo, un maillon de plus
  function addFig(value, name) {
    pot += value; links += 1;
    label(`${name} +${Math.max(1, Math.round(value))}`);
  }
  function label(text) { labelText = text; labelUntil = t + 0.9; }
  // Sol à vide : le pot est encaissé, multiplié par le nombre de maillons ; la jauge d'équilibre se vide
  function bank() {
    if (links > 0) {
      const gain = Math.floor(pot * mult(links));
      figures += gain;
      if (links > 1 && gain > 0) label(`Combo ×${fmt(mult(links))} +${gain}`);
    }
    pot = 0; links = 0; balance = 0;
  }

  function startManual(d) { lean = d; manualT = 0; manualPot = 0; }
  // Fin du manual : compté s'il a tenu MANUAL_MIN ; le sol à vide repart alors de zéro
  function endManual() {
    if (lean && manualT >= MANUAL_MIN) {
      addFig(manualPot, lean > 0 ? "Manual" : "Nose manual");
      if (grounded) rollT = 0;
    }
    lean = 0; manualT = 0; manualPot = 0;
  }
  // Fin du grind : points au fil de la distance, bonus si l'on en sort en sautant après GRIND_MIN
  function endGrind(jumped) {
    if (!rail) return;
    const b = bonus(rail.h);
    let value = grindPx * GRIND_PTS * b;
    if (jumped && grindT >= GRIND_MIN) value += GRIND_EXIT * b;
    addFig(value, jumped ? "Grind sauté" : "Grind");
    rail = null; grindT = 0; grindPx = 0;
  }

  // Flèche pressée : en l'air avant le sommet = trick ; au sol = gardée TRICK_EARLY s pour le saut qui suit (manual sinon)
  function press(dir) {
    if (!grounded && !trick && vy > 0) startTrick(dir);
    else if (grounded) armed = { dir, at: t };
  }
  // Un trick par saut ; grand trick si le saut est encore tenu (il faut alors tenir pour rester en l'air)
  function startTrick(dir) {
    const big = holding();
    trick = { k: TRICKS.find((k) => k.dir === dir && k.big === big), p: 0 };
  }

  // Décollage (sol, rebord en coyote time, rail, tremplin) : le manual ou le grind en cours se termine
  function takeoff() {
    const launch = under && under.ramp ? speed * under.h / under.w : 0;  // tremplin : la pente lance plus haut
    endManual(); endGrind(true);
    vy = V0 + launch; grounded = false; leftAt = -1; holdT = 0; holdCut = false; buffered = 0; base = y; under = null;
    rollT = -1;
    if (armed && t - armed.at <= TRICK_EARLY) startTrick(armed.dir);
    armed = null;
  }

  // Réception : trick inachevé = chute (partout) ; sur un rail = grind ; flèche tenue = manual ; sinon on roule
  function land() {
    if (trick) {
      if (trick.p < 1 - FLAT_TOL) { crash("trick"); return false; }
      addFig(trick.k.pts * bonus(Math.max(base, y)), trick.k.name);
      trick = null; balance = 0;  // trick réussi : jauge d'équilibre vidée
    }
    if (under && under.rail) { rail = under; grindT = 0; grindPx = 0; }
    else if (heldDir()) startManual(heldDir());
    rollT = 0;
    return true;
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
      if (grounded || t - leftAt <= COYOTE) takeoff();
    }
    // En l'air : gravité réduite tant que l'appui dure (au plus HOLD_MAX, sans viser plus de JUMP_PEAK au-dessus du départ)
    if (!grounded) {
      const hold = !holdCut && holding() && vy > 0 && holdT < HOLD_MAX && y - base + vy * vy / (2 * G) < JUMP_PEAK;
      if (hold) holdT += dt; else holdCut = true;  // relâché une fois : le saut ne se rallonge plus
      vy -= (hold ? G * HOLD_GRAV : G) * dt;
      y += vy * dt;
      const top = Math.min(base + JUMP_PEAK, CEIL);
      if (y > top) { y = top; vy = Math.min(vy, 0); }
      if (trick) trick.p = Math.min(1, trick.p + dt / trick.k.turn);
    }
    // Réception sur la chaussée ou un dessus ; rebord quitté : chute (coyote time), lancée vers le haut au bout d'un tremplin
    const prev = under;
    const floor = support(Math.max(from, y));
    if (grounded) {
      if (floor < y) {
        endManual(); endGrind(false);
        grounded = false; vy = prev && prev.ramp ? speed * prev.h / prev.w : 0; base = y; leftAt = t; holdCut = true;
      } else y = floor;
    } else if (vy <= 0 && y <= floor) {
      y = floor; vy = 0; grounded = true;
      if (!land()) return;
    }
    // Collision : flanc plus haut que les roues (HIT_TOL px de tolérance) ; trou sous une roue posée sur la chaussée
    for (const o of obstacles) {
      if (o.flat || o.ramp || !over(o)) continue;
      if (o.hole) {
        const inHole = (c) => BOARD_X + c > o.x + o.inset && BOARD_X + c < o.x + o.w - o.inset;
        if (grounded && y === 0 && WHEELS.some(inHole)) { crash("hole"); return; }
      } else if (y < o.h - HIT_TOL) { crash(); return; }
    }
    // Cahot : une roue passe sur une plaque fermée ou une fissure (visuel ; déséquilibre en manual)
    if (grounded) {
      for (const o of obstacles) {
        const mid = o.x + o.w / 2;
        if (o.flat && o.h === y && WHEELS.some((c) => BOARD_X + c > mid && BOARD_X + c <= mid + dx)) {
          jolt = 0.06;
          if (lean) balance += JOLT_COST;
        }
      }
      ground(dt, dx);
    }
  }

  // Au sol : grind, manual et jauge d'équilibre, encaissement du combo après ROLL_GRACE à vide
  function ground(dt, dx) {
    if (rail) { grindT += dt; grindPx += dx; return; }  // sur un rail, les flèches sont sans effet
    const d = heldDir();
    if (!d) locked = false;  // après un déséquilibre, il faut relâcher la flèche pour repartir en manual
    if (!lean && d && !locked) startManual(d);
    else if (lean && !d) endManual();
    else if (lean && d !== lean) { lean = d; balance += SWITCH_COST; }  // bascule manual ↔ nose sans sauter
    if (lean) {
      manualT += dt; balance += dt / MANUAL_MAX;
      manualPot += (lean > 0 ? MANUAL_PTS : NOSE_PTS) * bonus(y) * dt;
      // Jauge pleine : la planche retombe, le combo est perdu (pas de chute)
      if (balance >= 1) {
        lean = 0; manualT = 0; manualPot = 0; pot = 0; links = 0; balance = 0; locked = true; label("Déséquilibre !");
      }
    } else if (rollT >= 0 && (rollT += dt) >= ROLL_GRACE) {
      bank(); rollT = -1;
    }
  }

  function place() {
    // Inclinaison comme l'ollie de la démo : -14° à l'appel, 0 au sommet, jusqu'à +8° à la réception ; cahot d'1 px.
    // Manual : bascule de 9° autour de la roue arrière (nose : roue avant)
    const tilt = grounded ? -9 * lean : (vy > 0 ? -14 * Math.min(vy / V0, 1) : Math.min(8, -6 * vy / V0));
    const dy = -y + (jolt > 0 && !reduced.matches ? 1 : 0);
    deck.style.transformOrigin = grounded && lean ? `${lean > 0 ? WHEELS[0] : WHEELS[1]}px 100%` : "";
    deck.style.transform = `translate(${BOARD_X + 64}px, ${dy.toFixed(1)}px) rotate(${tilt.toFixed(1)}deg)`;
    // Trick : rotation du deck selon sa progression (aucune sous reduced-motion : seuls le nom et les points s'affichent)
    spin.style.transform = trick && !reduced.matches
      ? `rotateX(${(trick.k.rx * trick.p).toFixed(0)}deg) rotateY(${(trick.k.ry * trick.p).toFixed(0)}deg)` : "";
    deck.classList.toggle("ws-grind", !!rail);
    gauge.hidden = !lean;
    if (lean) {
      gauge.style.transform = `translate(${BOARD_X + 15}px, ${(-y - 26).toFixed(1)}px)`;
      gaugeFill.style.transform = `scaleX(${Math.min(1, balance).toFixed(3)})`;
    }
    for (const o of obstacles) o.el.style.transform = `translateX(${o.x.toFixed(1)}px)`;
    for (const d of decor) d.el.style.transform = `translateX(${d.x.toFixed(1)}px)`;
    // Nom du dernier trick et combo en cours (dès 2 maillons), en haut à gauche (zone déjà franchie par la planche)
    const tr = t < labelUntil ? labelText : "", co = links > 1 ? `×${fmt(mult(links))} · ${Math.floor(pot)}` : "";
    if (tr !== shown.trick) { shown.trick = tr; trickEl.textContent = tr; }
    if (co !== shown.combo) { shown.combo = co; comboEl.textContent = co; }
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

  // Fin de partie : flanc ("hit"), trou ("hole") ou pose ratée ("trick") ; le combo en cours est perdu
  function crash(why = "hit") {
    setState("over"); release();
    distM = Math.floor(dist / PX_PER_M); score = distM + figures; durationMs = Math.round(t * 1000);
    trick = null; lean = 0; rail = null; pot = 0; links = 0;
    place(); hud();
    deck.style.transition = "transform .3s ease-out";
    // Dans un trou, la planche s'enfonce ; sinon elle bascule comme avant
    deck.style.transform = why === "hole" ? `translate(${BOARD_X + 70}px, ${5 - y}px) rotate(${reduced.matches ? 0 : 8}deg)`
      : `translate(${BOARD_X + 78}px, ${-y}px) rotate(${reduced.matches ? 0 : 24}deg)`;
    msg.textContent = `${why === "hole" ? "Dans le trou" : why === "trick" ? "Pose ratée" : "Gamelle"} ! ${score} pts`;
    // Le pseudo n'est demandé que si le score entre au classement (seuil fourni par Python)
    const top = data.enabled !== false && send && score > 0 && score > (data.threshold || 0);
    later(top ? askPseudo : demo, top ? 1400 : 2800);
  }

  function askPseudo() {
    setState("entry");
    msg.textContent = `${score} pts`;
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
    send("record", { score, distance: distM, figures, duration_ms: durationMs, pseudo: input.value.slice(0, 20) });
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
    const arrow = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
    if (state === "play") {
      if (space || e.key === "ArrowUp" || e.key === "Enter") {
        e.preventDefault();  // y compris l'auto-repeat : Espace maintenue ne fait pas défiler la page
        if (!e.repeat) { keys.add(e.code || e.key); ollie(); }  // auto-repeat ignoré : seul l'appui maintenu compte
      } else if (arrow) {
        e.preventDefault();  // pas de défilement horizontal
        if (!e.repeat) { drop(e.code || e.key); dirs.push({ src: e.code || e.key, dir: arrow }); press(arrow); }
      } else if (e.key === "ArrowDown") {
        e.preventDefault();  // inutilisée, mais la page ne défile pas sous la planche
      }
    } else if (state === "demo" || state === "paused") {
      if (space || e.key === "Enter") { e.preventDefault(); if (!e.repeat) (state === "paused" ? resume : start)(); }
      else if ((arrow || e.key === "ArrowUp" || e.key === "ArrowDown") && state === "paused") e.preventDefault();
    } else if (space || e.key === "ArrowUp" || e.key === "ArrowDown" || arrow) {
      e.preventDefault();  // pas de défilement de page pendant « Gamelle ! »
    }
  });
  // Touche relâchée : fin de l'appui (le saut ne monte plus, le manual s'arrête)
  track.addEventListener("keyup", (e) => { keys.delete(e.code || e.key); drop(e.code || e.key); });
  // Doigt ou stylet pendant une partie : tiers gauche = ←, tiers droit = →, milieu = saut (deux doigts au plus).
  // La souris saute sur toute la piste, comme avant.
  const sideOf = (e) => {
    const r = track.getBoundingClientRect(), x = (e.clientX - r.left) / r.width;
    return x < 0.3 ? -1 : x > 0.7 ? 1 : 0;
  };
  track.addEventListener("pointerdown", (e) => {
    const touch = e.pointerType === "touch" || e.pointerType === "pen";
    if (e.button !== 0 || entry.contains(e.target) || (!e.isPrimary && !(touch && state === "play"))) return;
    e.preventDefault(); track.focus({ preventScroll: true });
    if (state === "play") {
      const side = touch ? sideOf(e) : 0;
      if (side ? dirs.length >= 2 : pointer !== null) return;
      try { track.setPointerCapture(e.pointerId); } catch { /* pointeur déjà relâché */ }
      if (side) { dirs.push({ src: e.pointerId, dir: side }); press(side); }
      else { pointer = e.pointerId; ollie(); }
    } else if (state === "demo") start(); else if (state === "paused") resume();
  });
  // Fin d'appui au pointeur : relâché, annulé (geste système) ou capture perdue
  const onPointerEnd = (e) => { if (e.pointerId === pointer) pointer = null; drop(e.pointerId); };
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
