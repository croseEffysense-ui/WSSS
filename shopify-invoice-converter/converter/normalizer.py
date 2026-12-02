"""Application des règles métier : marque, type, titre, options, prix, poids, collections."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, replace
from typing import Optional

from .models import LineItem
from .sizes import Charts, board_dimension, board_width_ok, convert_size

# Paramètres fixes issus des règles métier
TAG_NEW = "nouveautés"
WEIGHT_NORMAL_G = 500  # 0.5 kg
WEIGHT_DECK_G = 1000  # 1 kg
DECK_WIDTH_SNAP = 0.02  # écart max (pouce) pour ramener une largeur au 1/8 : 8.13 -> 8.125 ; au-delà gardée (8.79)

SIZE_SINGLE_RE = re.compile(r"^(\d)?(XXS|XS|XXL|XL|S|M|L)$", re.I)  # 2M, 3L, 4XL -> M, L, XL
SIZE_COMPOUND_RE = re.compile(r"^(JR/XS|XS/S|S/M|M/L|L/XL|XL/XXL)$", re.I)  # conservés tels quels
EU_SIZE_RE = re.compile(r"(?<![A-Za-z0-9])((?:3[4-9]|4[0-9])(?:[.,]5)?)\s*EU(?![A-Za-z0-9])", re.I)  # « 42 EU » : pointure européenne
NUMERIC_SIZE_RE = re.compile(r"^(2[6-9]|3\d|4[0-6])$")
SHOE_CODE_RE = re.compile(r"^([MW])0?(\d{1,2}(?:[.,]5)?)$", re.I)  # pointures codées : M08 -> 8, M09.5 -> 9.5, W07 -> W7
DECK_WIDTH_RE = re.compile(r"^([6-9](?:[.,]\d{1,3})?)(?:\"|''|in)?$")
WHEEL_HARDNESS_RE = re.compile(r"^(\d{2,3}[AD])$", re.I)
WHEEL_DIAMETER_RE = re.compile(r"^(\d{2,3}mm)$", re.I)


@dataclass
class Product:
    """Une ligne de variante prête à être convertie en ligne CSV Shopify."""

    title: str
    handle: str
    vendor: str
    product_type: str
    type_key: str
    kind: str
    tags: str
    sku: str
    barcode: str
    price: Optional[float]
    cost: Optional[float]
    qty: int
    weight_g: int
    option1_name: str = ""
    option1_value: str = ""
    option2_name: str = ""
    option2_value: str = ""
    warnings: list[str] = field(default_factory=list)
    color: str = ""  # couleur écrite dans le titre (après association des variantes)
    color_read: str = ""  # couleur telle que lue (désignation ou colonne Couleur) : « Gray » pour « Grey »


def slugify(text: str) -> str:
    """Handle Shopify et nom de fichier logo : minuscules, sans accents, tirets.
    « Santa Cruz (Shiner) » -> « santa-cruz-shiner »."""
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def normalize_size(token: str) -> Optional[str]:
    """Normalise une taille ; None si ce n'est pas une taille. 2M->M, 3L->L, 4XL->XL, S/M inchangé, M08->8."""
    if SIZE_COMPOUND_RE.match(token):
        return token.upper()
    m = SIZE_SINGLE_RE.match(token)
    if m:
        return m.group(2).upper()
    m = SHOE_CODE_RE.match(token)
    if m and 3 <= float(m.group(2).replace(",", ".")) <= 16:  # « M65 » (nom de veste) n'est pas une pointure
        size = m.group(2).replace(",", ".")
        return size if m.group(1).upper() == "M" else f"W{size}"
    return None


def deck_width(raw: str) -> str:
    """Largeur de board au 1/8 de pouce le plus proche si l'écart est d'au plus DECK_WIDTH_SNAP (8.13 -> 8.125, 8.0 -> 8,
    largeur imprimée arrondie) ; sinon la largeur lue est gardée (cruiser 8.79, 8.06) : jamais faussée."""
    value = float(raw.replace(",", "."))
    eighth = round(value * 8) / 8
    return f"{eighth if abs(value - eighth) <= DECK_WIDTH_SNAP + 1e-9 else value:g}"


def _phrase_re(phrase: str) -> re.Pattern:
    """Expression en mot entier ; « (EU) » est aussi trouvé collé : « T-Shirt(EU) »."""
    before = r"(?<![A-Za-z0-9])" if phrase[:1].isalnum() else ""
    after = r"(?![A-Za-z0-9])" if phrase[-1:].isalnum() else ""
    return re.compile(before + re.escape(phrase) + after, re.I)


def _clean(text: str) -> str:
    """Espaces doubles, tirets orphelins (« Black - - Suede ») et parenthèses vides retirés."""
    text = re.sub(r"\(\s*\)", " ", text)
    text = re.sub(r"(\s*-\s*){2,}", " - ", text)
    return re.sub(r"\s{2,}", " ", text).strip(" -/")


def detect_brand(description: str, brands: list[str]) -> tuple[str, str]:
    """Retourne (marque canonique, description sans la marque)."""
    for brand in sorted(brands, key=len, reverse=True):
        pattern = _phrase_re(brand)
        if pattern.search(description):
            return brand, _clean(pattern.sub(" ", description, count=1))
    return "", description


def detect_type(description: str, rules: list[dict]) -> tuple[Optional[dict], str]:
    """Retourne (règle, description sans AUCUN des mots-clés du type) pour éviter « T-Shirt … T-Shirt ».

    Un mot-clé précédé de « + » (ex. « +stan smith ») fait reconnaître le type SANS être retiré du titre :
    pour les noms de modèles, qui sont une information à conserver.
    """
    for rule in rules:
        keywords = sorted(rule["keywords"], key=lambda k: len(k.lstrip("+")), reverse=True)
        if any(_phrase_re(kw.lstrip("+").strip()).search(description) for kw in keywords if kw.lstrip("+").strip()):
            for kw in keywords:
                if not kw.startswith("+") and kw.strip():
                    description = _phrase_re(kw.strip()).sub(" ", description)
            return rule, _clean(description)
    return None, description


def detect_color(description: str, colors: list[str]) -> tuple[str, str]:
    """Couleur la plus à droite de la désignation (expressions de plusieurs mots acceptées : « Black Dirty Wash »).

    Retourne (couleur telle qu'écrite dans la liste, description sans la couleur).
    """
    best: Optional[tuple[int, int, str, re.Match]] = None
    for color in colors:
        for m in _phrase_re(color).finditer(description):
            key = (m.end(), len(color))
            if best is None or key > best[:2]:
                best = (m.end(), len(color), color, m)
    if best is None:
        return "", description
    m = best[3]
    return best[2], _clean(description[: m.start()] + " " + description[m.end():])


def _fold(text: str) -> str:
    """Comparaison souple : minuscules, sans accents, espaces simples (« ÉCRU  » = « ecru »)."""
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return " ".join(text.lower().split())


# ----------------------------- Couleurs regroupées -----------------------------
# Une couleur du titre (liste rules["colors"]) peut avoir des variantes, écrites autrement sur les factures
# (rules["color_variants"] : {"Grey": ["Gray", "Gris"]}) et une étiquette pour les Tags (rules["color_tags"] :
# {"Grey": "Gris"} ; absente = la couleur du titre). Sans variantes, chaque couleur est lue et écrite telle quelle.
def color_reads(rules: dict) -> list[str]:
    """Toutes les écritures reconnues : couleurs du titre puis leurs variantes (sans doublon, casse ignorée)."""
    out: dict[str, str] = {}
    for c in [*rules.get("colors", []), *(v for vs in (rules.get("color_variants") or {}).values() for v in as_list(vs))]:
        if _clean(c):
            out.setdefault(_fold(c), _clean(c))
    return list(out.values())


def color_aliases(rules: dict) -> dict[str, str]:
    """Écriture repliée (_fold) -> couleur du titre. La couleur du titre l'emporte sur une variante de même écriture."""
    out: dict[str, str] = {}
    for title, variants in (rules.get("color_variants") or {}).items():
        for v in as_list(variants):
            if _clean(v):
                out.setdefault(_fold(v), _clean(title))
    out.update({_fold(c): _clean(c) for c in rules.get("colors", []) if _clean(c)})
    return out


def color_tag(color: str, rules: dict) -> str:
    """Étiquette couleur des Tags : celle de la couleur du titre, sinon la couleur elle-même ("" si désactivée)."""
    if not _clean(color) or not rules.get("color_tag", True):
        return ""
    tags = {_fold(k): _clean(v) for k, v in (rules.get("color_tags") or {}).items() if _clean(v)}
    return tags.get(_fold(color), _clean(color))


def merged_colors(products: list) -> dict[str, list[str]]:
    """Couleurs du titre obtenues à partir d'une autre écriture : {"Grey": ["Gray", "Grey"]} (aperçu de l'étape 2).

    Seules les couleurs réécrites sont listées (« GREY » lu pour « Grey » n'est pas une réécriture)."""
    reads: dict[str, dict[str, str]] = {}
    for p in products:
        if p.color and p.color_read:
            reads.setdefault(p.color, {}).setdefault(_fold(p.color_read), p.color_read)
    return {c: list(r.values()) for c, r in reads.items() if any(k != _fold(c) for k in r)}


def column_color(color: str, description: str, colors: list[str],
                 aliases: Optional[dict[str, str]] = None) -> tuple[str, str, Optional[str]]:
    """Couleur lue dans la colonne « Couleur » du modèle (prioritaire, jamais devinée).

    Retourne (couleur du titre, description sans cette couleur, alerte ou None). Écrite comme dans la liste des couleurs
    si elle y figure (« BLACK » -> « Black ») ; sinon gardée telle quelle (casse de titre si tout en majuscules) avec une
    alerte. Retirée de la désignation (occurrence la plus à droite) pour ne pas apparaître deux fois dans le titre.
    `aliases` (color_aliases) : une variante est écrite comme sa couleur du titre (« GRAY » -> « Grey ») et toute
    écriture de ce groupe est retirée de la désignation.
    """
    aliases = aliases or {}
    raw = _clean(color)
    known = next((c for c in colors if _fold(c) == _fold(raw)), None)
    known = aliases.get(_fold(raw), known)
    problem = None
    if known is None:
        known = raw.title() if raw.isupper() else raw
        problem = (f"Couleur « {known} » (colonne Couleur) absente de la liste des couleurs : acceptée telle quelle. "
                   "Ajoutez-la dans Paramètres Shopify → Données métier → « ✂️ Mots du titre » → 🎨 Couleurs, comme nouvelle "
                   "couleur ou comme variante d'une couleur existante (colonne « Aussi écrite sur les factures », "
                   "ex. « GRY » sur la ligne Grey), pour la reconnaître aussi dans les désignations.")
    group = {c for c in colors if aliases.get(_fold(c), c) == known}  # toutes les écritures de la même couleur
    found = [m for phrase in {raw, known, *group} for m in _phrase_re(phrase).finditer(description)]
    if not found:
        return known, description, problem
    m = max(found, key=lambda m: (m.end(), m.end() - m.start()))
    return known, _clean(description[: m.start()] + " " + description[m.end():]), problem


def unknown_colors(values: list[str], colors: list[str]) -> list[str]:
    """Couleurs lues (colonne Couleur) absentes de la liste des couleurs, sans doublon, dans l'ordre de lecture."""
    known = {_fold(c) for c in colors}
    return list(dict.fromkeys(_clean(v) for v in values if _clean(v) and _fold(_clean(v)) not in known))


def _title_color(item: LineItem, text: str, rules: dict, warnings: list[str]) -> tuple[str, str, str]:
    """(couleur de fin de titre, reste de la désignation, couleur lue) : colonne Couleur du modèle, sinon couleur de
    la désignation. Une variante est écrite comme sa couleur du titre (« Gray » -> « Grey »)."""
    colors, aliases = color_reads(rules), color_aliases(rules)
    if not _clean(item.color):  # colonne vide (ou « - ») : comportement des modèles sans colonne Couleur
        read, rest = detect_color(text, colors)
        return aliases.get(_fold(read), read), rest, read
    color, rest, problem = column_color(item.color, text, colors, aliases)
    if problem:
        warnings.append(problem)
    return color, rest, _clean(item.color)


def remove_words(description: str, words: list[str]) -> str:
    """Retire les mots parasites des titres (« (EU) », « ADULT »…)."""
    for word in sorted((w for w in words if w.strip()), key=len, reverse=True):
        description = _phrase_re(word.strip()).sub(" ", description)
    return _clean(description)


def _pop_token(tokens: list[str], predicate) -> Optional[str]:
    """Retire et retourne le dernier token satisfaisant predicate."""
    for idx in range(len(tokens) - 1, -1, -1):
        if predicate(tokens[idx]):
            return tokens.pop(idx)
    return None


def as_list(value) -> list[str]:
    """Collection(s) associée(s) : texte seul (ancien format) ou liste."""
    if not value:
        return []
    return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def product_tags(type_key: str, brand: str, collections: dict, color_tag: str = "") -> tuple[list[str], list[str]]:
    """(tags, alertes) : « nouveautés » + collections du type + collections de la marque, uniquement celles autorisées,
    puis l'étiquette couleur (`color_tag`, ex. « Gris ») si elle n'y est pas déjà (casse ignorée)."""
    allowed = set(collections.get("allowed", []))
    wanted = as_list(collections.get("by_type_key", {}).get(type_key)) if type_key else []
    by_brand = {k.lower(): v for k, v in collections.get("by_brand", {}).items()}
    wanted += as_list(by_brand.get(brand.lower())) if brand else []
    tags, warnings = [TAG_NEW], []
    for coll in wanted:
        if coll not in allowed:
            continue
        if "," in coll:  # Shopify sépare les tags par des virgules : la collection serait coupée en deux
            warnings.append(f"Collection « {coll} » non ajoutée : son nom contient une virgule (impossible en tag)")
        elif coll not in tags:
            tags.append(coll)
    color_tag = _clean(color_tag)
    if "," in color_tag:  # même règle que les collections
        warnings.append(f"Étiquette couleur « {color_tag} » non ajoutée : elle contient une virgule (impossible en tag)")
    elif color_tag and _fold(color_tag) not in {_fold(t) for t in tags}:
        tags.append(color_tag)
    return tags, warnings


def _line_rule(description: str, rules: dict, default_type: str = "") -> Optional[dict]:
    """Famille de la ligne, reconnue comme dans normalize_item (mots ignorés, puis marque retirée, puis type)."""
    remaining = detect_brand(remove_words(description, rules.get("title_ignore", [])), rules.get("brands", []))[1]
    rule = detect_type(remaining, rules["product_types"])[0]
    if rule is None and default_type:
        rule = next((r for r in rules["product_types"] if r["type_key"] == default_type), None)
    return rule


def board_widths(items: list[LineItem], rules: dict, default_type: str = "") -> list[LineItem]:
    """Étape 2 : colonne Taille préremplie avec la largeur de la dimension « 8.125 X 31.7 » (telle qu'écrite), pour les
    familles de variante « deck » seulement ; les autres familles ne sont pas touchées. Lignes copiées, `items` intact."""
    out = []
    for item in items:
        rule = None if _clean(item.size) else _line_rule(item.description, rules, default_type)
        width = board_dimension(item.description)[0] if rule and rule["kind"] == "deck" else ""
        out.append(replace(item, size=width) if width else item)
    return out


def normalize_item(
    item: LineItem,
    rules: dict,
    type_mapping: dict[str, str],
    collections: dict,
    coef: float,
    tva_pct: float,
    size_system: str = "",
    size_chart: str = "",
    charts: Optional[Charts] = None,
    fallback_price: bool = False,
    default_vendor: str = "",
    default_type: str = "",
) -> Product:
    """Ligne de facture -> variante Shopify.

    `size_system` = système des tailles du document (« US », « UK » ; vide = déjà FR/EU) ; la taille est alors
    convertie avec le tableau du type de produit (`size_chart` de la règle), à défaut `size_chart` (celui du modèle).
    `fallback_price` : sans prix public TTC sur la facture, calculer un prix (coût × coef × TVA). Désactivé par
    défaut : un prix absent de la facture reste vide (jamais inventé).
    `default_vendor` / `default_type` (réglages du modèle fournisseur) : utilisés seulement si la désignation ne
    contient ni marque ni type reconnus (ex. fournisseur qui est lui-même la marque, fournisseur de chaussures).
    """
    warnings = list(item.warnings)
    description = remove_words(item.description, rules.get("title_ignore", []))
    brand, remaining = detect_brand(description, rules.get("brands", []))
    if not brand and default_vendor:
        brand = default_vendor
    elif not brand:
        warnings.append(("Marque non reconnue : le champ Vendor sera vide. Ajoutez la marque dans Paramètres Shopify → Données métier → « 🏷️ Marques » "
                         "(onglet brands du Sheet), ou renseignez la « marque par défaut » du modèle fournisseur. Vous pouvez aussi la choisir à l'étape 3."))

    rule, remaining = detect_type(remaining, rules["product_types"])
    if rule is None and default_type:
        rule = next((r for r in rules["product_types"] if r["type_key"] == default_type), None)
    kind = rule["kind"] if rule else "other"
    type_key = rule["type_key"] if rule else ""
    label = rule["label"] if rule else ""
    if not rule:
        warnings.append(("Type de produit non reconnu : aucun mot d'une famille de « 👕 Familles de produits » (onglet product_types) n'apparaît dans la désignation. "
                     "Ajoutez le mot qui désigne ce produit (ex. « hoodie ») à la bonne famille, ou choisissez le Type à l'étape 3."))
    product_type = type_mapping.get(type_key, "") if type_key else ""
    if rule and not product_type:
        warnings.append((f"Type Shopify vide : le produit est reconnu comme « {label or type_key} », mais la fiche de cette famille "
                       f"(« 👕 Familles de produits », onglet type_mapping, code « {type_key} ») n'a pas de Type Shopify. Saisissez-y le nom EXACT "
                       "du Product Type de votre boutique (ex. « Chaussures »), ou choisissez-le à l'étape 3."))

    tokens = remaining.split()
    opt = {"n1": "", "v1": "", "n2": "", "v2": ""}
    color, color_read = "", ""  # roues : pas de couleur
    tail_parts: list[str] = []

    if kind == "deck":
        # « 8.125 X 31.7 », « 31.7 x 8.125 » : dimension retirée du titre ; la largeur devient la variante, la longueur est ignorée
        width, _, rest, ambiguous = board_dimension(" ".join(tokens))
        tokens = rest.split()
        if not width and not ambiguous:  # largeur seule : « Deck Logo 8.25 »
            width = _pop_token(tokens, lambda t: bool(DECK_WIDTH_RE.match(t)))
        # « 8.125 X 31.7 » : la longueur suit la largeur ; seule la largeur est gardée (en variante et en fin de titre)
        tokens = _clean(re.sub(r"(?<![A-Za-z0-9])[xX]\s*\d{2}(?:[.,]\d+)?(?:\"|in)?(?![A-Za-z0-9])", " ", " ".join(tokens))).split()
        if board_width_ok(item.size):  # colonne Taille de l'étape 2 (préremplie ou corrigée) : prioritaire
            width = item.size
        elif _clean(item.size):
            warnings.append(f"Taille « {_clean(item.size)} » ignorée : ce n'est pas une largeur de planche en pouces (ex. 8.25). "
                            "Corrigez-la dans la colonne Taille à l'étape 2.")
        if width:
            w = deck_width(re.match(r"[\d.,]+", width).group(0))
            opt.update(n1="Largeur", v1=w)  # la largeur est une variante : plus dans le titre
        elif ambiguous:  # plusieurs dimensions : rien n'est choisi
            warnings.append(ambiguous)
        else:
            warnings.append("Largeur de planche non trouvée : la désignation ne contient ni dimension (ex. 8.25 x 32) ni largeur "
                            "(ex. 8.25). Saisissez la largeur en pouces dans la colonne Taille à l'étape 2 (ex. 8.25) : elle "
                            "devient l'option Largeur du CSV. Rien n'est deviné.")
        color, rest, color_read = _title_color(item, " ".join(tokens), rules, warnings)
        if color:
            tokens = rest.split()
            tail_parts.append(color)
    elif kind == "wheel":
        hard = _pop_token(tokens, lambda t: bool(WHEEL_HARDNESS_RE.match(t)))
        diam = _pop_token(tokens, lambda t: bool(WHEEL_DIAMETER_RE.match(t)))
        if hard and diam:
            opt.update(n1="Dureté", v1=hard.upper(), n2="Diamètre", v2=diam.lower())
            tail_parts += [diam.upper(), hard.upper()]  # titre : DIAMÈTRE puis DURETÉ (ex. 52MM - 95A)
        else:
            warnings.append("Dureté ou diamètre de roue non trouvés dans la désignation (ex. 52MM 99A) : complétez les options à l'étape 3.")
    else:
        eu = EU_SIZE_RE.search(" ".join(tokens)) if not item.size else None
        if item.size:  # taille donnée par la facture (colonne « Taille / Quantité ») : pas de devinette
            opt.update(n1="Taille", v1=item.size)
        elif eu:  # « Slides Mens Drift 42 EU » : la pointure est une variante, pas une partie du nom
            opt.update(n1="Taille", v1=f"{eu.group(1)} EU")
            tokens = _clean(EU_SIZE_RE.sub(" ", " ".join(tokens), count=1)).split()
        else:
            numeric_ok = kind in rules.get("sized_numeric_kinds", [])
            size_tok = _pop_token(
                tokens,
                lambda t: normalize_size(t) is not None or (numeric_ok and bool(NUMERIC_SIZE_RE.match(t))),
            )
            if size_tok:
                opt.update(n1="Taille", v1=normalize_size(size_tok) or size_tok)
        if opt["v1"]:  # taille étrangère (US…) -> équivalent français
            chart = (rule or {}).get("size_chart") or size_chart
            opt["v1"], problem = convert_size(opt["v1"], size_system, chart, charts or {})
            if problem:
                warnings.append(problem)
        color, rest, color_read = _title_color(item, " ".join(tokens), rules, warnings)
        if color:
            tokens = rest.split()
            tail_parts.append(color)

    core = _clean(" ".join(tokens))
    if core.isupper():
        core = core.title()
    if not core:
        warnings.append("Titre sans nom d'article : la désignation ne contient que la marque, le type et la couleur. Complétez le nom à l'étape 2 (colonne Description).")

    # Titres : roues « MARQUE Wheels - Nom - DIAMÈTRE - DURETÉ » ; planches « MARQUE Board - Nom - Couleur » ;
    # tous les autres « MARQUE - Type - Nom - Couleur ».
    if kind in ("wheel", "deck"):
        head = [" ".join(p for p in (brand, label or ("Wheels" if kind == "wheel" else "Board")) if p)]
    else:
        head = [p for p in (brand, label) if p]
    title = " - ".join([*head, *(p for p in (core, *tail_parts) if p)])

    cost = item.unit_price_net if item.unit_price_net is not None else item.unit_price_gross
    if cost is None:
        warnings.append("Coût absent : aucun prix d'achat lu sur cette ligne. Corrigez-le à l'étape 2 (colonne PU Net ou PU HT).")
    if item.public_price is not None:
        price = round(item.public_price, 2)
    elif fallback_price and cost is not None:
        price = round(cost * coef * (1 + tva_pct / 100), 2)
        warnings.append("Prix public absent : prix calculé (coût × coef × TVA)")
    else:
        price = None
        warnings.append(("Prix de vente laissé vide : la facture n'indique pas de prix public TTC. Saisissez-le à l'étape 2 (colonne « Prix public TTC »), "
                         "ou à l'étape 3 (colonne Price). Option : activer le prix calculé dans Paramètres Shopify → Réglages de conversion."))

    tags, tag_warnings = product_tags(type_key, brand, collections, color_tag(color, rules))
    warnings += tag_warnings

    return Product(
        title=title,
        handle=slugify(title),
        vendor=brand,
        product_type=product_type,
        type_key=type_key,
        kind=kind,
        tags=", ".join(tags),
        sku=item.sku,
        barcode=item.barcode,
        price=price,
        cost=round(cost, 2) if cost is not None else None,
        qty=item.qty,
        weight_g=WEIGHT_DECK_G if kind == "deck" else WEIGHT_NORMAL_G,
        option1_name=opt["n1"],
        option1_value=opt["v1"],
        option2_name=opt["n2"],
        option2_value=opt["v2"],
        warnings=warnings,
        color=color,
        color_read=color_read,
    )
