"""Chargement de la configuration (JSON) et du template Shopify."""
from __future__ import annotations

import io
from pathlib import Path
from typing import Optional

import pandas as pd

from converter.formats import formats_from_doc
from converter.sizes import chart_names, validate_charts

from .fiches_config import (
    ERROR, SCREEN_BRANDS, SCREEN_COLLECTIONS, SCREEN_FAMILIES, SCREEN_SIZES, SCREEN_WORDS, color_labels, color_problems,
    color_rows_from_rules, families_from_docs, keyword_conflicts,
)
from . import records
from .sources import DEFAULT_OWN_IDENTIFIERS, DOC_FORMATS, DOC_RULES, DOC_SCORES, VALID_KINDS, ConfigStore, LocalJsonStore

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"
DEFAULT_TEMPLATE = BASE_DIR / "data" / "product_template.csv"
LOGO_DIR = BASE_DIR / "assets" / "logos"  # logos des fournisseurs (page d'accueil)

# Colonnes Shopify de secours si aucun template n'est disponible
FALLBACK_COLUMNS = list(pd.read_csv(DEFAULT_TEMPLATE, nrows=0).columns) if DEFAULT_TEMPLATE.exists() else []


_store: Optional[ConfigStore] = None


def set_store(store: Optional[ConfigStore]) -> None:
    """Définit le backend de configuration actif (None = fichiers JSON locaux)."""
    global _store
    _store = store


def get_store() -> ConfigStore:
    return _store if _store is not None else LocalJsonStore(CONFIG_DIR)


def load_json(name: str) -> dict:
    """Charge un document de config depuis le backend actif (erreurs lisibles)."""
    return get_store().load(name)


def save_json(name: str, data: dict) -> None:
    """Enregistre un document de config dans le backend actif."""
    get_store().save(name, data)


def load_scores() -> list[dict]:
    """Records du mini-jeu, classés ; liste vide si le fichier local ou l'onglet « Records du jeu » manque encore."""
    try:
        return records.top(load_json(DOC_SCORES).get("scores", []))
    except FileNotFoundError:
        return []


def save_scores(scores: list[dict]) -> None:
    """Enregistre les records (déjà classés et limités au classement par stockage/records.py)."""
    save_json(DOC_SCORES, {"scores": [{k: str(r[k]) for k in ("pseudo", "score", "date")} for r in scores]})


def refresh_store() -> None:
    """Relit le stockage au prochain chargement (records d'un collègue enregistrés entre-temps)."""
    get_store().refresh()


def load_formats() ->tuple[dict[str, list[str]], dict[str, dict], list[str]]:
    """Tous les formats enregistrés : (fin de ligne {nom: colonnes}, modèles par en-têtes {nom: modèle}, problèmes)."""
    return formats_from_doc(load_json(DOC_FORMATS))


def own_identifiers(rules: Optional[dict] = None) -> list[str]:
    """Nos identifiants (n° de TVA, domaine) : jamais proposés comme ceux d'un fournisseur."""
    rules = load_json(DOC_RULES) if rules is None else rules
    return [str(i).strip() for i in rules.get("own_identifiers", DEFAULT_OWN_IDENTIFIERS) if str(i).strip()]


def config_health(
    rules: dict, mapping: dict, collections: dict, formats: Optional[dict] = None, sizes: Optional[dict] = None
) -> list[str]:
    """Points de configuration à compléter (liste vide = tout est prêt).

    `formats` (document supplier_formats) et `sizes` (size_conversions) sont optionnels : contrôlés s'ils sont fournis.
    """
    issues: list[str] = []
    templates: dict[str, dict] = {}
    families = families_from_docs(rules, mapping, collections)
    if formats is not None:
        profiles, templates, problems = formats_from_doc(formats)
        if not profiles and not templates:
            issues.append("Aucun format de facture fournisseur valide (la lecture automatique des tableaux reste active)")
        issues.extend(problems)
    if sizes is not None:
        issues += [f"Tailles : {e}" for e in validate_charts(sizes.get("charts", []))]
        known = {c.lower() for c in chart_names(sizes)}
        used = [(f"famille {f.name}", f.size_chart) for f in families]
        used += [(f"modèle « {n} »", t.get("size_chart", "")) for n, t in templates.items()]
        missing = [f"{who} → « {chart} »" for who, chart in used if chart and chart.lower() not in known]
        if missing:
            issues.append(f"{SCREEN_SIZES} : tableau(x) introuvable(s) : {', '.join(missing)}")
    if "own_identifiers" in rules and not own_identifiers(rules):
        issues.append("Réglages : aucun de nos identifiants (n° de TVA, domaine) : le nôtre pourrait être pris pour celui d'un fournisseur")
    if not rules.get("brands"):
        issues.append(f"{SCREEN_BRANDS} : aucune marque définie")
    missing = [f.name for f in families if not mapping.get(f.type_key)]
    if missing:
        issues.append(f"{SCREEN_FAMILIES} : {len(missing)} famille(s) sans Type Shopify : {', '.join(missing)}")
    bad_kind = [f.name for f in families if f.kind not in VALID_KINDS]
    if bad_kind:
        issues.append(f"{SCREEN_FAMILIES} : « Variantes créées » invalide pour : {', '.join(bad_kind)} "
                      f"(valeurs permises : {', '.join(VALID_KINDS)})")
    keys = [f.type_key for f in families]
    dupes = sorted({k for k in keys if keys.count(k) > 1})
    if dupes:
        issues.append(f"{SCREEN_FAMILIES} : code interne en double (Google Sheet, onglet « Types de produits », colonne Code) : {', '.join(dupes)}")
    issues += [f"{SCREEN_FAMILIES} : {m}" for found in keyword_conflicts(families).values() for m in found]
    if not collections.get("allowed"):
        issues.append(f"{SCREEN_COLLECTIONS} : aucune collection Shopify listée")
    # couleurs : une même écriture dans deux lignes (modification à la main du Sheet) ; la première ligne l'emporte
    issues += [f"{SCREEN_WORDS} → 🎨 Couleurs : {p.message}" for p in color_problems(
        color_rows_from_rules(rules), color_labels(rules), rules.get("title_ignore", [])) if p.level == ERROR]
    return issues


def template_columns(uploaded: Optional[bytes] = None) -> list[str]:
    """Colonnes du template Shopify (upload > fichier du dépôt). Ordre conservé à l'identique."""
    if uploaded:
        return list(pd.read_csv(io.BytesIO(uploaded), nrows=0).columns)
    if FALLBACK_COLUMNS:
        return FALLBACK_COLUMNS
    raise FileNotFoundError("Aucun template Shopify : ajoutez data/product_template.csv ou importez-le.")
