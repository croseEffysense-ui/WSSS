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
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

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


def slugify(name: str) -> str:
    """« Santa Cruz (Shiner) » -> « santa-cruz-shiner » (minuscules, sans accents, tirets)."""
    s = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def initials(name: str) -> str:
    """Initiales de la pastille de repli : « Carhartt WIP » -> « CW », « Vans (VF France) » -> « VA », « V7 » -> « V7 »."""
    main = re.sub(r"\(.*?\)", " ", str(name or ""))  # la précision entre parenthèses ne compte pas
    words = re.findall(r"[^\W_]+", main) or re.findall(r"[^\W_]+", str(name or ""))
    if not words:
        return "?"
    text = words[0][:2] if len(words) == 1 else words[0][0] + words[1][0]
    return text.upper()


def resolve_logo(logo: str, name: str, directory: Path) -> Optional[Path]:
    """Chemin du logo d'un fournisseur, ou None (-> pastille d'initiales).

    Ordre : fichier déclaré dans `logo` (nom de fichier seul : un chemin « ../ » est ignoré), puis slug du nom
    avec une extension standard. Seuls des fichiers existants de `directory` sont renvoyés.
    """
    names: list[str] = []
    declared = Path(str(logo or "").strip().replace("\\", "/")).name
    if declared and declared not in (".", ".."):
        names.append(declared)
    slug = slugify(name)
    if slug:
        names += [f"{slug}{ext}" for ext in LOGO_EXTENSIONS]
    for file_name in names:
        path = Path(directory) / file_name
        if path.is_file():
            return path
    return None


def model_cards(doc: dict, profiles: dict[str, list[str]], templates: dict[str, dict]) -> list[ModelCard]:
    """Cartes des modèles utilisables, dans l'ordre de la config (formats invalides ou en double écartés) : une carte
    par fournisseur, quel que soit son nombre de versions ; logo pris sur n'importe laquelle de ses lignes."""
    suppliers: dict[str, str] = {}  # minuscules -> nom de la version actuelle (= clé du modèle)
    counts: dict[str, int] = {}
    for key, tpl in templates.items():
        supplier = tpl.get("supplier", key)
        suppliers.setdefault(supplier.lower(), supplier)
        counts[supplier] = counts.get(supplier, 0) + 1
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
        cards.append(ModelCard(name, kind, logos.get(name.lower(), ""), counts.get(name, 1)))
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
