"""Records du mini-jeu du bandeau : classement, validation du score et du pseudo, onglet « scores » du Sheet."""

import pytest

from aides import FakeGateway, _local, _strip
from stockage import records


def _r(pseudo, score, date="2026-12-01 10:00"):
    return {"pseudo": pseudo, "score": score, "date": date}


# ----------------------------- Classement -----------------------------
def test_rank_best_first_and_older_wins_ties():
    board = records.rank([_r("B", 50, "2026-12-02 10:00"), _r("A", 80), _r("C", 50, "2026-12-01 09:00")])
    assert [r["pseudo"] for r in board] == ["A", "C", "B"]


def test_top_keeps_ten_and_one_line_per_pseudo():
    many = [_r(f"Joueur {i}", 10 * i) for i in range(1, 15)] + [_r("joueur 14", 5), _r("JOUEUR 14", 999)]
    board = records.top(many)
    assert len(board) == records.MAX_RECORDS
    assert board[0] == _r("JOUEUR 14", 999)  # meilleur score du pseudo, casse ignorée
    assert sum(r["pseudo"].casefold() == "joueur 14" for r in board) == 1


def test_add_score_replaces_only_if_better_and_drops_eleventh():
    board = [_r(f"P{i}", 100 - i) for i in range(10)]  # 100 … 91
    assert records.threshold(board) == 91
    assert not records.qualifies(board, 91) and records.qualifies(board, 92)
    after = records.add_score(board, "Nouveau", 95, "2026-12-01 12:00")
    assert len(after) == 10 and "P9" not in [r["pseudo"] for r in after]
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
    assert records.validate_score(40, 10_000) == (40, "")  # 10 s : 46 m possibles au plus (sans marge)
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
    # 10 s : 200·10 + 6·10²/2 = 2300 px = 46 m, +10 % et +5 de marge
    assert records.max_plausible_score(10_000) == int(46 * 1.1) + 5
    # Au-delà du plafond de vitesse, croissance linéaire à 520 px/s
    a, b = records.max_plausible_score(120_000), records.max_plausible_score(130_000)
    assert b - a == pytest.approx(520 * 10 / 50 * 1.1, abs=1)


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
