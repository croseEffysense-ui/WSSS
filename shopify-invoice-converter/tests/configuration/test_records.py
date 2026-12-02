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
_JS_SRC = (Path(records.__file__).resolve().parents[1] / "interface" / "jeu_piste.py").read_text(encoding="utf-8")


def _js(name):
    """Valeur d'une constante nommée de jeu_piste.py (`NAME = 12`, `NAME = 0.4` ou `NAME = 1 / 120`)."""
    m = re.search(rf"\b{name} = ([0-9.]+(?: / [0-9.]+)?)", _JS_SRC)
    assert m, f"constante {name} introuvable dans jeu_piste.py"
    num, _, den = m.group(1).partition(" / ")
    return float(num) / float(den or 1)


_KINDS = [
    {"cls": m[1], "w": int(m[2]), "h": int(m[3]), "from": int(m[4]), "land": "land: true" in m[5],
     "hole": "hole: true" in m[5], "walk": "walk: true" in m[5],
     "inset": int(re.search(r"inset: (\d+)", m[5])[1]) if "inset:" in m[5] else 0}
    for m in re.finditer(r'\{ cls: "([\w-]+)", w: (\d+), h: (\d+), weight: \d+, from: (\d+)([^}]*)\}', _JS_SRC)
]
STEP, V0 = _js("STEP"), 4 * _js("JUMP_MIN") / _js("AIR_MIN")
G = 2 * V0 / _js("AIR_MIN")


def _jump(hold, base=0.0):
    """Saut depuis `base`, appui tenu `hold` s : même intégration que step() en JS. Liste des (t, y) en l'air."""
    y, vy, t, hold_t, cut, out = base, V0, 0.0, 0.0, False, []
    while True:
        on = (not cut and t < hold and vy > 0 and hold_t < _js("HOLD_MAX")
              and y + vy * vy / (2 * G) < _js("JUMP_PEAK"))
        if on:
            hold_t += STEP
        else:
            cut = True
        t += STEP
        vy -= (G * _js("HOLD_GRAV") if on else G) * STEP
        y = min(y + vy * STEP, _js("JUMP_PEAK"))
        if vy <= 0 and y <= base:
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


def test_js_constants_match_records():
    # La validation du score suppose exactement la courbe de vitesse du jeu
    for name in ("PX_PER_M", "SPEED_START", "SPEED_GAIN", "SPEED_MAX"):
        assert _js(name) == getattr(records, name), name
    assert {k["cls"] for k in _KINDS} >= {"ws-hdr-curb", "ws-game-walk", "ws-game-rail", "ws-game-cone", "ws-game-hole"}


def test_jump_is_dosed_by_hold_and_stays_under_the_ceiling():
    short, longest = _jump(0), _jump(5)
    assert _peak(short) == pytest.approx(_js("JUMP_MIN"), abs=0.5)
    assert _air(short) == pytest.approx(_js("AIR_MIN"), abs=0.02)
    assert _js("JUMP_PEAK") - 0.5 <= _peak(longest) <= _js("JUMP_PEAK")
    assert _air(longest) == pytest.approx(_js("AIR_TIME"), abs=0.02)  # AIR_TIME sert aux écarts entre motifs
    peaks = [_peak(_jump(h)) for h in (0, 0.05, 0.1, 0.15, 0.2)]
    assert peaks == sorted(peaks) and len(set(peaks)) == len(peaks)  # plus l'appui dure, plus le saut monte
    assert _jump(_js("HOLD_MAX") + 0.3) == longest  # au-delà de HOLD_MAX, maintenir ne change plus rien
    # Planche entière visible : haut de la planche ≈ 19 px au-dessus des roues, piste de 40 px
    assert _js("JUMP_PEAK") + 19 <= _js("TRACK_HEIGHT")
    # Depuis le plus haut dessus où l'on peut se poser, même un ollie court reste sous le plafond
    top = max(k["h"] for k in _KINDS if k["land"])
    assert top + _js("JUMP_MIN") <= _js("JUMP_PEAK")
    assert _peak(_jump(5, base=top)) <= _js("JUMP_PEAK")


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
            elif k["land"]:
                # Trottoir, bloc, rail : l'ollie court passe l'arête, on se pose dessus
                assert _peak(short) >= k["h"] - _js("HIT_TOL"), k
            else:
                # Plot : le saut maintenu le franchit avec au moins 0,12 s de marge de timing
                need = (span + k["w"] - 2 * k["inset"]) / v
                assert _window(longest, k["h"] - _js("HIT_TOL")) - need >= 0.12, (k, v)
    # Trottoir : on y monte d'un ollie court (réception à LAND_TOL près)
    walk = next(k for k in _KINDS if k["walk"])
    assert walk["h"] <= _js("JUMP_MIN") - _js("LAND_TOL")


def test_min_gap_covers_the_longest_jump_and_a_reaction():
    # Écart minimal entre deux motifs (spawn) : v·(AIR_TIME + REACT) + 40 px
    assert "const minGap = v * (AIR_TIME + REACT) + 40;" in _JS_SRC
    assert _js("REACT") >= 0.25
    longest = _air(_jump(5))
    for v in range(int(_js("SPEED_START")), int(_js("SPEED_MAX")) + 1, 20):
        assert v * (_js("AIR_TIME") + _js("REACT")) + 40 >= v * (longest + 0.25)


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
    score, duration_ms = _honest_run(seconds, fps, seed=seconds)
    assert records.validate_score(score, duration_ms) == (score, "")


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
