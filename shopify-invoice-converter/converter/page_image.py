"""Aperçu annoté d'une page de facture : colonnes du modèle colorées, en-tête encadré, articles lus soulignés.

Sert à l'assistant de création de modèle (lecture seule : on corrige avec des menus, pas en cliquant sur l'image)
et au dossier de diagnostic. Rendu par pdfplumber (pypdfium2, déjà installé avec lui) puis dessin Pillow.
Module sans Streamlit ; jamais bloquant : None si la page ne peut pas être rendue.
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Optional

from PIL import Image, ImageDraw

PDF_DPI = 72  # unité des positions pdfplumber (points)
DEFAULT_RESOLUTION = 90
CROP_MARGIN = 20  # points gardés au-dessus de l'en-tête (et ×3 sous le dernier article) dans l'aperçu recadré

# une couleur par champ (RVB) ; les colonnes non utilisées sont grisées
FIELD_COLORS: dict[str, tuple[int, int, int]] = {
    "sku": (31, 119, 180),
    "description": (44, 160, 44),
    "qty": (214, 39, 40),
    "unit_price_gross": (148, 103, 189),
    "unit_price_net": (140, 86, 75),
    "total": (255, 127, 14),
    "public_price": (227, 119, 194),
    "sizes": (23, 190, 207),
    "barcode": (188, 189, 34),
    "size": (23, 190, 207),  # même couleur que « Tailles / Quantités » : les deux s'excluent
    "color": (219, 179, 0),
}
UNUSED_COLOR = (160, 160, 160)


@dataclass(frozen=True)
class ColumnBox:
    """Une colonne à colorer : limites horizontales (points PDF) et champ (None = non utilisée)."""

    label: str
    x0: float
    x1: float
    field: Optional[str] = None


def draw_overlay(
    image: Image.Image,
    columns: list[ColumnBox],
    header: Optional[tuple[float, float]] = None,
    items: tuple[float, ...] = (),
    bottom: Optional[float] = None,
    scale: float = 1.0,
) -> Image.Image:
    """Dessine les annotations sur `image` (rendue à `scale` pixels par point) et retourne une nouvelle image RVB.

    `header` = (haut, bas) de l'en-tête ; `items` = hauts des lignes article ; `bottom` = bas de la zone colorée
    (par défaut : sous le dernier article, sinon le bas de la page)."""
    base = image.convert("RGBA")
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    top = header[0] if header else 0.0
    low = bottom if bottom is not None else (max(items) + 14 if items else base.height / scale)
    for col in columns:
        color = FIELD_COLORS.get(col.field or "", UNUSED_COLOR)
        alpha = 55 if col.field else 25
        draw.rectangle((col.x0 * scale, top * scale, col.x1 * scale, low * scale), fill=(*color, alpha), outline=(*color, 160))
    if header:
        draw.rectangle((0, header[0] * scale - 2, base.width - 1, header[1] * scale + 2), outline=(220, 0, 0, 255), width=3)
    for y in items:
        draw.line((0, (y + 11) * scale, base.width, (y + 11) * scale), fill=(44, 160, 44, 200), width=2)
    # pas de texte dessiné : les libellés sont déjà ceux de l'en-tête, et la police par défaut perd les accents
    return Image.alpha_composite(base, layer).convert("RGB")


def render_page(
    pdf_bytes: bytes,
    page: int,
    columns: list[ColumnBox],
    header: Optional[tuple[float, float]] = None,
    items: tuple[float, ...] = (),
    resolution: int = DEFAULT_RESOLUTION,
) -> Optional[bytes]:
    """PNG de la page `page` (1 = première) annotée ; None si le rendu échoue (jamais bloquant)."""
    try:
        import pdfplumber

        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            image = pdf.pages[page - 1].to_image(resolution=resolution).original
    except Exception:  # noqa: BLE001 - PDF exotique, page absente, moteur de rendu indisponible
        return None
    scale = resolution / PDF_DPI
    out = draw_overlay(image, columns, header, items, scale=scale)
    if header:  # recadré sur le tableau : de l'en-tête jusque sous le dernier article lu
        top = max(0, int((header[0] - CROP_MARGIN) * scale))
        low = min(out.height, int(((max(items) if items else header[1]) + 3 * CROP_MARGIN) * scale))
        out = out.crop((0, top, out.width, max(low, top + 1)))
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()
