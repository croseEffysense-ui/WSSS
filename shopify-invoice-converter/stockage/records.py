"""Records du mini-jeu du bandeau : classement, validation du score et du pseudo.

Logique pure (ni Streamlit, ni stockage) : testable isolément. Les records sont des dictionnaires
{"pseudo": str, "score": int (points : mètres parcourus + figures), "date": "AAAA-MM-JJ HH:MM"}, rangés dans le document `scores.json`
(onglet « scores » du Google Sheet). Le score vient du navigateur : il est validé ici sans en faire une sécurité lourde.
Les records d'avant les figures (distance seule, en mètres) restent valides et classés avec les autres.
"""
from __future__ import annotations

import math
import random
import unicodedata
from datetime import datetime
from typing import Any, Iterable, Mapping, Optional

# On garde les 50 meilleurs scores, une seule ligne par pseudo
MAX_RECORDS = 50
PSEUDO_MAX = 20
SCORE_MAX = 1_999_999  # borne haute absolue (au-dessus des plafonds distance + figures d'une partie de 2 h)
DURATION_MAX_MS = 2 * 3600 * 1000  # au-delà, partie invraisemblable (onglet oublié, horloge faussée)

# Physique du jeu : DOIT rester alignée sur les constantes JavaScript de interface/jeu_piste.py
PX_PER_M = 50  # pixels parcourus pour 1 m de score
SPEED_START = 180.0  # px/s au départ
SPEED_GAIN = 4.0  # px/s gagnés chaque seconde
SPEED_MAX = 440.0  # px/s, plafond (atteint après 65 s)
PLAUSIBLE_MARGIN = 1.10  # 10 % de marge (arrondis, images sautées)

# Barème des figures : DOIT rester aligné sur interface/jeu_piste.js (vérifié par tests/configuration/test_records.py)
TRICKS = {  # nom : (points, durée de la rotation en s)
    "Shove-it": (2, 0.26), "Kickflip": (3, 0.3), "Shove 360": (5, 0.42), "Flip 360": (8, 0.46),
}
FLAT_TOL = 0.15  # trick compté s'il reste au plus 15 % de rotation à la réception
MANUAL_PTS = 2.0  # pts/s, roues avant levées
NOSE_PTS = 3.0  # pts/s, roues arrière levées
GRIND_PTS = 0.02  # pts par px glissé sur un rail (≈ 8,8 pts/s à vitesse maximale)
GRIND_EXIT = 2.0  # sortie sautée d'un grind tenu au moins GRIND_MIN
GRIND_MIN = 0.25  # s
BONUS_HIGH = 1.5  # figure faite en hauteur (trottoir, bloc, rail)
BONUS_LINE = 2.0  # figure faite sur la ligne haute (plateforme)
COMBO_MAX = 4.0  # multiplicateur de combo plafonné
FIG_SLACK = 20  # pts de marge fixe (fin de partie au milieu d'une figure)

# Caractères admis dans un pseudo en plus des lettres (accentuées comprises) et des chiffres
PSEUDO_EXTRA = " -_.'!"
# Pseudo par défaut, tiré au hasard : skaters connus (pré-rempli dans le champ, modifiable)
SKATERS = [
    "Tony Hawk", "Rodney Mullen", "Nyjah Huston", "Leticia Bufoni", "Rayssa Leal", "Daewon Song", "Eric Koston",
    "Chris Joslin", "Lizzie Armanto", "Mark Gonzales", "Steve Caballero", "Christian Hosoi", "Danny Way",
    "Bob Burnquist", "Paul Rodriguez", "Ishod Wair", "Yuto Horigome", "Sky Brown", "Vincent Matheron",
    "Aurélien Giraud", "Lucas Puig", "Bastien Salabanzi", "Jérémie Daclin", "Tyshawn Jones", "Elissa Steamer",
]


def clean_pseudo(text: Any) -> str:
    """Pseudo nettoyé : lettres, chiffres et « -_.'! », espaces regroupés, 20 caractères au plus ; "" si rien ne reste.

    Un « = + - @ » en tête est retiré : le Sheet ne doit jamais y voir une formule.
    """
    if not isinstance(text, str):
        return ""
    text = unicodedata.normalize("NFKC", text)
    kept = "".join(ch if (ch.isalnum() or ch in PSEUDO_EXTRA) else " " for ch in text)
    kept = " ".join(kept.split())
    kept = kept.lstrip("=+-@ ")
    return kept[:PSEUDO_MAX].strip()


def random_skater(rng: Optional[random.Random] = None) -> str:
    """Nom de skater tiré au hasard (pseudo par défaut)."""
    return (rng or random).choice(SKATERS)


def max_plausible_score(duration_ms: float) -> int:
    """Score maximal atteignable en `duration_ms`, d'après la courbe de vitesse du jeu (avec marge)."""
    t = max(float(duration_ms), 0.0) / 1000
    t_cap = (SPEED_MAX - SPEED_START) / SPEED_GAIN  # instant où la vitesse plafonne
    if t <= t_cap:
        px = SPEED_START * t + SPEED_GAIN * t * t / 2
    else:
        px = SPEED_START * t_cap + SPEED_GAIN * t_cap * t_cap / 2 + SPEED_MAX * (t - t_cap)
    return int(px / PX_PER_M * PLAUSIBLE_MARGIN) + 5


def figure_rate_max() -> float:
    """Points de figures gagnables au plus par seconde de jeu, avant multiplicateur de combo.

    Un trick ne compte que réceptionné à FLAT_TOL près, donc après au moins (1 - FLAT_TOL) × sa rotation en l'air ;
    un seul trick par saut ; trick, manual et grind ne se superposent jamais. Le meilleur rythme de chaque figure,
    multiplié par le plus grand bonus de hauteur, borne donc tout enchaînement.
    """
    trick = max(pts / (turn * (1 - FLAT_TOL)) for pts, turn in TRICKS.values())
    grind = GRIND_PTS * SPEED_MAX + GRIND_EXIT / GRIND_MIN
    return max(BONUS_HIGH, BONUS_LINE) * max(trick, grind, MANUAL_PTS, NOSE_PTS)


def max_figures(duration_ms: float) -> int:
    """Points de figures atteignables au plus en `duration_ms` : rythme maximal × combo maximal, avec marge."""
    t = max(float(duration_ms), 0.0) / 1000
    return int(t * figure_rate_max() * COMBO_MAX * PLAUSIBLE_MARGIN) + FIG_SLACK


def _whole(value: Any) -> Optional[int]:
    """Entier positif ou nul (int ou float entier), sinon None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return None
    if math.isinf(value) or float(value) != int(value) or value < 0:
        return None
    return int(value)


def validate_score(score: Any, duration_ms: Any, distance: Any = None,
                   figures: Any = None) -> tuple[Optional[int], str]:
    """(score entier validé, "") ou (None, raison du refus). Entier, borné et plausible par rapport à la durée.

    Score = distance (m) + figures (pts), chaque part sous son propre plafond. Sans `distance` ni `figures`
    (onglet resté ouvert sur une version du jeu sans figures), tout le score est compté comme de la distance.
    """
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return None, "score non numérique"
    if isinstance(duration_ms, bool) or not isinstance(duration_ms, (int, float)):
        return None, "durée non numérique"
    if score != score or duration_ms != duration_ms:  # NaN
        return None, "valeur invalide"
    if float(score) != int(score):
        return None, "score non entier"
    value = int(score)
    if not 1 <= value <= SCORE_MAX:
        return None, f"score hors bornes ({value})"
    if not 0 < duration_ms <= DURATION_MAX_MS:
        return None, f"durée hors bornes ({duration_ms} ms)"
    if distance is None and figures is None:
        distance, figures = value, 0
    dist, figs = _whole(distance), _whole(figures)
    if dist is None or figs is None:
        return None, f"détail du score invalide (distance {distance!r}, figures {figures!r})"
    if dist + figs != value:
        return None, f"score incohérent ({value} ≠ {dist} m + {figs} pts)"
    if dist > max_plausible_score(duration_ms):
        return None, f"distance invraisemblable ({dist} m en {duration_ms / 1000:.1f} s)"
    if figs > max_figures(duration_ms):
        return None, f"figures invraisemblables ({figs} pts en {duration_ms / 1000:.1f} s)"
    return value, ""


def normalize(records: Iterable[Mapping]) -> list[dict]:
    """Records lus du stockage (cellules texte, éditions à la main) : lignes invalides ignorées, scores entiers."""
    out = []
    for r in records or []:
        if not isinstance(r, Mapping):
            continue
        pseudo = clean_pseudo(r.get("pseudo", ""))
        try:
            score = int(float(str(r.get("score", "")).replace(",", ".").strip()))
        except ValueError:
            continue
        if pseudo and score > 0:
            out.append({"pseudo": pseudo, "score": score, "date": str(r.get("date", "") or "").strip()})
    return out


def rank(records: Iterable[Mapping]) -> list[dict]:
    """Classement : meilleur score d'abord ; à égalité, le plus ancien devant (il l'a fait en premier)."""
    return sorted(normalize(records), key=lambda r: (-r["score"], r["date"] or "9999", r["pseudo"].casefold()))


def top(records: Iterable[Mapping], n: int = MAX_RECORDS) -> list[dict]:
    """Les n meilleurs, une seule ligne par pseudo (son meilleur score ; casse ignorée)."""
    best: list[dict] = []
    seen: set[str] = set()
    for r in rank(records):
        k = r["pseudo"].casefold()
        if k not in seen:
            seen.add(k)
            best.append(r)
    return best[:n]


def threshold(records: Iterable[Mapping]) -> int:
    """Score à battre (strictement) pour entrer au classement : 0 tant qu'il reste de la place."""
    board = top(records)
    return board[-1]["score"] if len(board) >= MAX_RECORDS else 0


def qualifies(records: Iterable[Mapping], score: int) -> bool:
    """Le score entre-t-il au classement ?"""
    return score > 0 and score > threshold(records)


def add_score(records: Iterable[Mapping], pseudo: str, score: int, date: str) -> list[dict]:
    """Nouveau classement après ce score : le pseudo garde son meilleur score, seuls les MAX_RECORDS premiers restent."""
    return top([*normalize(records), {"pseudo": pseudo, "score": score, "date": date}])


def now_text(tz: str = "Europe/Paris") -> str:
    """Date du record, heure de la boutique (heure locale du serveur si le fuseau est indisponible)."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M")
    except Exception:  # noqa: BLE001 - base des fuseaux absente : l'heure locale suffit
        return datetime.now().strftime("%Y-%m-%d %H:%M")
