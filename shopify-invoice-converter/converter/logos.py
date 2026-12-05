"""Logos des fournisseurs et cartes de la page d'accueil (une carte par modèle de facture enregistré).

Les fichiers vivent dans assets/logos/ ; le champ facultatif `logo` d'un format donne le nom du fichier. À défaut,
le fichier portant le slug du nom du fournisseur est utilisé (« Vans (VF France) » -> vans-vf-france.png), puis une
pastille avec les initiales. Jamais d'erreur bloquante : un logo absent ou illisible donne la pastille.
Module sans Streamlit (Pillow seulement) : testable isolément.
"""
from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

from .formats import SOURCE_LABELS, SOURCE_PDF, template_source
from .normalizer import slugify

LOGO_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
THUMB_SIZE = (320, 160)  # toutes les cartes de l'accueil ont la même image, quel que soit le format d'origine
THUMB_MARGIN = 0.12  # marge autour du logo, en proportion du cadre
KIND_TEMPLATE = "template"  # modèle par en-têtes
KIND_PROFILE = "profile"  # format « colonnes de fin de ligne »
_BADGE_COLORS = ("#1f3a5f", "#5f1f3a", "#1f5f4a", "#5f4a1f", "#3a1f5f", "#2f2f2f")


@dataclass(frozen=True)
class ModelCard:
    """Une case de la grille d'accueil."""

    name: str
    kind: str
    logo: str = ""  # nom de fichier déclaré dans la config (peut être vide)
    versions: int = 1  # versions utilisables du modèle (non archivées)
    sources: tuple[str, ...] = (SOURCE_PDF,)  # types de fichier lus (formats.SOURCE_LABELS) : badges de la carte


def initials(name: str) -> str:
    """Initiales de la pastille de repli : « Carhartt WIP » -> « CW », « Vans (VF France) » -> « VA », « V7 » -> « V7 »."""
    main = re.sub(r"\(.*?\)", " ", str(name or ""))  # la précision entre parenthèses ne compte pas
    words = re.findall(r"[^\W_]+", main) or re.findall(r"[^\W_]+", str(name or ""))
    if not words:
        return "?"
    text = words[0][:2] if len(words) == 1 else words[0][0] + words[1][0]
    return text.upper()


def _name_keys(name: str) -> list[str]:
    """Slugs tirés du nom d'un fournisseur : nom complet, nom sans la précision entre parenthèses, précision seule
    (« V7 Distribution (V7) » -> v7-distribution-v7, v7-distribution, v7)."""
    raw = str(name or "")
    keys = [slugify(raw), slugify(re.sub(r"\(.*?\)", " ", raw)), *(slugify(p) for p in re.findall(r"\((.*?)\)", raw))]
    return list(dict.fromkeys(k for k in keys if k))


def resolve_logo(logo: str, name: str, directory: Path) -> Optional[Path]:
    """Chemin du logo d'un fournisseur, ou None (-> pastille d'initiales).

    Ordre : fichier déclaré dans `logo` (nom de fichier seul : un chemin « ../ » est ignoré), puis slug du nom
    avec une extension standard : nom complet, sans la précision entre parenthèses, précision seule (« Village PM (VPM) »
    -> vpm.png). Enfin, un fichier dont le nom commence pareil, mot entier (« Santa Cruz » -> santa-cruz-shiner.jpg,
    « V7 Distribution » -> v7.jpg). Seuls des fichiers existants de `directory` sont renvoyés. Majuscules ignorées
    (« Obey.webp » trouvé pour « obey.webp ») : en ligne (Linux), le disque les distingue, pas sous Windows.
    """
    names: list[str] = []
    declared = Path(str(logo or "").strip().replace("\\", "/")).name
    if declared and declared not in (".", ".."):
        names.append(declared)
    keys = _name_keys(name)
    names += [f"{key}{ext}" for key in keys for ext in LOGO_EXTENSIONS]
    for file_name in names:
        path = Path(directory) / file_name
        if path.is_file():
            return path
    try:  # même nom à la casse près
        files = {p.name.lower(): p for p in Path(directory).iterdir() if p.is_file()}
    except OSError:
        return None
    found = next((files[n.lower()] for n in names if n.lower() in files), None)
    if found is not None:
        return found
    # début de nom commun, mot entier (jamais « van » pour « vans ») : le plus long l'emporte
    images = {p.stem.lower(): p for p in files.values() if p.suffix.lower() in LOGO_EXTENSIONS}
    for key in keys:
        near = [s for s in images if len(s) >= 2 and len(key) >= 2 and (s.startswith(key + "-") or key.startswith(s + "-"))]
        if near:
            return images[max(near, key=len)]
    # faute de frappe sur un nom assez long (« Sante cruz » -> santa-cruz-shiner.jpg) : mêmes mots, presque identiques
    for key in keys:
        words = key.split("-")
        close = [(SequenceMatcher(None, key, "-".join(s.split("-")[: len(words)])).ratio(), s) for s in images
                 if len(key) >= 6 and len(s.split("-")) >= len(words)]
        best = max(close, default=(0.0, ""))
        if best[0] >= 0.85:
            return images[best[1]]
    return None


def model_cards(doc: dict, profiles: dict[str, list[str]], templates: dict[str, dict]) -> list[ModelCard]:
    """Cartes des modèles utilisables, dans l'ordre de la config (formats invalides ou en double écartés) : une carte
    par fournisseur, quel que soit son nombre de versions ; logo pris sur n'importe laquelle de ses lignes."""
    suppliers: dict[str, str] = {}  # minuscules -> nom de la version actuelle (= clé du modèle)
    counts: dict[str, int] = {}
    sources: dict[str, set[str]] = {}  # fournisseur -> types de fichier de ses versions
    for key, tpl in templates.items():
        supplier = tpl.get("supplier", key)
        suppliers.setdefault(supplier.lower(), supplier)
        counts[supplier] = counts.get(supplier, 0) + 1
        sources.setdefault(supplier, set()).add(template_source(tpl))
    logos: dict[str, str] = {}
    for entry in doc.get("formats", []):
        logo = str(entry.get("logo") or "").strip()
        if logo:
            logos.setdefault(str(entry.get("name") or "").strip().lower(), logo)
    cards: list[ModelCard] = []
    seen: set[str] = set()
    for entry in doc.get("formats", []):
        raw = str(entry.get("name") or "").strip()
        name = suppliers.get(raw.lower(), raw)
        if not name or name.lower() in seen or (name not in templates and name not in profiles):
            continue
        seen.add(name.lower())
        kind = KIND_TEMPLATE if name in templates else KIND_PROFILE
        kinds = tuple(s for s in SOURCE_LABELS if s in sources.get(name, {SOURCE_PDF}))  # PDF d'abord
        cards.append(ModelCard(name, kind, logos.get(name.lower(), ""), counts.get(name, 1), kinds))
    return cards


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except (TypeError, OSError):  # Pillow ancien ou sans FreeType : police bitmap par défaut
        return ImageFont.load_default()


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def badge_image(name: str, size: tuple[int, int] = THUMB_SIZE) -> bytes:
    """Pastille de repli (initiales sur un disque coloré), au même format que les logos."""
    img = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(img)
    diameter = int(min(size) * 0.8)
    x0, y0 = (size[0] - diameter) // 2, (size[1] - diameter) // 2
    color = _BADGE_COLORS[int(hashlib.md5(str(name).encode("utf-8")).hexdigest(), 16) % len(_BADGE_COLORS)]
    draw.ellipse((x0, y0, x0 + diameter, y0 + diameter), fill=color)
    draw.text((size[0] / 2, size[1] / 2), initials(name), fill="white", font=_font(diameter // 2), anchor="mm")
    return _png(img)


def symbol_image(symbol: str, size: tuple[int, int] = THUMB_SIZE) -> bytes:
    """Image des cases sans fournisseur (➕ créer, détection automatique), au même format que les logos."""
    img = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(img)
    diameter = int(min(size) * 0.8)
    x0, y0 = (size[0] - diameter) // 2, (size[1] - diameter) // 2
    draw.ellipse((x0, y0, x0 + diameter, y0 + diameter), fill="#e9ecef")
    draw.text((size[0] / 2, size[1] / 2), symbol, fill="#495057", font=_font(diameter // (2 if len(symbol) <= 2 else 4)), anchor="mm")
    return _png(img)


# ----------------------------- Pictogrammes des cartes d'action -----------------------------
# Dessinés ici (aucun fichier image, aucune police) : feuille à coin plié commune, rouge = PDF, vert = tableur,
# loupe = détection automatique, médaillon « + » = création. Fond blanc et marge des logos fournisseurs : même rendu
# en thème clair et sombre.
ICON_AUTO, ICON_PDF, ICON_TABULAR = "auto", "pdf", "tableur"
_ICON_SCALE = 4  # dessin 4 fois plus grand puis réduit : bords lissés
_INK, _EDGE, _FOLD, _TEXT_LINE = "#343a40", "#adb5bd", "#dee2e6", "#ced4da"
_PDF_RED, _GREEN, _GREEN_DARK, _GREEN_PALE, _LENS = "#c92a2a", "#2f9e44", "#2b8a3e", "#ebfbee", "#d0ebff"


def _sheet(draw: ImageDraw.ImageDraw, x: float, y: float, w: float, h: float, t: int) -> float:
    """Feuille blanche à coin supérieur droit plié ; renvoie la taille du pli."""
    fold = w * 0.3
    draw.polygon([(x, y), (x + w - fold, y), (x + w, y + fold), (x + w, y + h), (x, y + h)], fill="white", outline=_EDGE,
                 width=t)
    draw.polygon([(x + w - fold, y), (x + w - fold, y + fold), (x + w, y + fold)], fill=_FOLD, outline=_EDGE, width=t)
    return fold


def _text_lines(draw: ImageDraw.ImageDraw, x: float, y: float, widths: tuple[float, ...], gap: float, t: int) -> None:
    for n, w in enumerate(widths):
        draw.rounded_rectangle((x, y + n * gap, x + w, y + n * gap + t * 2), radius=t, fill=_TEXT_LINE)


def _letters_pdf(draw: ImageDraw.ImageDraw, x: float, y: float, gh: float, t: int) -> None:
    """« PDF » tracé avec des formes (lisible sans police) ; lettres de hauteur gh."""
    gw, gap = gh * 0.62, gh * 0.22
    # P : jambage + boucle haute
    draw.rounded_rectangle((x, y, x + gw, y + gh * 0.6), radius=min(gw, gh * 0.6) * 0.48, outline="white", width=t)
    draw.rectangle((x, y, x + t, y + gh), fill="white")
    # D : jambage + panse
    x += gw + gap
    draw.rounded_rectangle((x, y, x + gw, y + gh), radius=gw * 0.48, outline="white", width=t)
    draw.rectangle((x, y, x + t, y + gh), fill="white")
    # F : jambage + deux barres
    x += gw + gap
    draw.rectangle((x, y, x + t, y + gh), fill="white")
    draw.rectangle((x, y, x + gw * 0.95, y + t), fill="white")
    draw.rectangle((x, y + gh * 0.45, x + gw * 0.75, y + gh * 0.45 + t), fill="white")


def _plus_medallion(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float) -> None:
    """Petit « + » blanc sur disque foncé, cerclé de blanc pour se détacher de la feuille."""
    draw.ellipse((cx - r * 1.18, cy - r * 1.18, cx + r * 1.18, cy + r * 1.18), fill="white")
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=_INK)
    arm, bar = r * 0.55, max(2.0, r * 0.2)
    draw.rectangle((cx - arm, cy - bar, cx + arm, cy + bar), fill="white")
    draw.rectangle((cx - bar, cy - arm, cx + bar, cy + arm), fill="white")


def action_icon(kind: str, plus: bool = False, size: tuple[int, int] = THUMB_SIZE) -> bytes:
    """Pictogramme d'une carte d'action (ICON_AUTO, ICON_PDF, ICON_TABULAR), au format des logos fournisseurs.
    `plus` : médaillon « + » des cartes de création. Tout autre `kind` donne la feuille seule."""
    s = _ICON_SCALE
    big = (size[0] * s, size[1] * s)
    img = Image.new("RGB", big, "white")
    draw = ImageDraw.Draw(img)
    h = big[1] * (1 - 2 * THUMB_MARGIN)
    w = h * 0.78
    extra = w * 0.28 if (plus or kind == ICON_AUTO) else 0.0  # loupe ou médaillon : débordent à droite
    x, y = (big[0] - w - extra) / 2, (big[1] - h) / 2
    t = max(2, round(h * 0.025))  # épaisseur des traits
    fold = _sheet(draw, x, y, w, h, t)
    pad = w * 0.14
    if kind == ICON_PDF:
        _text_lines(draw, x + pad, y + fold * 0.55, (w * 0.38, w * 0.3), h * 0.09, t)
        _text_lines(draw, x + pad, y + h * 0.78, (w * 0.62, w * 0.45), h * 0.09, t)
        band = (x - w * 0.14, y + h * 0.4, x + w * 0.8, y + h * 0.68)
        draw.rounded_rectangle(band, radius=t * 2, fill=_PDF_RED)
        gh = (band[3] - band[1]) * 0.56
        _letters_pdf(draw, band[0] + (band[2] - band[0] - gh * 2.3) / 2, band[1] + (band[3] - band[1] - gh) / 2, gh,
                     max(2, round(gh * 0.2)))
    elif kind == ICON_TABULAR:
        gx0, gy0, gx1, gy1 = x + pad, y + fold + pad * 0.5, x + w - pad, y + h - pad
        rows, cols = 5, 3
        ch, cw = (gy1 - gy0) / rows, (gx1 - gx0) / cols
        draw.rectangle((gx0, gy0, gx0 + cw, gy1), fill=_GREEN_PALE)  # première colonne (références)
        draw.rectangle((gx0, gy0, gx1, gy0 + ch), fill=_GREEN_DARK)  # ligne d'en-tête
        for r in range(rows + 1):
            draw.line((gx0, gy0 + r * ch, gx1, gy0 + r * ch), fill=_GREEN, width=t)
        for c in range(cols + 1):
            draw.line((gx0 + c * cw, gy0, gx0 + c * cw, gy1), fill=_GREEN, width=t)
    elif kind == ICON_AUTO:
        _text_lines(draw, x + pad, y + fold * 0.55, (w * 0.4, w * 0.32), h * 0.09, t)
        _text_lines(draw, x + pad, y + fold + h * 0.08, (w * 0.7, w * 0.6, w * 0.66, w * 0.5), h * 0.09, t)
        r, ring = w * 0.3, w * 0.075
        cx, cy = x + w * 0.78, y + h * 0.66
        hx, hy = cx + r * 1.55, cy + r * 1.55  # manche à 45° vers le bas à droite
        draw.line((cx + r * 0.7, cy + r * 0.7, hx, hy), fill=_INK, width=round(ring * 1.4))
        draw.ellipse((hx - ring * 0.7, hy - ring * 0.7, hx + ring * 0.7, hy + ring * 0.7), fill=_INK)
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=_LENS, outline=_INK, width=round(ring))
        draw.arc((cx - r * 0.62, cy - r * 0.62, cx + r * 0.62, cy + r * 0.62), 200, 260, fill="white", width=round(ring * 0.6))
    if plus:
        _plus_medallion(draw, x + w, y + h * 0.84, h * 0.16)  # dans la marge basse, jamais coupé
    return _png(img.resize(size, Image.LANCZOS))


def logo_thumbnail(path: Optional[Path], name: str, size: tuple[int, int] = THUMB_SIZE) -> bytes:
    """Image PNG de taille fixe : logo centré sans déformation sur fond blanc, ou pastille si absent / illisible."""
    if path is None:
        return badge_image(name, size)
    try:
        with Image.open(path) as src:
            logo = src.convert("RGBA")
    except Exception:  # noqa: BLE001 - fichier corrompu, format inconnu, image trop grande… : jamais bloquant
        return badge_image(name, size)
    inner = (int(size[0] * (1 - 2 * THUMB_MARGIN)), int(size[1] * (1 - 2 * THUMB_MARGIN)))
    ratio = min(inner[0] / logo.width, inner[1] / logo.height)
    logo = logo.resize((max(1, round(logo.width * ratio)), max(1, round(logo.height * ratio))), Image.LANCZOS)
    canvas = Image.new("RGBA", size, (255, 255, 255, 255))
    canvas.alpha_composite(logo, ((size[0] - logo.width) // 2, (size[1] - logo.height) // 2))
    return _png(canvas.convert("RGB"))
