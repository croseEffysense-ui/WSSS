"""Records du mini-jeu du bandeau : classement, validation du score et du pseudo, onglet « scores » du Sheet."""

import math
import random
import re
from pathlib import Path

import pytest

from aides import FakeGateway, _local, _strip
from stockage import records


def _r(pseudo, score, date="2026-12-01 10:00"):
    return {"pseudo": pseudo, "score": score, "date": date}


# ----------------------------- Classement -----------------------------
def test_rank_best_first_and_older_wins_ties():
    board = records.rank([_r("B", 50, "2026-12-02 10:00"), _r("A", 80), _r("C", 50, "2026-12-01 09:00")])
    assert [r["pseudo"] for r in board] == ["A", "C", "B"]


def test_top_keeps_max_records_and_one_line_per_pseudo():
    n = records.MAX_RECORDS
    many = [_r(f"Joueur {i}", 10 * i) for i in range(1, n + 5)] + [_r(f"joueur {n + 4}", 5), _r(f"JOUEUR {n + 4}", 9999)]
    board = records.top(many)
    assert records.MAX_RECORDS == 50 and len(board) == n
    assert board[0] == _r(f"JOUEUR {n + 4}", 9999)  # meilleur score du pseudo, casse ignorée
    assert sum(r["pseudo"].casefold() == f"joueur {n + 4}" for r in board) == 1


def test_add_score_replaces_only_if_better_and_drops_the_one_past_the_end():
    n = records.MAX_RECORDS
    board = [_r(f"P{i}", 100 - i) for i in range(n)]  # 100 … 51
    assert records.threshold(board) == 101 - n
    assert not records.qualifies(board, 101 - n) and records.qualifies(board, 102 - n)
    after = records.add_score(board, "Nouveau", 95, "2026-12-01 12:00")
    assert len(after) == n and f"P{n - 1}" not in [r["pseudo"] for r in after]
    assert records.add_score(after, "P0", 50, "x") == after  # moins bien que son record : rien ne change
    assert records.add_score(after, "p0", 120, "x")[0] == _r("p0", 120, "x")


def test_threshold_zero_while_room_and_hand_edited_rows_tolerated():
    rows = [{"pseudo": " Tony   Hawk ", "score": "42"}, {"pseudo": "", "score": "10"}, {"pseudo": "X", "score": "abc"},
            {"pseudo": "Y", "score": "12,0"}, "pas un dict"]
    board = records.top(rows)
    assert [(r["pseudo"], r["score"]) for r in board] == [("Tony Hawk", 42), ("Y", 12)]
    assert records.threshold(board) == 0 and records.qualifies(board, 1) and not records.qualifies(board, 0)


# ----------------------------- Validation -----------------------------
@pytest.mark.parametrize("raw, expected", [
    ("  Tony   Hawk  ", "Tony Hawk"),
    ("=SOMME(A1:A9)", "SOMME A1 A9"),  # jamais de formule dans le Sheet
    ("@+-Aurélien!", "Aurélien!"),
    ("<script>x</script>", "script x script"),
    ("Ａｂｃ​\n\tdef", "Abc def"),  # pleine chasse normalisée, caractères invisibles retirés
    ("x" * 40, "x" * 20),
    (None, ""), (123, ""), ("   ", ""),
])
def test_clean_pseudo(raw, expected):
    assert records.clean_pseudo(raw) == expected


def test_random_skater_is_a_valid_pseudo():
    assert all(records.clean_pseudo(n) == n and len(n) <= records.PSEUDO_MAX for n in records.SKATERS)
    assert records.random_skater() in records.SKATERS


def test_validate_score_accepts_plausible_runs():
    assert records.validate_score(40, 10_000) == (40, "")  # 10 s : 40 m possibles au plus (sans marge)
    assert records.validate_score(40, 10_000, 40, 0) == (40, "")
    assert records.validate_score(23, 10_000.0)[0] == 23
    assert records.validate_score(23.0, 10_000)[0] == 23


@pytest.mark.parametrize("score, duration", [
    (0, 5000), (-3, 5000), (records.SCORE_MAX + 1, 10**9), (12.5, 5000), ("12", 5000), (True, 5000), (None, 5000),
    (10, 0), (10, -1), (10, "5000"), (10, records.DURATION_MAX_MS + 1), (float("nan"), 5000), (10, float("nan")),
    (500, 10_000),  # 500 m en 10 s : impossible
])
def test_validate_score_rejects(score, duration):
    value, why = records.validate_score(score, duration)
    assert value is None and why


def test_max_plausible_score_follows_speed_curve():
    # 10 s : 180·10 + 4·10²/2 = 2000 px = 40 m, +10 % et +5 de marge
    assert records.max_plausible_score(10_000) == int(40 * 1.1) + 5
    # Au-delà du plafond de vitesse (65 s), croissance linéaire à 440 px/s
    a, b = records.max_plausible_score(120_000), records.max_plausible_score(130_000)
    assert b - a == pytest.approx(440 * 10 / 50 * 1.1, abs=1)


# ----------------------------- Physique du jeu (constantes relues dans le JavaScript) -----------------------------
_GAME_DIR = Path(records.__file__).resolve().parents[1] / "interface"
_JS_SRC = (_GAME_DIR / "jeu_piste.js").read_text(encoding="utf-8")
_SRC = (_GAME_DIR / "jeu_piste.py").read_text(encoding="utf-8") + _JS_SRC  # TRACK_HEIGHT est côté Python


def _js(name):
    """Valeur d'une constante nommée du jeu (`NAME = 12`, `NAME = 0.4` ou `NAME = 1 / 120`)."""
    m = re.search(rf"\b{name} = ([0-9.]+(?: / [0-9.]+)?)", _SRC)
    assert m, f"constante {name} introuvable dans jeu_piste.js / jeu_piste.py"
    num, _, den = m.group(1).partition(" / ")
    return float(num) / float(den or 1)


_KINDS = [
    {"cls": m[1], "w": int(m[2]), "h": int(m[3]), "from": int(m[4]), "land": "land: true" in m[5],
     "hole": "hole: true" in m[5], "walk": "walk: true" in m[5], "rail": "rail: true" in m[5],
     "ramp": "ramp: true" in m[5], "ledge": "ledge: true" in m[5], "pair": "pair: true" in m[5],
     "inset": int(re.search(r"inset: (\d+)", m[5])[1]) if "inset:" in m[5] else 0}
    for m in re.finditer(r'\{ cls: "([\w-]+)", w: (\d+), h: (\d+), weight: \d+, from: (\d+)([^}]*)\}', _JS_SRC)
]
_TRICKS = [
    {"name": m[1], "dir": int(m[2]), "big": m[3] == "true", "turn": float(m[4]), "pts": int(m[5])}
    for m in re.finditer(r'\{ name: "([^"]+)", dir: (-?1), big: (true|false), turn: ([0-9.]+), pts: (\d+)', _JS_SRC)
]
STEP, V0 = _js("STEP"), 4 * _js("JUMP_MIN") / _js("AIR_MIN")
G = 2 * V0 / _js("AIR_MIN")
CEIL, PEAK = _js("CEIL"), _js("JUMP_PEAK")
DECK = 19  # hauteur visible de la planche (haut du deck au-dessus des roues), tricks compris


def _jump(hold, base=0.0, ground=None, v0=None):
    """Saut depuis `base` jusqu'à retomber à `ground` (par défaut `base`), appui tenu `hold` s, vitesse initiale `v0`
    (V0, plus l'élan d'un tremplin) : même intégration que step() en JS. Liste des (t, y) en l'air."""
    ground = base if ground is None else ground
    y, vy, t, hold_t, cut, out = base, V0 if v0 is None else v0, 0.0, 0.0, False, []
    while True:
        on = (not cut and t < hold and vy > 0 and hold_t < _js("HOLD_MAX")
              and y - base + vy * vy / (2 * G) < PEAK)
        if on:
            hold_t += STEP
        else:
            cut = True
        t += STEP
        vy -= (G * _js("HOLD_GRAV") if on else G) * STEP
        y += vy * STEP
        top = min(base + PEAK, CEIL)
        if y > top:
            y, vy = top, min(vy, 0)
        if vy <= 0 and y <= ground:
            return out
        out.append((t, y))


def _peak(traj):
    return max(y for _, y in traj)


def _air(traj):
    return traj[-1][0] + STEP


def _window(traj, height):
    """Durée pendant laquelle les roues sont au-dessus de `height`."""
    above = [t for t, y in traj if y >= height]
    return above[-1] - above[0] + STEP if above else 0.0


def _air_from(h):
    """airFrom(h) du JS : temps en l'air le plus long d'un saut parti de h px."""
    return _js("AIR_TIME") - math.sqrt(2 * PEAK / G) + math.sqrt(2 * min(h + PEAK, CEIL) / G)


def test_js_constants_match_records():
    # La validation du score suppose exactement la courbe de vitesse et le barème du jeu
    for name in ("PX_PER_M", "SPEED_START", "SPEED_GAIN", "SPEED_MAX", "FLAT_TOL", "MANUAL_PTS", "NOSE_PTS",
                 "GRIND_PTS", "GRIND_EXIT", "GRIND_MIN", "BONUS_HIGH", "BONUS_LINE", "COMBO_MAX"):
        assert _js(name) == getattr(records, name), name
    assert {k["name"]: (k["pts"], k["turn"]) for k in _TRICKS} == records.TRICKS
    assert {k["cls"] for k in _KINDS} >= {"ws-hdr-curb", "ws-game-walk", "ws-game-rail", "ws-game-cone", "ws-game-hole",
                                          "ws-game-kicker", "ws-game-bench", "ws-game-ledge"}


def test_tricks_cover_every_arrow_and_hold():
    # Une flèche (← ou →) × saut tenu ou non : exactement un trick ; les grands rapportent plus et tournent plus longtemps
    assert sorted((k["dir"], k["big"]) for k in _TRICKS) == [(-1, False), (-1, True), (1, False), (1, True)]
    for d in (-1, 1):
        small, big = (next(k for k in _TRICKS if k["dir"] == d and k["big"] == b) for b in (False, True))
        assert big["pts"] > small["pts"] and big["turn"] > small["turn"]


def test_tricks_can_be_landed_cleanly():
    # Rotation à finir à FLAT_TOL près avant de retomber sur la chaussée, avec 0,05 s de marge :
    # petit trick lancé 0,05 s après un ollie court ; grand trick lancé 0,1 s après le décollage, saut tenu
    need = lambda k: k["turn"] * (1 - _js("FLAT_TOL")) + 0.05  # noqa: E731
    for k in _TRICKS:
        if k["big"]:
            assert _air(_jump(5)) - 0.1 >= need(k), k
        else:
            assert _air(_jump(0)) - 0.05 >= need(k), k
    assert _js("TRICK_EARLY") <= _js("BUFFER")  # flèche « en avance » : pas plus tôt qu'un saut gardé


def test_jump_is_dosed_by_hold_and_stays_under_the_ceiling():
    short, longest = _jump(0), _jump(5)
    assert _peak(short) == pytest.approx(_js("JUMP_MIN"), abs=0.5)
    assert _air(short) == pytest.approx(_js("AIR_MIN"), abs=0.02)
    assert PEAK - 0.5 <= _peak(longest) <= PEAK
    assert _air(longest) == pytest.approx(_js("AIR_TIME"), abs=0.02)  # AIR_TIME sert aux écarts entre motifs
    peaks = [_peak(_jump(h)) for h in (0, 0.05, 0.1, 0.15, 0.2)]
    assert peaks == sorted(peaks) and len(set(peaks)) == len(peaks)  # plus l'appui dure, plus le saut monte
    assert _jump(_js("HOLD_MAX") + 0.3) == longest  # au-delà de HOLD_MAX, maintenir ne change plus rien
    # Planche entière visible sous le plafond absolu : CEIL + planche + 2 px de marge dans la piste
    assert CEIL + DECK + 2 <= _js("TRACK_HEIGHT")
    # Le saut est relatif au sol de départ : depuis la plateforme N2, le saut maximal tient encore sous le plafond
    assert _js("LEDGE_H") + PEAK <= CEIL
    assert _peak(_jump(5, base=_js("LEDGE_H"))) == pytest.approx(_js("LEDGE_H") + PEAK, abs=0.5)
    # Depuis le plus haut dessus où l'on peut se poser (rail sur la plateforme), un ollie court reste sous le plafond
    rail = next(k for k in _KINDS if k["rail"])
    assert _js("LEDGE_H") + rail["h"] + _js("JUMP_MIN") <= CEIL


def test_every_element_is_passable_at_every_speed():
    short, longest = _jump(0), _jump(5)
    span = _js("HIT_R") - _js("HIT_L")
    wheelbase = 41 - 15  # WHEELS
    assert "WHEELS = [15, 41]" in _JS_SRC
    for k in _KINDS:
        v_from = min(_js("SPEED_MAX"), _js("SPEED_START") + _js("SPEED_GAIN") * k["from"])
        for v in (v_from, (v_from + _js("SPEED_MAX")) / 2, _js("SPEED_MAX")):
            if k["hole"]:
                # Trou : rester en l'air tant qu'une roue le survole ; l'ollie court suffit, avec 0,1 s de marge
                assert _air(short) - (wheelbase + k["w"] - 2 * k["inset"]) / v >= 0.1, (k, v)
            elif k["ramp"] or k["ledge"]:
                continue  # tremplin : pas d'arête ; ligne haute : vérifiée par marche (test suivant)
            elif k["land"] and _peak(short) >= k["h"] - _js("HIT_TOL"):
                pass  # trottoir, bloc, rail : l'ollie court passe l'arête, on se pose dessus
            elif k["land"]:
                # Banc : le saut maintenu passe l'arête avec au moins 0,12 s de marge de timing, puis on se pose dessus
                assert _window(longest, k["h"] - _js("HIT_TOL")) >= 0.12, k
                assert _peak(longest) >= k["h"] - _js("LAND_TOL"), k
            else:
                # Plot : le saut maintenu le franchit avec au moins 0,12 s de marge de timing
                need = (span + k["w"] - 2 * k["inset"]) / v
                assert _window(longest, k["h"] - _js("HIT_TOL")) - need >= 0.12, (k, v)
    # Trottoir : on y monte d'un ollie court (réception à LAND_TOL près)
    walk = next(k for k in _KINDS if k["walk"])
    assert walk["h"] <= _js("JUMP_MIN") - _js("LAND_TOL")
    # Les premières secondes restent accessibles : rien d'autre que le trottoir avant 4 s, pas de ligne haute avant 15 s
    assert {k["cls"] for k in _KINDS if k["from"] < 4} == {"ws-hdr-curb"}
    assert min(k["from"] for k in _KINDS if k["ledge"] or k["h"] > 15) >= 15


def test_high_line_steps_are_climbable_with_a_short_ollie():
    # Ligne haute : chaussée → marche N1 → plateforme N2 → rail posé dessus ; chaque arête montante ≤ RISE_MAX
    step_h, ledge_h, rise = _js("STEP_H"), _js("LEDGE_H"), _js("RISE_MAX")
    rail = next(k for k in _KINDS if k["rail"])
    ledge = next(k for k in _KINDS if k["ledge"])
    assert ledge["h"] == ledge_h
    for low, high in ((0, step_h), (step_h, ledge_h), (ledge_h, ledge_h + rail["h"])):
        assert high - low <= rise
        hop = _jump(0, base=low)
        assert _peak(hop) >= high - _js("HIT_TOL") and _peak(hop) >= high - _js("LAND_TOL"), (low, high)
    # Le saut maximal depuis la chaussée n'atteint pas N2 : la marche est obligatoire (et laisse la place de réagir)
    assert "const room = v * (AIR_TIME + REACT) + 40;" in _JS_SRC
    assert "const up = Math.round(room + Math.random() * v * 0.4)" in _JS_SRC


def test_min_gap_covers_the_longest_jump_from_any_height_and_a_reaction():
    # Écart minimal entre deux motifs (spawn) : saut le plus long depuis le plus haut point du motif, puis réaction
    assert "const minGap = v * (airFrom(endH) + REACT) + 40;" in _JS_SRC
    assert _js("REACT") >= 0.25
    rail = next(k for k in _KINDS if k["rail"])
    for h in (0, 6, 9, 10, 12, 16, _js("LEDGE_H"), _js("LEDGE_H") + rail["h"]):
        simulated = _air(_jump(5, base=h, ground=0))
        assert simulated <= _air_from(h) + 0.02, h  # 0,02 s couverts par les 40 px de marge
        for v in range(int(_js("SPEED_START")), int(_js("SPEED_MAX")) + 1, 20):
            assert v * (_air_from(h) + _js("REACT")) + 40 >= v * (simulated + 0.25)
    # Tremplin : son élan (vitesse × pente) ne fait jamais voler plus longtemps que airFrom(h du tremplin)
    kicker = next(k for k in _KINDS if k["ramp"])
    for v in (180, 300, 440):
        launch = v * kicker["h"] / kicker["w"]
        for traj in (_jump(0, base=kicker["h"], ground=0, v0=launch), _jump(5, base=kicker["h"], ground=0, v0=V0 + launch)):
            assert _air(traj) <= _air_from(kicker["h"]), v


def _honest_run(seconds, fps, seed):
    """Partie honnête simulée comme frame() + step() en JS : pas fixe, images irrégulières, rattrapage ≤ 0,1 s."""
    rng = random.Random(seed)
    t = dist = acc = 0.0
    while t < seconds:
        frame = 1 / fps * rng.uniform(0.5, 1.5) if rng.random() > 0.01 else 0.3  # 1 % d'images très en retard
        acc += min(frame, 0.1)
        while acc >= STEP:
            t += STEP
            dist += min(records.SPEED_MAX, records.SPEED_START + records.SPEED_GAIN * t) * STEP
            acc -= STEP
    return math.floor(dist / records.PX_PER_M), round(t * 1000)


@pytest.mark.parametrize("seconds", [1, 10, 30, 65, 120, 600, 1800])
@pytest.mark.parametrize("fps", [60, 144])
def test_honest_run_is_never_refused(seconds, fps):
    distance, duration_ms = _honest_run(seconds, fps, seed=seconds)
    assert records.validate_score(distance, duration_ms) == (distance, "")  # ancien navigateur : distance seule
    assert records.validate_score(distance, duration_ms, distance, 0) == (distance, "")
    # Figures au rythme maximal du barème, combo maximal tenu toute la partie : jamais refusé
    figures = math.floor(duration_ms / 1000 * records.figure_rate_max() * records.COMBO_MAX)
    assert records.validate_score(distance + figures, duration_ms, distance, figures) == (distance + figures, "")


# ----------------------------- Figures : plafond de points -----------------------------
def test_figure_rate_max_bounds_every_figure():
    rate = records.figure_rate_max() / max(records.BONUS_HIGH, records.BONUS_LINE)
    for pts, turn in records.TRICKS.values():
        assert pts / (turn * (1 - records.FLAT_TOL)) <= rate  # trick le plus rapide réceptionnable
    assert records.MANUAL_PTS <= rate and records.NOSE_PTS <= rate
    assert records.GRIND_PTS * records.SPEED_MAX + records.GRIND_EXIT / records.GRIND_MIN <= rate
    # Le meilleur trick fixe le plafond : 8 pts en 0,46 × 0,85 s, bonus ligne haute ×2
    assert records.figure_rate_max() == pytest.approx(2 * 8 / (0.46 * 0.85))


def test_max_figures_grows_with_duration():
    assert records.max_figures(0) == records.FIG_SLACK
    a, b = records.max_figures(60_000), records.max_figures(120_000)
    assert b - a == pytest.approx(60 * records.figure_rate_max() * records.COMBO_MAX * records.PLAUSIBLE_MARGIN, abs=1)
    # Score absolu : toujours au-dessus des plafonds d'une partie de durée maximale
    assert records.SCORE_MAX > (records.max_figures(records.DURATION_MAX_MS)
                                + records.max_plausible_score(records.DURATION_MAX_MS))


@pytest.mark.parametrize("score, duration, distance, figures, why", [
    (12_400, 60_000, 400, 12_000, "figures invraisemblables"),  # 12 000 pts de figures en 60 s : impossible
    (900, 60_000, 500, 400, "distance invraisemblable"),        # 500 m en 60 s : impossible
    (150, 60_000, 100, 40, "incohérent"),                       # 100 + 40 ≠ 150
    (100, 60_000, 100, -5, "détail"), (100, 60_000, 95.5, 4.5, "détail"), (100, 60_000, "95", 5, "détail"),
    (100, 60_000, None, 5, "détail"), (100, 60_000, True, 99, "détail"), (100, 60_000, float("inf"), 0, "détail"),
])
def test_validate_score_rejects_inconsistent_or_absurd_figures(score, duration, distance, figures, why):
    value, reason = records.validate_score(score, duration, distance, figures)
    assert value is None and why in reason


def test_validate_score_accepts_a_good_run_with_figures():
    # 60 s honnêtes : ~360 m au plus, et un bon joueur fait quelques centaines de points de figures
    assert records.validate_score(1_250, 60_000, 350, 900) == (1_250, "")
    assert records.validate_score(1_250.0, 60_000, 350.0, 900.0) == (1_250, "")


# ----------------------------- Stockage : onglet « Records du jeu » -----------------------------
def test_scores_sheet_roundtrip():
    from stockage.sources import DOC_SCORES, SHEET_SCHEMAS, T_SCORES, doc_to_sheets, sheets_to_doc
    doc = {"scores": [{"pseudo": "Tony Hawk", "score": "120", "date": "2026-12-01 10:00"},
                      {"pseudo": "Leticia Bufoni", "score": "80", "date": "2026-12-01 11:00"}]}
    sheets = doc_to_sheets(DOC_SCORES, doc)
    assert sheets[T_SCORES][0] == SHEET_SCHEMAS[T_SCORES] == ["Pseudo", "Score", "Date"]
    assert sheets_to_doc(DOC_SCORES, sheets) == doc
    # Colonnes dans un autre ordre (édition à la main), anciens noms anglais : lues quand même
    assert sheets_to_doc(DOC_SCORES, {T_SCORES: [["date", "score", "pseudo"], ["d", "5", "Z"], ["", "", ""]]}) == {
        "scores": [{"pseudo": "Z", "score": "5", "date": "d"}]}
    # Ancien format (onglet « scores ») : toujours lu
    assert sheets_to_doc(DOC_SCORES, {"scores": [["date", "score", "pseudo"], ["d", "5", "Z"], ["", "", ""]]}) == {
        "scores": [{"pseudo": "Z", "score": "5", "date": "d"}]}


def test_sheets_store_creates_empty_scores_tab_and_saves():
    from stockage.sources import DOC_SCORES, T_SCORES, SheetsStore
    gw = FakeGateway()
    store = SheetsStore(gw, seed=_local())
    assert store.load(DOC_SCORES) == {"scores": []}
    assert gw.sheets[T_SCORES] == [["Pseudo", "Score", "Date"]]  # créé avec l'en-tête seul, jamais recopié du local
    board = records.add_score([], "Rayssa Leal", 77, "2026-12-01 10:00")
    store.save(DOC_SCORES, {"scores": [{k: str(r[k]) for k in r} for r in board]})
    store.refresh()
    assert records.top(store.load(DOC_SCORES)["scores"]) == board


def test_old_sheet_without_scores_tab_loads_and_tolerates_read_only():
    """Sheet existant d'avant le mini-jeu, en lecture seule : la config se charge, les records sont vides."""
    from stockage.sources import ALL_SHEETS, DOC_SCORES, T_SCORES, SheetsStore, StorageError, docs_to_sheets
    from stockage.sources import DOC_SHEETS

    class ReadOnlyScores(FakeGateway):
        def write(self, name, rows):
            if name == T_SCORES:
                raise StorageError(f"Échec pendant « écriture de l'onglet « {T_SCORES} » » — droit refusé")
            super().write(name, rows)

    gw = ReadOnlyScores()
    # toutes les données existantes, sans l'onglet « Records du jeu »
    gw.sheets.update(docs_to_sheets({doc: _local().load(doc) for doc in DOC_SHEETS if doc != DOC_SCORES}))
    gw.writes = []
    store = SheetsStore(gw, seed=_local())
    assert store.load("product_type_mapping.json") == _strip(_local().load("product_type_mapping.json"))
    assert store.load(DOC_SCORES) == {"scores": []}
    assert T_SCORES not in gw.sheets and gw.writes == []  # aucune autre écriture (pas de migration)
    assert T_SCORES in ALL_SHEETS


def test_local_store_scores_roundtrip(tmp_path, monkeypatch):
    from stockage import config
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "_store", None)
    assert config.load_scores() == []  # fichier absent : pas d'erreur
    board = records.add_score([], "Sky Brown", 64, "2026-12-01 10:00")
    config.save_scores(board)
    assert config.load_scores() == board
    config.save_scores([])
    assert config.load_scores() == []
