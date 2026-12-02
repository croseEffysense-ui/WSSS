"""Filet de sécurité « golden » : calcule toutes les sorties à figer (le même chemin que l'application).

Pour chaque facture du dossier « Factures fournisseurs » et chaque choix possible sur la grille des modèles
(détection automatique, chaque fournisseur en version automatique, chaque version imposée, chaque profil
« colonnes de fin de ligne ») : lignes lues, CSV final, alertes et répartition de l'étape 2, contrôle du modèle.
Pour chaque facture : proposition de l'assistant et texte de ses contrôles qualité.
Pour la configuration : aller-retour JSON <-> onglets du Google Sheet, santé de la config, cartes et logos.

La configuration utilisée est une copie figée (tests/golden/config_figee/) : modifier config/ ne casse rien ici.
Chaque sortie est un texte ; les tests comparent leur empreinte SHA-256 (tests/golden/empreintes.json).
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
from pathlib import Path

from converter.analysis import AUTO, METHOD_TEMPLATE, analyze
from converter.breakdown import type_breakdown
from converter.formats import formats_from_doc, supplier_versions
from converter.logos import logo_thumbnail, model_cards, resolve_logo
from converter.model_check import check_model
from converter.models import df_to_items, items_to_df
from converter.normalizer import board_widths, normalize_item
from converter.preview_edit import dropdown_options, from_editable, to_editable
from converter.quality import quality_report
from converter.shopify_builder import build_dataframe
from converter.sizes import DOC_SIZES, chart_names, charts_from_doc
from converter.template_builder import propose_template

from stockage.config import LOGO_DIR, config_health, own_identifiers, template_columns
from stockage.sources import DOC_COLLECTIONS, DOC_FORMATS, DOC_MAPPING, DOC_RULES, LocalJsonStore, doc_to_sheets, sheets_to_doc

GOLDEN_DIR = Path(__file__).resolve().parent
CONFIG_FIGEE = GOLDEN_DIR / "config_figee"
EMPREINTES = GOLDEN_DIR / "empreintes.json"
LOCAL = GOLDEN_DIR / "_local"  # sorties complètes : sur ce PC uniquement (contenu des vraies factures, ignoré par git)
REFERENCE, ACTUEL = LOCAL / "reference", LOCAL / "actuel"
FACTURES = Path(os.environ.get("INVOICES_DIR", GOLDEN_DIR.parents[2] / "Factures fournisseurs"))
DOCS = (DOC_RULES, DOC_MAPPING, DOC_COLLECTIONS, DOC_FORMATS, DOC_SIZES)
COEF, TVA = 2.4, 20.0  # valeurs par défaut de la page Paramètres Shopify


def empreinte(texte: str) -> str:
    return hashlib.sha256(texte.encode("utf-8")).hexdigest()


def _json(value) -> str:
    return json.dumps(_simple(value), ensure_ascii=False, indent=1, sort_keys=True)


def _simple(value):
    """Dataclasses, tuples, ensembles -> types JSON (ordre conservé ; ensembles triés)."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _simple(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, dict):
        return {str(k): _simple(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_simple(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(_simple(v) for v in value)
    if isinstance(value, Path):
        return value.name
    return value


def nom_fichier(texte: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", texte).strip("_") or "_"


class Config:
    """Configuration figée chargée comme l'application la charge (load_json -> formats_from_doc…)."""

    def __init__(self, directory: Path = CONFIG_FIGEE):
        store = LocalJsonStore(directory)
        self.docs = {name: store.load(name) for name in DOCS}
        self.rules, self.mapping, self.collections = (self.docs[d] for d in (DOC_RULES, DOC_MAPPING, DOC_COLLECTIONS))
        self.sizes = self.docs[DOC_SIZES]
        self.size_charts, self.size_chart_names = charts_from_doc(self.sizes), chart_names(self.sizes)
        self.profiles, self.templates, self.problems = formats_from_doc(self.docs[DOC_FORMATS])
        self.columns = template_columns()
        self.own = tuple(own_identifiers(self.rules))  # template_wizard_ui : own_identifiers()

    def choix(self) -> list[tuple[str, str]]:
        """(libellé, modèle imposé) de chaque choix de la grille : comme render_home puis render_versions."""
        out = [(AUTO, "")]
        versions = supplier_versions(self.templates)
        for card in model_cards(self.docs[DOC_FORMATS], self.profiles, self.templates):
            out.append((card.name, ""))
            if len(versions.get(card.name, [])) > 1:
                out += [(card.name, key) for key in versions[card.name]]
        return out


# ----------------------------- Factures -----------------------------
def _lecture(cfg: Config, data: bytes, choice: str, forced: str):
    """Même appel que render_convert (app.py)."""
    versions = supplier_versions(cfg.templates).get(choice, [])
    if forced:
        return analyze(data, forced, cfg.profiles, cfg.templates)
    return analyze(data, choice, cfg.profiles, cfg.templates, tuple(versions) if len(versions) > 1 else ())


def _lignes(a) -> dict:
    return {
        "erreur": a.error,
        "source_du_texte": a.text_source,
        "notes": a.notes,
        "unites_annoncees": a.declared_units,
        "lecture_retenue": a.chosen and {"nom": a.chosen.name, "methode": a.chosen.method, "colonnes": a.chosen.describe()},
        "candidats": [{"nom": c.name, "methode": c.method, "lignes": len(c.items), "sans_alerte": c.ok,
                       "fournisseur_reconnu": c.supplier_match, "frais": len(c.fees)} for c in a.candidates],
        "articles": a.items,
        "frais": a.fees,
    }


def _csv(cfg: Config, a, fallback_price: bool) -> tuple[str, dict]:
    """Étapes 2 et 3 sans modification de l'utilisateur : (CSV téléchargé, alertes et indicateurs de l'étape 2)."""
    chosen = a.chosen
    template = cfg.templates.get(chosen.name, {}) if chosen.method == METHOD_TEMPLATE else {}
    system = template.get("size_system", "")  # « Selon le format fournisseur »
    default = template.get("size_chart", "")
    chart = default if default in cfg.size_chart_names else ""
    products = [
        normalize_item(i, cfg.rules, cfg.mapping, cfg.collections, COEF, TVA, system, chart, cfg.size_charts,
                       fallback_price=fallback_price, default_vendor=template.get("default_vendor", ""),
                       default_type=template.get("default_type", ""))
        for i in df_to_items(items_to_df(board_widths(a.items, cfg.rules, template.get("default_type", ""))))
    ]
    df = build_dataframe(products, cfg.columns)
    etape2 = {
        "produits": products,
        "repartition": type_breakdown(products, cfg.rules.get("product_types", [])),
        "listes_etape3": dropdown_options(df, cfg.rules, cfg.mapping, cfg.collections, cfg.size_charts) if not df.empty else {},
    }
    if df.empty:
        return "", etape2
    return from_editable(to_editable(df), list(df.columns)).to_csv(index=False), etape2


def sorties_facture(cfg: Config, nom: str, data: bytes) -> dict[str, str]:
    out: dict[str, str] = {}
    base = f"factures/{nom_fichier(nom)}"
    for choice, forced in cfg.choix():
        cle = f"{base}/{nom_fichier(choice)}" + (f"__{nom_fichier(forced)}" if forced else "")
        a = _lecture(cfg, data, choice, forced)
        out[f"{cle}.lignes.json"] = _json(_lignes(a))
        if choice != AUTO:
            versions = supplier_versions(cfg.templates).get(choice, [])
            used = a.chosen.name if a.chosen and a.chosen.name in versions else (forced or choice)
            out[f"{cle}.controle.json"] = _json(check_model(used, cfg.templates, a))
        if a.error:
            continue
        csv, etape2 = _csv(cfg, a, fallback_price=False)
        out[f"{cle}.csv"] = csv
        out[f"{cle}.etape2.json"] = _json(etape2)
        if choice == AUTO and not forced:  # option « prix de vente de secours »
            out[f"{cle}.prix_de_secours.csv"] = _csv(cfg, a, fallback_price=True)[0]
    out[f"assistant/{nom_fichier(nom)}.json"] = _json(_assistant(cfg, data))
    return out


def _assistant(cfg: Config, data: bytes) -> dict:
    """Écrans 1 à 5 de l'assistant sans correction : lecture, proposition, contrôles avant enregistrement."""
    a = analyze(data, AUTO, cfg.profiles, cfg.templates)  # template_wizard_ui._read
    own = cfg.own
    p = propose_template(a.pages, a.text, own)
    ev = p.evaluation
    report = None
    if ev is not None:
        report = quality_report(ev.analysis, printed_total=ev.total.value if ev.total else None, match=p.match,
                                name=p.supplier_name, own=own, templates=cfg.templates).text()
    return {
        "probleme": p.problem, "methode": p.method, "table": p.mapping, "options": p.options,
        "entete": p.header, "autres_entetes": p.headers, "colonnes": p.columns, "identifiants": p.identifiers,
        "nom_propose": p.supplier_name, "identifiant_propose": p.match, "totaux_imprimes": p.totals,
        "reconnu": p.features, "articles": p.items, "mesure": ev and ev.score, "total_retrouve": ev and ev.total,
        "controles": report,
    }


def factures() -> list[Path]:
    return sorted(FACTURES.glob("*.pdf")) if FACTURES.is_dir() else []


# ----------------------------- Configuration -----------------------------
def sorties_config(cfg: Config) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, doc in cfg.docs.items():
        onglets = doc_to_sheets(name, doc)
        retour = sheets_to_doc(name, onglets)
        out[f"config/{nom_fichier(name)}.onglets.json"] = _json(onglets)
        out[f"config/{nom_fichier(name)}.retour.json"] = _json(retour)
        # aller-retour stable : relire puis réécrire donne exactement les mêmes onglets
        out[f"config/{nom_fichier(name)}.onglets_stables.json"] = _json(doc_to_sheets(name, retour) == onglets)
    out["config/sante.json"] = _json({
        "points": config_health(cfg.rules, cfg.mapping, cfg.collections, cfg.docs[DOC_FORMATS], cfg.sizes),
        "problemes_formats": cfg.problems,
        "profils": cfg.profiles,
        "modeles": cfg.templates,
        "versions": supplier_versions(cfg.templates),
        "colonnes_template": cfg.columns,
    })
    cards = model_cards(cfg.docs[DOC_FORMATS], cfg.profiles, cfg.templates)
    out["config/cartes.json"] = _json([
        {**dataclasses.asdict(c), "logo_trouve": _simple(resolve_logo(c.logo, c.name, LOGO_DIR)),
         "miniature_sha256": hashlib.sha256(logo_thumbnail(resolve_logo(c.logo, c.name, LOGO_DIR), c.name)).hexdigest()}
        for c in cards
    ])
    return out
