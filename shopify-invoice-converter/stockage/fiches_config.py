"""Fiches de la configuration métier (Paramètres Shopify → Données métier) : une vue « une fiche par famille de
produits / une ligne par marque » sur les documents de stockage, et la décomposition inverse à l'enregistrement.

Le format de stockage ne change pas : product_rules, product_type_mapping, collections, size_conversions et
supplier_formats gardent leurs clés et leurs onglets. Une fiche regroupe seulement ce qui concerne une famille
(mots, mot du titre, variantes, Type Shopify, collections, tableau de tailles) ou une marque (collections).
Ce qui n'a pas été modifié est rendu tel quel (ordre, valeur texte ou liste, réglages orphelins, _comment).

Module pur (sans Streamlit) : l'affichage est dans interface/editeur_config.py.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field, replace
from typing import Optional

from converter.models import LineItem
from converter.normalizer import _fold, _phrase_re, as_list, normalize_item, slugify
from converter.sizes import chart_names

from .sources import DEFAULT_COLOR_LABELS, VALID_KINDS

# Écrans de Données métier (repris dans les messages de santé de la configuration)
SCREEN_FAMILIES = "👕 Familles de produits"
SCREEN_BRANDS = "🏷️ Marques"
SCREEN_COLLECTIONS = "🛍️ Collections Shopify"
SCREEN_SIZES = "📏 Tableaux de tailles"
SCREEN_WORDS = "✂️ Mots du titre"

# « Variantes créées » en langage courant (le code est ce qui est enregistré), dans l'ordre affiché.
# Un nouveau code exige aussi VALID_KINDS (sources.py) et une branche dans normalizer.normalize_item.
KIND_CHOICES = {
    "apparel": "Taille en lettres ou en chiffres — S, M, L… ou 28, 30…",
    "cap": "Taille en lettres — S/M, L/XL…",
    "deck": "Largeur de planche — 8.25… (titre « Marque Board - … »)",
    "wheel": "Dureté + diamètre de roue — 99A, 52mm (titre « Marque Wheels - … »)",
    "other": "Pas de variante, sauf si la facture indique une taille — S, M… ou « 42 EU »",
}
assert set(KIND_CHOICES) == set(VALID_KINDS)  # garde-fou : chaque code a son libellé

# Gravité d'un point de contrôle : une erreur bloque l'enregistrement, une alerte non
ERROR, WARNING = "error", "warning"


@dataclass
class Problem:
    level: str  # ERROR ou WARNING
    message: str


@dataclass
class Family:
    """Une famille de produits : la règle de product_types + son Type Shopify + ses collections."""

    type_key: str  # code interne : généré à la création, jamais modifié ensuite (vide = pas encore enregistrée)
    label: str = ""  # mot écrit dans le titre (ex. T-Shirt)
    keywords: list[str] = field(default_factory=list)  # « +mot » : reconnaît sans retirer du titre
    kind: str = "other"
    size_chart: str = ""
    shopify_type: str = ""
    collections: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        """Nom affiché : le mot du titre, à défaut le premier mot qui la reconnaît, à défaut le code."""
        return self.label or (self.keywords[0].lstrip("+") if self.keywords else "") or self.type_key or "(sans nom)"


@dataclass
class BrandRow:
    """Une marque : sa présence dans la liste brands et ses collections (by_brand)."""

    name: str
    collections: list[str] = field(default_factory=list)
    detected: bool = True  # cherchée dans les désignations (liste brands) ; sinon marque fixée par un modèle fournisseur
    key: str = ""  # clé d'origine dans by_brand (vide = pas de collection enregistrée)


# ----------------------------- Saisie -----------------------------
def parse_keywords(text: str) -> list[str]:
    """« Tee, T-Shirt ,, +Half Cab » -> ["tee", "t-shirt", "+half cab"] (comme l'ancien tableau et le Google Sheet)."""
    return [k for k in (p.strip().lower() for p in str(text or "").split(",")) if k]


def new_type_key(name: str, existing) -> str:
    """Code d'une nouvelle famille, tiré de son nom : « T-Shirt » -> « t-shirt » ; « hoodie-2 » si déjà pris."""
    base = slugify(name) or "famille"
    taken = {str(k).lower() for k in existing}
    key, n = base, 2
    while key in taken:
        key, n = f"{base}-{n}", n + 1
    return key


def _same_list(a, b) -> bool:
    return list(a or []) == list(b or [])


def _stored(values: list[str]):
    """Valeur enregistrée d'une association à des collections : texte seul pour une, liste sinon (comme avant)."""
    return values[0] if len(values) == 1 else list(values)


# ----------------------------- Familles <-> documents -----------------------------
def families_from_docs(rules: dict, mapping: dict, collections: dict) -> list[Family]:
    """Regroupe product_types, le Type Shopify (mapping) et les collections par type, dans l'ordre de détection."""
    by_type = collections.get("by_type_key", {}) or {}
    return [
        Family(
            type_key=str(r.get("type_key", "")),
            label=str(r.get("label", "") or ""),
            keywords=[str(k) for k in r.get("keywords", [])],
            kind=str(r.get("kind", "") or ""),
            size_chart=str(r.get("size_chart", "") or ""),
            shopify_type=str(mapping.get(r.get("type_key", "")) or ""),
            collections=as_list(by_type.get(r.get("type_key", ""))),
        )
        for r in rules.get("product_types", [])
    ]


def _rule(f: Family, original: Optional[dict]) -> dict:
    """Règle product_types d'une famille ; la règle d'origine est reprise telle quelle si rien n'a changé."""
    if original is not None and families_from_docs({"product_types": [original]}, {}, {})[0] == replace(
            f, shopify_type="", collections=[]):
        return original
    rule = dict(original or {})  # garde l'ordre des clés et d'éventuelles clés inconnues
    rule.update(keywords=list(f.keywords), type_key=f.type_key, kind=f.kind, label=f.label)
    if f.size_chart:
        rule["size_chart"] = f.size_chart
    else:
        rule.pop("size_chart", None)
    if original is None:  # nouvelle règle : ordre des clés du fichier livré
        rule = {k: rule[k] for k in ("keywords", "type_key", "kind", "label", "size_chart") if k in rule}
    return rule


def docs_from_families(families: list[Family], rules: dict, mapping: dict, collections: dict) -> tuple[dict, dict, dict]:
    """Décomposition inverse : (product_rules, product_type_mapping, collections) à enregistrer.

    Les familles disparues perdent aussi leur Type Shopify et leurs collections (sans effet sans la famille).
    Les familles nouvelles reçoivent une entrée de Type Shopify, même vide (signalée par la santé de la config).
    Tout le reste des documents (autres clés, réglages orphelins, ordre) est conservé.
    """
    rules, mapping, collections = copy.deepcopy(rules), copy.deepcopy(mapping), copy.deepcopy(collections)
    old_rules = {r.get("type_key", ""): r for r in rules.get("product_types", [])}
    old = {f.type_key: f for f in families_from_docs(rules, mapping, collections)}
    keys = {f.type_key for f in families}
    gone = set(old) - keys

    rules["product_types"] = [_rule(f, old_rules.get(f.type_key)) for f in families]

    # Type Shopify : valeurs d'origine gardées si inchangées, nouvelles familles ajoutées à la fin
    new_mapping = {k: v for k, v in mapping.items() if k not in gone}
    for f in families:
        if f.type_key not in old or old[f.type_key].shopify_type != f.shopify_type:
            new_mapping[f.type_key] = f.shopify_type

    # Collections par type : même principe ; une famille sans collection n'a pas d'entrée
    by_type = {k: v for k, v in (collections.get("by_type_key", {}) or {}).items() if k not in gone}
    for f in families:
        if _same_list(as_list(by_type.get(f.type_key)), f.collections):
            continue
        if f.collections:
            by_type[f.type_key] = _stored(f.collections)
        else:
            by_type.pop(f.type_key, None)
    if "by_type_key" in collections or by_type:
        collections["by_type_key"] = by_type
    return rules, new_mapping, collections


def upsert_family(families: list[Family], family: Family) -> list[Family]:
    """Remplace la famille de même code, ou ajoute la nouvelle à la fin (code généré depuis son nom)."""
    if family.type_key and any(f.type_key == family.type_key for f in families):
        return [family if f.type_key == family.type_key else f for f in families]
    key = family.type_key or new_type_key(family.name, [f.type_key for f in families])
    return [*families, replace(family, type_key=key)]


def remove_family(families: list[Family], type_key: str) -> list[Family]:
    return [f for f in families if f.type_key != type_key]


def move_family(families: list[Family], type_key: str, delta: int) -> list[Family]:
    """Monte (delta = -1) ou descend (+1) une famille dans l'ordre de détection ; inchangé au bord de la liste."""
    out = list(families)
    i = next((n for n, f in enumerate(out) if f.type_key == type_key), None)
    j = (i or 0) + delta
    if i is None or not 0 <= j < len(out):
        return out
    out[i], out[j] = out[j], out[i]
    return out


# ----------------------------- Contrôles des familles -----------------------------
def keyword_conflicts(families: list[Family]) -> dict[str, list[str]]:
    """Mots qui ne feront jamais reconnaître leur famille : une famille placée plus haut a un mot contenu dedans.

    Ex. « hood tee » (famille Hoodie, 4ᵉ) contient « tee » (famille T-Shirt, 3ᵉ) : T-Shirt l'emporte toujours.
    Retourne {code de la famille masquée: [messages]}.
    """
    out: dict[str, list[str]] = {}
    for j, later in enumerate(families):
        for kw in later.keywords:
            phrase = kw.lstrip("+").strip()
            if not phrase:
                continue
            for earlier in families[:j]:
                hit = next((e.lstrip("+").strip() for e in earlier.keywords
                            if e.lstrip("+").strip() and _phrase_re(e.lstrip("+").strip()).search(phrase)), None)
                if hit:
                    what = f"« {phrase} » est aussi un mot" if hit.lower() == phrase.lower() else f"« {phrase} » contient « {hit} »"
                    out.setdefault(later.type_key, []).append(
                        f"{what} de la famille {earlier.name}, placée plus haut : ce mot ne fera jamais reconnaître "
                        f"{later.name}. Montez {later.name} au-dessus de {earlier.name}, ou retirez le mot.")
                    break
    return out


def family_problems(family: Family, families: list[Family], allowed: list[str], charts: list[str]) -> list[Problem]:
    """Points à corriger dans une fiche (erreurs bloquantes d'abord). `families` = les familles enregistrées."""
    placed = upsert_family(families, family)  # la fiche à sa place (à la fin si nouvelle)
    me = next(f for f in placed if f.type_key == family.type_key) if family.type_key else placed[-1]
    others = [f for f in placed if f is not me]
    problems: list[Problem] = []
    if not family.keywords:
        problems.append(Problem(ERROR, "Indiquez au moins un mot qui fait reconnaître la famille (ex. « tee, t-shirt »)."))
    if family.kind not in VALID_KINDS:
        problems.append(Problem(ERROR, f"Choisissez les variantes créées (valeur actuelle « {family.kind} » inconnue)."))
    if family.label and any(f.label.lower() == family.label.lower() for f in others):
        problems.append(Problem(WARNING, f"Une autre famille s'écrit déjà « {family.label} » dans le titre."))
    unknown = [c for c in family.collections if c not in allowed]
    if unknown:
        problems.append(Problem(ERROR, f"Collection(s) absente(s) de « {SCREEN_COLLECTIONS} » : {', '.join(unknown)}. "
                                       "Ajoutez-la d'abord à la liste, ou retirez-la."))
    if family.size_chart and family.size_chart.lower() not in {c.lower() for c in charts}:
        problems.append(Problem(WARNING, f"Le tableau de tailles « {family.size_chart} » n'existe pas (ou plus) : "
                                         f"créez-le dans « {SCREEN_SIZES} » ou choisissez-en un autre."))
    problems += [Problem(WARNING, m) for m in keyword_conflicts(placed).get(me.type_key, [])]
    if not family.shopify_type.strip():
        problems.append(Problem(WARNING, "Type Shopify manquant : la colonne Type du CSV restera vide pour cette famille."))
    return sorted(problems, key=lambda p: p.level != ERROR)


def templates_using_family(formats_doc: dict) -> dict[str, list[str]]:
    """{code de famille: [modèles fournisseurs qui l'utilisent comme « type si non reconnu »]}."""
    out: dict[str, list[str]] = {}
    for f in formats_doc.get("formats", []):
        if f.get("default_type"):
            out.setdefault(str(f["default_type"]), []).append(str(f.get("name", "")))
    return out


# ----------------------------- Marques <-> documents -----------------------------
def brands_from_docs(rules: dict, collections: dict) -> list[BrandRow]:
    """Une ligne par marque de la liste, puis une par marque qui n'a que des collections (fixée par un modèle)."""
    by_brand = collections.get("by_brand", {}) or {}
    used: set[str] = set()
    rows: list[BrandRow] = []
    for b in rules.get("brands", []):
        # même recherche que product_tags : sans tenir compte des majuscules, l'orthographe exacte d'abord
        key = b if b in by_brand and b not in used else next(
            (k for k in by_brand if k.lower() == b.lower() and k not in used), "")
        if key:
            used.add(key)
        rows.append(BrandRow(name=b, collections=as_list(by_brand.get(key)) if key else [], detected=True, key=key))
    rows += [BrandRow(name=k, collections=as_list(v), detected=False, key=k) for k, v in by_brand.items() if k not in used]
    return rows


def docs_from_brands(rows: list[BrandRow], rules: dict, collections: dict) -> tuple[dict, dict]:
    """Décomposition inverse : (product_rules, collections). Ordre et valeurs inchangés conservés tels quels."""
    rules, collections = copy.deepcopy(rules), copy.deepcopy(collections)
    brands = [r.name for r in rows if r.detected and r.name]
    if "brands" in rules or brands:
        rules["brands"] = brands
    old = collections.get("by_brand", {}) or {}
    by_key = {r.key: r for r in rows if r.key}
    by_brand: dict = {}
    for k, v in old.items():  # entrées d'origine, à leur place
        r = by_key.get(k)
        if r is None or not r.name:
            continue
        key = k if r.name.lower() == k.lower() else r.name  # clé d'origine gardée si la marque n'est pas renommée
        if _same_list(as_list(v), r.collections):
            by_brand[key] = v
        elif r.collections:
            by_brand[key] = _stored(r.collections)
    for r in rows:  # nouvelles associations
        if not r.key and r.collections:
            by_brand[r.name] = _stored(r.collections)
    if "by_brand" in collections or by_brand:
        collections["by_brand"] = by_brand
    return rules, collections


def brand_problems(rows: list[BrandRow], allowed: list[str]) -> list[Problem]:
    problems: list[Problem] = []
    seen: set[str] = set()
    for n, r in enumerate(rows, start=1):
        if not r.name:
            if r.collections:
                problems.append(Problem(ERROR, f"Ligne {n} : nom de la marque manquant."))
            continue
        if r.name.lower() in seen:
            problems.append(Problem(ERROR, f"Marque « {r.name} » en double."))
        seen.add(r.name.lower())
        unknown = [c for c in r.collections if c not in allowed]
        if unknown:
            problems.append(Problem(ERROR, f"{r.name} : collection(s) absente(s) de « {SCREEN_COLLECTIONS} » : {', '.join(unknown)}."))
        if not r.detected and not r.collections and not r.key:
            problems.append(Problem(WARNING, f"{r.name} : ni cherchée dans les désignations, ni associée à une collection : "
                                             "la ligne sera supprimée."))
    return problems


# ----------------------------- Liste des collections -----------------------------
def collection_usage(rules: dict, collections: dict) -> dict[str, list[str]]:
    """{collection: [« famille T-Shirt », « marque Santa Cruz »…]} : qui l'ajoute en tag."""
    out: dict[str, list[str]] = {}
    names = {f.type_key: f.name for f in families_from_docs(rules, {}, collections)}
    for k, v in (collections.get("by_type_key", {}) or {}).items():
        for c in as_list(v):
            out.setdefault(c, []).append(f"famille {names.get(k, k)}")
    for k, v in (collections.get("by_brand", {}) or {}).items():
        for c in as_list(v):
            out.setdefault(c, []).append(f"marque {k}")
    return out


def apply_collection_list(pairs: list[tuple[str, str]], collections: dict) -> tuple[dict, list[Problem]]:
    """Nouvelle liste de collections : pairs = (nom d'origine, nouveau nom), nom d'origine vide = ajoutée.

    Une collection renommée l'est aussi dans les familles et les marques ; une collection supprimée leur est retirée.
    """
    problems: list[Problem] = []
    allowed: list[str] = []
    renamed: dict[str, str] = {}
    for old, new in pairs:
        old, new = (old or "").strip(), (new or "").strip()
        if not new:
            continue
        if new in allowed:
            problems.append(Problem(ERROR, f"Collection « {new} » en double."))
            continue
        if "," in new:
            problems.append(Problem(WARNING, f"« {new} » contient une virgule : Shopify sépare les tags par des virgules, "
                                             "elle ne sera jamais ajoutée."))
        allowed.append(new)
        if old:
            renamed[old] = new
    removed = set(collections.get("allowed", [])) - set(renamed)

    def fix(mapping: dict) -> dict:
        out: dict = {}
        for k, v in mapping.items():
            values = as_list(v)
            # collections hors liste d'origine (sans effet) gardées telles quelles ; les autres suivent la liste
            new = [renamed.get(c, c) for c in values if c not in removed]
            if values and not new:
                continue  # toutes ses collections ont été supprimées
            out[k] = v if new == values else _stored(new)
        return out

    data = copy.deepcopy(collections)
    data["allowed"] = allowed
    for section in ("by_type_key", "by_brand"):
        if section in data:
            data[section] = fix(data.get(section) or {})
    return data, problems


# ----------------------------- Tableaux de tailles -----------------------------
def chart_usage(rules: dict, formats_doc: dict) -> dict[str, list[str]]:
    """{nom du tableau en minuscules: [« famille T-Shirt », « modèle Vans »…]}."""
    out: dict[str, list[str]] = {}
    for f in families_from_docs(rules, {}, {}):
        if f.size_chart:
            out.setdefault(f.size_chart.lower(), []).append(f"famille {f.name}")
    for t in formats_doc.get("formats", []):
        if t.get("size_chart"):
            out.setdefault(str(t["size_chart"]).lower(), []).append(f"modèle {t.get('name', '')}")
    return out


def rename_chart(old: str, new: str, sizes: dict, rules: dict, formats_doc: dict) -> tuple[dict, dict, dict, list[str]]:
    """Renomme un tableau de tailles partout : (size_conversions, product_rules, supplier_formats, erreurs)."""
    new = new.strip()
    if not new:
        return sizes, rules, formats_doc, ["Indiquez le nouveau nom du tableau."]
    if new.lower() != old.lower() and new.lower() in {c.lower() for c in chart_names(sizes)}:
        return sizes, rules, formats_doc, [f"Un tableau « {new} » existe déjà."]
    same = lambda v: str(v or "").lower() == old.lower()  # noqa: E731 (noms de tableaux : sans tenir compte des majuscules)
    sizes, rules, formats_doc = copy.deepcopy(sizes), copy.deepcopy(rules), copy.deepcopy(formats_doc)
    for r in sizes.get("charts", []):
        if same(r.get("chart")):
            r["chart"] = new
    for r in rules.get("product_types", []):
        if same(r.get("size_chart")):
            r["size_chart"] = new
    for t in formats_doc.get("formats", []):
        if same(t.get("size_chart")):
            t["size_chart"] = new
    return sizes, rules, formats_doc, []


# ----------------------------- Mots du titre -----------------------------
def word_list_conflicts(colors: list[str], ignored: list[str]) -> list[str]:
    """Mots présents dans les deux listes : supprimés avant d'être lus comme couleur."""
    ign = {w.lower() for w in ignored}
    return [c for c in colors if c.lower() in ign]


# ----------------------------- 🎨 Couleurs regroupées -----------------------------
@dataclass
class ColorRow:
    """Une couleur écrite dans le titre, ses autres écritures sur les factures et son étiquette des Tags."""

    color: str  # couleur écrite dans le titre (ex. Grey)
    variants: list[str] = field(default_factory=list)  # aussi écrite sur les factures (ex. Gray, Gris)
    tag: str = ""  # étiquette boutique (vide = la couleur elle-même)


# Choix « pas d'étiquette particulière » de la liste déroulante (une cellule vide s'y afficherait « None »)
TAG_AS_COLOR = "(couleur du titre)"


# Synonymes évidents pour la proposition de regroupement : couleur du titre (anglais) -> (autres écritures,
# étiquette française grand public). Ne sert qu'à PROPOSER : rien n'est enregistré sans l'accord de l'utilisateur.
COLOR_SYNONYMS: dict[str, tuple[list[str], str]] = {
    "Black": (["Noir", "BLK"], "Noir"),
    "White": (["Blanc", "WHT"], "Blanc"),
    "Grey": (["Gray", "Gris", "GRY"], "Gris"),
    "Red": (["Rouge"], "Rouge"),
    "Blue": (["Bleu"], "Bleu"),
    "Navy": (["Bleu Marine", "Marine", "NVY"], "Bleu marine"),
    "Green": (["Vert"], "Vert"),
    "Olive": (["Kaki"], "Kaki"),
    "Yellow": (["Jaune"], "Jaune"),
    "Orange": ([], "Orange"),
    "Brown": (["Marron"], "Marron"),
    "Beige": ([], "Beige"),
    "Cream": (["Crème", "Creme"], "Crème"),
    "Natural": (["Naturel", "Écru", "Ecru"], "Écru"),
    "Pink": (["Rose"], "Rose"),
    "Purple": (["Violet"], "Violet"),
    "Multi": (["Multicolore", "Multicolor"], "Multicolore"),
}


def color_rows_from_rules(rules: dict) -> list[ColorRow]:
    """Vue « une ligne par couleur du titre » de la liste des couleurs, de leurs variantes et de leurs étiquettes."""
    variants, tags = rules.get("color_variants") or {}, rules.get("color_tags") or {}
    return [ColorRow(c, as_list(variants.get(c)), str(tags.get(c) or "")) for c in rules.get("colors", [])]


def rules_from_color_rows(rows: list[ColorRow], rules: dict) -> dict:
    """Décomposition inverse : copie de `rules` avec colors, color_variants et color_tags (clés vides retirées)."""
    out = {k: v for k, v in rules.items() if k not in ("color_variants", "color_tags")}
    out["colors"] = [r.color for r in rows]
    variants = {r.color: list(r.variants) for r in rows if r.variants}
    tags = {r.color: r.tag for r in rows if r.tag}
    if variants:
        out["color_variants"] = variants
    if tags:
        out["color_tags"] = tags
    return out


def color_labels(rules: dict) -> list[str]:
    """Étiquettes proposées dans la liste déroulante (réglage « Étiquettes couleur »)."""
    return list(rules.get("color_labels") or DEFAULT_COLOR_LABELS)


def color_problems(rows: list[ColorRow], labels: list[str], ignored: list[str]) -> list[Problem]:
    """Conflits (bloquants) et points à vérifier de la vue Couleurs.

    Bloquant : une même écriture dans deux lignes (ou deux fois dans une ligne), une virgule dans une étiquette.
    Alerte : étiquette absente de la liste proposée (« orpheline »), couleur aussi dans les Mots supprimés."""
    out: list[Problem] = []
    seen: dict[str, str] = {}  # écriture repliée -> couleur du titre de la 1ʳᵉ ligne qui la contient
    for r in rows:
        for written in [r.color, *r.variants]:
            key = _fold(written)
            if not key:
                continue
            if key in seen:
                where = "la même ligne" if seen[key] == r.color else f"la ligne « {seen[key]} »"
                out.append(Problem(ERROR, f"« {written} » est écrit deux fois (ligne « {r.color} » et {where}) : "
                                          "gardez-le à un seul endroit."))
            else:
                seen[key] = r.color
        if "," in r.tag:
            out.append(Problem(ERROR, f"Étiquette « {r.tag} » (ligne « {r.color} ») : pas de virgule, Shopify la couperait en deux."))
    known = {_fold(lab) for lab in labels}
    for r in rows:
        if r.tag and "," not in r.tag and _fold(r.tag) not in known:
            out.append(Problem(WARNING, f"Étiquette « {r.tag} » (ligne « {r.color} ») absente des étiquettes proposées : "
                                        "faute de frappe ? Ajoutez-la à la liste des étiquettes si elle est voulue."))
    reads = [w for r in rows for w in (r.color, *r.variants)]
    for word in word_list_conflicts(reads, ignored):
        out.append(Problem(WARNING, f"« {word} » est aussi dans les Mots supprimés : il est effacé avant d'être lu comme couleur."))
    return out


def _canonical(written: str) -> str:
    """Couleur du titre « évidente » d'une écriture (synonyme connu), "" si inconnue."""
    key = _fold(written)
    for color, (synonyms, _label) in COLOR_SYNONYMS.items():
        if key in {_fold(color), *(_fold(s) for s in synonyms)}:
            return color
    return ""


def color_hints(rows: list[ColorRow]) -> dict[str, str]:
    """Couleur seule qui ressemble à une autre ligne : {"Gray": "Grey"} (proposition, jamais appliquée d'office)."""
    by_canon: dict[str, list[ColorRow]] = {}
    for r in rows:
        canon = _canonical(r.color)
        if canon:
            by_canon.setdefault(canon, []).append(r)
    out: dict[str, str] = {}
    for canon, group in by_canon.items():
        if len(group) > 1:
            target = next((r for r in group if _fold(r.color) == _fold(canon)), group[0])
            out.update({r.color: target.color for r in group if r is not target})
    return out


def suggest_color_groups(rows: list[ColorRow]) -> tuple[list[ColorRow], list[str]]:
    """Proposition de regroupement des synonymes évidents (Gray, Gris -> Grey ; Noir -> Black) et d'étiquettes
    françaises pour les lignes qui n'en ont pas. Retourne (lignes proposées, changements lisibles) ; rien n'est
    enregistré ici. Les couleurs inconnues de la table des synonymes restent telles quelles."""
    hints = color_hints(rows)
    by_color = {r.color: r for r in rows}
    merged: dict[str, ColorRow] = {}
    changes: list[str] = []
    for r in rows:
        if r.color not in hints:
            merged[r.color] = ColorRow(r.color, list(r.variants), r.tag)
    for color, target in hints.items():
        src, dst = by_color[color], merged[target]
        for written in (src.color, *src.variants):
            if _fold(written) not in {_fold(v) for v in (dst.color, *dst.variants)}:
                dst.variants.append(written)
        dst.tag = dst.tag or src.tag
        changes.append(f"« {color} » devient une écriture de « {target} »")
    for row in merged.values():
        label = COLOR_SYNONYMS.get(_canonical(row.color), ([], ""))[1]
        if not row.tag and label:
            row.tag = label
            changes.append(f"Étiquette de « {row.color} » : {label}")
    return list(merged.values()), changes


def color_status(row: ColorRow, rows: list[ColorRow], problems: list[Problem]) -> str:
    """Colonne « État » de la vue Couleurs : ⛔ conflit, ⚠️ à vérifier, 💡 ressemble à une autre ligne, ✅ sinon."""
    mine = [p for p in problems if f"« {row.color} »" in p.message]
    if any(p.level == ERROR for p in mine):
        return "⛔ conflit"
    if mine:
        return "⚠️ à vérifier"
    hint = color_hints(rows).get(row.color)
    if hint:
        return f"💡 ressemble à {hint}"
    return "✅"


def color_example(row: ColorRow) -> str:
    """Colonne « Exemple » : fin de titre et étiquette obtenues."""
    return f"… - {row.color}  ·  Tags : …, {row.tag or row.color}"


# ----------------------------- Essai d'une désignation -----------------------------
@dataclass
class TryResult:
    family: str  # nom de la famille reconnue ("" = aucune)
    title: str
    vendor: str
    variant: str  # « Taille = M », « Largeur = 8.25 »…
    shopify_type: str
    tags: str
    warnings: list[str]
    color: str = ""  # couleur écrite dans le titre
    color_read: str = ""  # couleur telle que lue dans la désignation (« Gray » pour « Grey »)


def try_designation(text: str, rules: dict, mapping: dict, collections: dict) -> TryResult:
    """Ce que l'application fabrique d'une désignation, sans facture (tailles non converties, prix ignorés)."""
    p = normalize_item(LineItem(sku="", description=text, qty=1), rules, mapping, collections, 1.0, 0.0)
    names = {f.type_key: f.name for f in families_from_docs(rules, {}, {})}
    variant = " · ".join(f"{n} = {v}" for n, v in ((p.option1_name, p.option1_value), (p.option2_name, p.option2_value)) if n)
    # alertes sans objet hors facture (prix, coût)
    keep = [w for w in p.warnings if not w.startswith(("Prix de vente", "Coût absent"))]
    return TryResult(names.get(p.type_key, ""), p.title, p.vendor, variant, p.product_type, p.tags, keep,
                     p.color, p.color_read)
