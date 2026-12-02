"""Migration du Google Sheet de l'ancien format (un onglet par morceau de document, en-têtes anglais) vers le format
actuel (un onglet par objet : Types de produits, Marques…, en-têtes français). Voir sources.SHEET_COLUMNS.

Simulation par défaut : rien n'est écrit sans --appliquer. Garde-fous, dans l'ordre :
  1. aller-retour en mémoire ancien -> documents -> nouveau -> documents identique, sinon arrêt sans rien écrire ;
  2. écriture des nouveaux onglets, relecture et nouvelle comparaison, sinon arrêt avant tout archivage ;
  3. anciens onglets et copies renommés « ANCIEN · … » (jamais supprimés), onglet Guide réécrit.
Idempotente : relancée sur un Sheet migré, elle ne fait rien. --annuler remet les anciens onglets en place.

    python -m stockage.migration --xlsx "export.xlsx"                                   simulation sur un export
    python -m stockage.migration --xlsx "export.xlsx" --sortie "migre.xlsx" --appliquer  copie migrée (export intact)
    python -m stockage.migration --sheet                                                simulation sur le vrai Sheet
    python -m stockage.migration --sheet --appliquer                                    migration réelle
    python -m stockage.migration --sheet --annuler [--appliquer]                        retour arrière

Module pur hors de main() et des passerelles : testable avec une passerelle simulée (tests/aides.FakeGateway).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional, Protocol

from converter.sizes import DOC_SIZES

from .sources import (
    ALL_SHEETS, DOC_COLLECTIONS, DOC_FORMATS, DOC_MAPPING, DOC_RULES, DOC_SCORES, FORMAT_EMPTY, FORMAT_NEW, FORMAT_OLD,
    LEGACY_DOC_SHEETS, LEGACY_SHEETS, SHEET_COLUMNS, T_BRANDS, T_COLLECTIONS, T_COLORS, T_FORMATS, T_SCORES, T_SETTINGS,
    T_SIZES, T_TYPES, Rows, StorageError, _as_list, _norm, detect_format, docs_to_sheets, read_table, sheets_to_doc,
)

CONFIG_DOCS = [DOC_RULES, DOC_MAPPING, DOC_COLLECTIONS, DOC_FORMATS, DOC_SIZES, DOC_SCORES]
ARCHIVE_PREFIX, REJECT_PREFIX = "ANCIEN · ", "REJETÉ · "
GUIDE = "Guide"
OBSOLETE_TABS = ("LISEZ-MOI", "GUIDE_ONGLETS")  # anciens guides, archivés comme les anciens onglets ; et « Copie de … »


class MigrationError(StorageError):
    """Migration arrêtée (le Sheet est laissé tel quel, ou dans l'état indiqué par le message)."""


class Gateway(Protocol):
    description: str

    def titles(self) -> list[str]: ...
    def read_all(self, names: list[str]) -> dict[str, Optional[Rows]]: ...
    def write(self, name: str, rows: Rows) -> None: ...
    def rename(self, old: str, new: str) -> None: ...


@dataclass
class Plan:
    """Ce que la migration (ou le retour arrière) ferait, et pourquoi."""

    action: str  # « migrer », « terminer », « rien », « annuler »
    errors: list[str] = field(default_factory=list)  # bloquant : rien n'est fait
    warnings: list[str] = field(default_factory=list)  # à vérifier, non bloquant
    normalisations: list[str] = field(default_factory=list)  # écritures différentes, même effet dans l'application
    summary: list[str] = field(default_factory=list)  # onglet cible <- onglets d'origine
    writes: dict[str, Rows] = field(default_factory=dict)
    renames: list[tuple[str, str]] = field(default_factory=list)
    expected: dict[str, dict] = field(default_factory=dict)  # documents attendus après relecture (vérification)

    @property
    def blocked(self) -> bool:
        return bool(self.errors)

    @property
    def empty(self) -> bool:
        return not (self.writes or self.renames)

    def report(self, applying: bool = False) -> str:
        mode = "MIGRATION RÉELLE" if applying else "SIMULATION (rien n'est écrit ; ajoutez --appliquer)"
        out = [f"=== {mode} · action : {self.action} ==="]
        for title, lines in (("Onglets cibles", self.summary), ("Normalisations (même effet)", self.normalisations),
                             ("À vérifier", self.warnings), ("BLOQUANT", self.errors)):
            if lines:
                out += [f"\n{title} :", *(f"  • {line}" for line in lines)]
        if self.writes:
            out += ["\nÉcritures :", *(f"  ✎ {tab} ({max(len(rows) - 1, 0)} ligne(s))" for tab, rows in self.writes.items())]
        if self.renames:
            out += ["\nRenommages :", *(f"  ↪ « {a} » → « {b} »" for a, b in self.renames)]
        if self.blocked:
            out.append("\n✘ Migration impossible en l'état : corrigez les points bloquants dans le Sheet, puis relancez.")
        elif self.empty:
            out.append("\n✔ Rien à faire.")
        else:
            out.append("\n✔ Prêt." if not applying else "")
        return "\n".join(out).rstrip() + "\n"


# ----------------------------- Contrôles -----------------------------
def _short(value) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 120 else text[:117] + "…"


def differences(expected: Mapping[str, dict], got: Mapping[str, dict], limit: int = 15) -> list[str]:
    """Écarts lisibles entre deux jeux de documents (vide = identiques)."""
    out: list[str] = []
    for doc, a in expected.items():
        b = got.get(doc)
        if a == b:
            continue
        if not (isinstance(a, dict) and isinstance(b, dict)):
            out.append(f"{doc} : {_short(a)} ≠ {_short(b)}")
            continue
        for key in [*a, *(k for k in b if k not in a)]:
            va, vb = a.get(key), b.get(key)
            if va == vb:
                continue
            if isinstance(va, list) and isinstance(vb, list):
                i = next((i for i, (x, y) in enumerate(zip(va, vb)) if x != y), min(len(va), len(vb)))
                out.append(f"{doc} › {key} [{i}] : avant {_short(va[i] if i < len(va) else None)} ; "
                           f"après {_short(vb[i] if i < len(vb) else None)} ({len(va)} → {len(vb)} élément(s))")
            else:
                out.append(f"{doc} › {key} : avant {_short(va)} ; après {_short(vb)}")
    return out[:limit] + ([f"… et {len(out) - limit} autre(s) écart(s)"] if len(out) > limit else [])


def unrepresentable(docs: Mapping[str, dict]) -> list[str]:
    """Valeurs que le nouveau format ne peut pas écrire sans les couper (séparateur « ; » ou « , » dans la valeur)."""
    rules, coll = docs.get(DOC_RULES, {}), docs.get(DOC_COLLECTIONS, {})
    out: list[str] = []
    for r in rules.get("product_types", []):
        out += [f"Types de produits, code « {r.get('type_key')} » : mot reconnu « {k} » contient « ; » ou « , »"
                for k in r.get("keywords", []) if ";" in k or "," in k]
    for what, values in (("Mots retirés des titres", rules.get("title_ignore", [])),
                         ("Nos identifiants", rules.get("own_identifiers", [])),
                         ("Types à tailles numériques", rules.get("sized_numeric_kinds", []))):
        out += [f"Réglages, {what} : « {v} » contient « ; »" for v in values if ";" in v]
    for kind, mapping in (("type", coll.get("by_type_key", {})), ("marque", coll.get("by_brand", {}))):
        for key, value in (mapping or {}).items():
            out += [f"Collection de la {kind} « {key} » : « {c} » contient « ; »" for c in _as_list(value) if ";" in c]
    return out


def normalise_old(docs: dict[str, dict]) -> tuple[dict[str, dict], list[str]]:
    """Documents de l'ancien format tels que le nouveau les relira, avec la liste des écritures qui changent sans
    changer l'effet : association vide pour un type sans Type Shopify, clé d'une marque à l'orthographe de la liste."""
    out = json.loads(json.dumps(docs))  # copie profonde
    notes: list[str] = []
    rules, mapping, coll = out[DOC_RULES], out[DOC_MAPPING], out[DOC_COLLECTIONS]
    # chaque Code de l'onglet Types de produits a une cellule Type Shopify : vide = association vide
    for key in [*(r.get("type_key", "") for r in rules.get("product_types", [])), *(coll.get("by_type_key", {}) or {})]:
        if key and key not in mapping:
            mapping[key] = ""
            notes.append(f"Type « {key} » absent de type_mapping : Type Shopify vide (même effet : alerte « sans Type Shopify »)")
    by_brand = coll.get("by_brand", {}) or {}
    used: set[str] = set()
    for b in rules.get("brands", []):
        key = b if b in by_brand and b not in used else next(
            (k for k in by_brand if k.lower() == b.lower() and k not in used), "")
        if key:
            used.add(key)
        if key and key != b:
            notes.append(f"collections_by_brand « {key} » rangé sur la marque « {b} » (même marque, autre casse)")
            by_brand = {(b if k == key else k): v for k, v in by_brand.items()}
            used.discard(key)
            used.add(b)
    coll["by_brand"] = by_brand
    return out, notes


def anomalies(docs: Mapping[str, dict]) -> list[str]:
    """Points à vérifier après migration (non bloquants : rien n'est perdu)."""
    rules, mapping, coll = docs[DOC_RULES], docs[DOC_MAPPING], docs[DOC_COLLECTIONS]
    allowed = {c.lower() for c in coll.get("allowed", [])}
    keys = {r.get("type_key") for r in rules.get("product_types", [])}
    out: list[str] = []
    orphans = [k for k in [*mapping, *coll.get("by_type_key", {})] if k not in keys]
    for k in dict.fromkeys(orphans):
        out.append(f"Code « {k} » sans règle dans product_types : gardé dans Types de produits sans mots reconnus (jamais détecté)")
    for kind, mapping_ in (("type", coll.get("by_type_key", {})), ("marque", coll.get("by_brand", {}))):
        for key, value in mapping_.items():
            out += [f"Collection « {c} » ({kind} « {key} ») absente de collections_allowed"
                    for c in _as_list(value) if c.lower() not in allowed]
    brands = {b.lower() for b in rules.get("brands", [])}
    out += [f"Marque « {k} » absente de brands : gardée avec « Cherchée dans les factures » = non"
            for k in coll.get("by_brand", {}) if k.lower() not in brands]
    return out


def _count(rows: Optional[Rows]) -> int:
    return sum(1 for r in (rows or [])[1:] if any(str(c).strip() for c in r))


def obsolete_tabs(titles: list[str]) -> list[str]:
    """Onglets d'aide ou copies que l'application ne lit pas : archivés avec les anciens onglets."""
    return [t for t in titles if t in OBSOLETE_TABS or t.startswith("Copie de ")]


def _copy_warnings(sheets: Mapping[str, Optional[Rows]], titles: list[str]) -> list[str]:
    """Une copie de supplier_formats peut contenir des modèles absents de l'original : à vérifier avant de la supprimer."""
    out: list[str] = []
    for t in titles:
        if not t.startswith("Copie de supplier_formats"):
            continue
        try:
            names = {r["name"] for r in read_table(list(sheets.get(t) or []), "supplier_formats") if r["name"]}
            live = {r["name"] for r in read_table(list(sheets.get("supplier_formats") or sheets.get(T_FORMATS) or []),
                                                  "supplier_formats" if sheets.get("supplier_formats") else T_FORMATS)}
        except StorageError as exc:
            out.append(f"« {t} » illisible ({exc}) : archivée telle quelle")
            continue
        extra = sorted(names - live)
        if extra:
            out.append(f"« {t} » contient {len(extra)} modèle(s) absent(s) des modèles actuels : {', '.join(extra)}. "
                       "Elle est archivée (« ANCIEN · … »), pas supprimée : vérifiez-la avant de la supprimer.")
    return out


def _free_name(base: str, taken: set[str]) -> str:
    name, n = base, 2
    while name in taken:
        name, n = f"{base} ({n})", n + 1
    taken.add(name)
    return name


def archive_name(tab: str) -> str:
    """« brands » -> « ANCIEN · brands » ; « Copie de X » -> « ANCIEN · copie X » (31 caractères max. pour un export Excel)."""
    return ARCHIVE_PREFIX + ("copie " + tab[len("Copie de "):] if tab.startswith("Copie de ") else tab)


def original_name(archived: str) -> str:
    """Inverse d'archive_name (suffixe « (2) » d'un nom déjà pris retiré)."""
    base = re.sub(r" \(\d+\)$", "", archived[len(ARCHIVE_PREFIX):])
    return "Copie de " + base[len("copie "):] if base.startswith("copie ") else base


def guide_rows() -> Rows:
    """Onglet Guide : rôle et règles de saisie de chaque onglet (colonnes tirées de SHEET_COLUMNS : toujours à jour)."""
    c = lambda tab: ", ".join(SHEET_COLUMNS[tab].values())  # noqa: E731
    return [
        ["Guide du Google Sheet — Wall Street Skateshop Shopify Tools"],
        ["Règles communes : ne renommez ni les onglets ni les en-têtes de la ligne 1 · une ligne = un élément · "
         "plusieurs valeurs dans une cellule : séparez-les par un point-virgule « ; » (jamais une virgule : elle fait partie "
         "de certains noms) · les onglets « ANCIEN · … » sont des archives ignorées par l'application."],
        ["Cet onglet est réécrit par la migration (python -m stockage.migration) : n'y notez rien d'important."],
        [],
        ["Onglet", "À quoi il sert", "Colonnes", "Comment le remplir", "Exemple"],
        [T_TYPES, "Reconnaît le type d'un article dans la désignation : mot du titre, variantes créées, Type Shopify et "
                  "collections ajoutées en tags.", c(T_TYPES),
         "Une ligne par type. L'ordre compte : la première ligne dont un mot reconnu apparaît gagne (du plus précis au plus "
         "général). Code : identifiant fixe, ne le modifiez pas. Mots reconnus : séparés par « ; » ; « +mot » = reconnu "
         "sans être retiré du titre. Variantes : deck, wheel, apparel, cap ou other (liste déroulante). Tableau de tailles : "
         "nom exact d'un tableau de l'onglet Tailles. Type Shopify : orthographe exacte de Shopify. Collections : séparées "
         "par « ; », chacune présente dans l'onglet Collections.",
         "Complete | complete | complete skateboard ; skateboard complet | other | | Skateboard Complet | "
         "Skateboard Complet ; Skateboards"],
        [T_BRANDS, "Marques reconnues dans la désignation (Vendor et début du titre) et leurs collections.", c(T_BRANDS),
         "Une marque par ligne. Collections : séparées par « ; », présentes dans l'onglet Collections. Cherchée dans les "
         "factures : vide = oui ; « non » pour une marque seulement fixée par un modèle de facture.",
         "Anti Hero | AntiHero |"],
        [T_COLLECTIONS, "Liste fermée des collections Shopify autorisées en tags.", c(T_COLLECTIONS),
         "Une collection par ligne, orthographe exacte de Shopify. Types de produits et Marques n'acceptent que ces noms.",
         "Skateboards"],
        [T_COLORS, "Couleurs reconnues dans la désignation : retirées du nom et placées en fin de titre, avec leur "
         "étiquette dans les Tags.", c(T_COLORS),
         "Une couleur du titre par ligne (mot ou expression). Aussi écrite sur les factures : autres écritures de cette "
         "couleur, séparées par « ; », toutes écrites comme la Couleur dans le titre (même produit). Étiquette boutique : "
         "tag ajouté au produit (vide = la Couleur), de préférence choisi parmi les Étiquettes couleur de l'onglet Réglages.",
         "Grey | Gray ; Gris ; GRY | Gris"],
        [T_SETTINGS, "Réglages généraux de la reconnaissance.", c(T_SETTINGS),
         "Une ligne par réglage ; ne changez pas la colonne Réglage. Mots retirés des titres : séparés par « ; ». Types à "
         "tailles numériques : codes de Variantes. Nos identifiants : n° de TVA et domaine de Wall Street, jamais pris pour "
         "ceux d'un fournisseur. Étiquettes couleur : noms proposés dans la colonne Étiquette boutique de l'onglet "
         "Couleurs, séparés par « ; ». Étiquette couleur dans les Tags : oui ou non. Un réglage supprimé reprend sa "
         "valeur par défaut.",
         "Mots retirés des titres | (EU) ; (UK) ; ADULT"],
        [T_FORMATS, "Un modèle par fournisseur et par version : comment lire sa facture.", c(T_FORMATS),
         "Modifiez de préférence dans l'application (🚚 Fournisseurs). Une ligne par version (même Fournisseur, Version 2, "
         "3…). Listes (Lignes ignorées, Contrôles forcés…) séparées par « ; ».",
         "Adidas | | … | FR58085480069 | SKU / Référence = Numéro d'Article ; Qté = Quantité Totale"],
        [T_SIZES, "Conversion des tailles étrangères (US, UK) en tailles françaises.", c(T_SIZES),
         "Une ligne par taille. Tableau : nom repris par Types de produits et Modèles de facture. Système : US ou UK.",
         "Chaussures | US | 4 | 35"],
        [T_SCORES, "Records du mini-jeu du bandeau.", c(T_SCORES), "Rempli par l'application : ne le modifiez pas.",
         "Joueur | 32 | 2026-12-01 19:16"],
    ]


# ----------------------------- Plans -----------------------------
def plan_migration(sheets: Mapping[str, Optional[Rows]], titles: list[str]) -> Plan:
    """Ce que la migration ferait sur un Sheet (onglets lus : nom -> lignes ; titles : onglets présents, dans l'ordre)."""
    fmt = detect_format(sheets)
    legacy = [t for t in LEGACY_SHEETS if t in titles]
    obsolete = obsolete_tabs(titles)
    taken = set(titles)
    renames = [(t, _free_name(archive_name(t), taken)) for t in [*legacy, *obsolete]]
    guide = {} if _norm(list(sheets.get(GUIDE) or [])) == _norm(guide_rows()) else {GUIDE: guide_rows()}
    plan = Plan("migrer", warnings=_copy_warnings(sheets, titles))
    if fmt == FORMAT_EMPTY:
        plan.errors.append("Aucun onglet de configuration trouvé (ni l'ancien format, ni le nouveau) : mauvais Sheet ?")
        return plan
    legacy_view = {s: sheets.get(s) for s in LEGACY_SHEETS}
    try:
        old = {d: sheets_to_doc(d, legacy_view) for d in CONFIG_DOCS} if legacy else {}
    except StorageError as exc:
        plan.errors.append(f"Ancien format illisible : {exc}")
        return plan

    if fmt == FORMAT_NEW:  # déjà migré : finir l'archivage si une migration a été interrompue, sinon rien
        plan.action = "terminer" if renames else "rien"
        if old:
            expected, _ = normalise_old(old)
            new_view = {s: sheets.get(s) for s in ALL_SHEETS}
            current = {d: sheets_to_doc(d, new_view) for d in CONFIG_DOCS if d != DOC_SCORES}  # records : vivent
            diff = differences({d: v for d, v in expected.items() if d != DOC_SCORES}, current)
            if diff:
                plan.errors += ["Le Sheet a déjà les nouveaux onglets, mais ils diffèrent des anciens (modifiés depuis la "
                                "migration ?). Rien n'est fait : si le nouveau format est le bon, archivez les anciens "
                                "onglets à la main.", *diff]
                return plan
        plan.renames, plan.writes = renames, guide
        if plan.empty:
            plan.action = "rien"
        return plan

    plan.errors += unrepresentable(old)
    expected, plan.normalisations = normalise_old(old)
    tabs = docs_to_sheets(old)
    back = {d: sheets_to_doc(d, tabs) for d in CONFIG_DOCS}
    diff = differences(expected, back)
    if diff:
        plan.errors += ["L'aller-retour ancien → nouveau format ne redonne pas les mêmes données :", *diff]
    plan.warnings += anomalies(old)
    sources = {T_TYPES: ["product_types", "type_mapping", "collections_by_type"],
               T_BRANDS: ["brands", "collections_by_brand"], T_COLLECTIONS: ["collections_allowed"], T_COLORS: ["colors"],
               T_SETTINGS: ["settings", "title_ignore"], T_FORMATS: ["supplier_formats"], T_SIZES: ["size_conversions"],
               T_SCORES: ["scores"]}
    plan.summary = [f"{tab} : {_count(tabs[tab])} ligne(s) ← " + ", ".join(f"{s} ({_count(sheets.get(s))})" for s in srcs)
                    for tab, srcs in sources.items()]
    other = [t for t in titles if t not in {*ALL_SHEETS, *LEGACY_SHEETS, *obsolete, GUIDE} and not t.startswith(ARCHIVE_PREFIX)]
    if other:
        plan.warnings.append(f"Onglets inconnus laissés tels quels : {', '.join(other)}")
    plan.writes = {**tabs, GUIDE: guide_rows()}
    plan.renames, plan.expected = renames, expected
    return plan


def plan_rollback(titles: list[str]) -> Plan:
    """Retour arrière : nouveaux onglets renommés « REJETÉ · … », onglets « ANCIEN · … » remis à leur nom."""
    plan = Plan("annuler")
    archived = [t for t in titles if t.startswith(ARCHIVE_PREFIX)]
    if not archived:
        plan.errors.append("Aucun onglet « ANCIEN · … » : rien à annuler (restaurez sinon une version du Sheet : "
                           "Fichier → Historique des versions).")
        return plan
    taken = set(titles)
    plan.renames = [(t, _free_name(REJECT_PREFIX + t, taken)) for t in [*ALL_SHEETS, GUIDE] if t in titles]
    freed = {old for old, _ in plan.renames}
    for t in archived:
        original = original_name(t)
        if original in taken and original not in freed:
            plan.errors.append(f"« {t} » ne peut pas reprendre son nom : un onglet « {original} » existe déjà")
            continue
        plan.renames.append((t, original))
        taken.add(original)
    return plan


def apply_plan(gw: Gateway, plan: Plan, say=print) -> None:
    """Exécute un plan non bloqué : écritures, relecture de contrôle, puis renommages (archivage en dernier)."""
    if plan.blocked:
        raise MigrationError("Plan bloqué : rien n'est fait.")
    data_tabs = [t for t in plan.writes if t != GUIDE]
    for tab in data_tabs:
        say(f"  ✎ écriture de « {tab} »")
        gw.write(tab, plan.writes[tab])
    if plan.expected:
        reread = gw.read_all(ALL_SHEETS)
        got = {d: sheets_to_doc(d, {s: reread.get(s) for s in ALL_SHEETS}) for d in CONFIG_DOCS}
        diff = differences(plan.expected, got)
        if diff:
            raise MigrationError("Relecture différente de l'attendu : nouveaux onglets écrits mais anciens onglets NON "
                                 "archivés (l'application lit toujours le nouveau format s'il existe : supprimez ou "
                                 "renommez les nouveaux onglets). Écarts : " + " | ".join(diff))
        say("  ✔ relecture identique aux données d'origine")
    if GUIDE in plan.writes:
        say(f"  ✎ écriture de « {GUIDE} »")
        gw.write(GUIDE, plan.writes[GUIDE])
    for old, new in plan.renames:
        say(f"  ↪ « {old} » → « {new} »")
        gw.rename(old, new)
    if hasattr(gw, "reorder"):  # onglets utiles en premier
        gw.reorder([GUIDE, *ALL_SHEETS])


def read_sheet(gw: Gateway) -> tuple[dict[str, Optional[Rows]], list[str]]:
    titles = gw.titles()
    return gw.read_all(titles), titles


# ----------------------------- Passerelles -----------------------------
class XlsxGateway:
    """Export .xlsx du Sheet (Fichier → Télécharger) : même interface que le Sheet, pour simuler sur une copie."""

    def __init__(self, path: Path):
        import openpyxl
        self.path = Path(path)
        self._wb = openpyxl.load_workbook(self.path)
        self.description = f"Classeur « {self.path.name} »"

    @staticmethod
    def _text(value) -> str:
        if value is None:
            return ""
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)

    def titles(self) -> list[str]:
        return list(self._wb.sheetnames)

    def read_all(self, names: list[str]) -> dict[str, Optional[Rows]]:
        out: dict[str, Optional[Rows]] = {}
        for n in names:
            if n not in self._wb.sheetnames:
                out[n] = None
                continue
            out[n] = _norm([[self._text(c) for c in row] for row in self._wb[n].iter_rows(values_only=True)])
        return out

    def write(self, name: str, rows: Rows) -> None:
        if name in self._wb.sheetnames:
            index = self._wb.sheetnames.index(name)
            self._wb.remove(self._wb[name])
            ws = self._wb.create_sheet(name, index)
        else:
            ws = self._wb.create_sheet(name)
        for row in rows:
            ws.append([str(c) for c in row])

    def rename(self, old: str, new: str) -> None:
        self._wb[old].title = new

    def reorder(self, first: list[str]) -> None:
        sheets = self._wb._sheets  # noqa: SLF001 - openpyxl n'offre pas de réordonnancement public
        self._wb._sheets = [s for n in first for s in sheets if s.title == n] + [s for s in sheets if s.title not in first]

    def save(self, path: Path) -> None:
        self._wb.save(path)


def _sheet_gateway():
    """Le vrai Sheet, avec les mêmes secrets que l'application (.streamlit/secrets.toml ou variables d'environnement)."""
    import tomllib
    from .diagnostic import inspect_secrets_files
    from .sources import GSpreadGateway, resolve_settings
    secrets: dict = {}
    for f in inspect_secrets_files():
        if f.exists and not f.toml_error:
            secrets = tomllib.loads(f.path.read_text(encoding="utf-8"))
            break
    r = resolve_settings(secrets, os.environ)
    if r.forced_local or r.problems or not (r.info and r.sheet):
        raise MigrationError("Google Sheet non configuré (secrets.toml : [gcp_service_account] et [config_sheet] ; "
                             "CONFIG_BACKEND=json désactive le Sheet). " + " ".join(r.problems))
    gw = GSpreadGateway(r.info, r.sheet)

    def reorder(first: list[str]) -> None:  # onglets utiles en premier (confort, sans conséquence en cas d'échec)
        try:
            sheets = gw._sh.worksheets()  # noqa: SLF001
            gw._sh.reorder_worksheets([s for n in first for s in sheets if s.title == n]
                                      + [s for s in sheets if s.title not in first])
        except Exception as exc:  # noqa: BLE001
            print(f"  (ordre des onglets inchangé : {exc})")
    gw.reorder = reorder
    return gw


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # console Windows : accents et symboles
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(prog="python -m stockage.migration", description="Migration du Google Sheet vers le format actuel.")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--sheet", action="store_true", help="le Google Sheet de l'application (secrets.toml)")
    src.add_argument("--xlsx", type=Path, help="un export .xlsx du Sheet (jamais modifié)")
    p.add_argument("--sortie", type=Path, help="avec --xlsx : classeur migré à créer (ne doit pas exister)")
    p.add_argument("--appliquer", action="store_true", help="écrit vraiment (sinon : simulation)")
    p.add_argument("--annuler", action="store_true", help="retour arrière d'une migration")
    args = p.parse_args(argv)
    if args.xlsx and args.appliquer:
        if not args.sortie:
            p.error("--appliquer avec --xlsx exige --sortie (l'export d'origine n'est jamais modifié)")
        if args.sortie.exists() or args.sortie.resolve() == args.xlsx.resolve():
            p.error(f"--sortie : « {args.sortie} » existe déjà ; choisissez un nouveau nom de fichier")
    try:
        gw = XlsxGateway(args.xlsx) if args.xlsx else _sheet_gateway()
        print(f"Source : {gw.description}")
        sheets, titles = read_sheet(gw)
        plan = plan_rollback(titles) if args.annuler else plan_migration(sheets, titles)
        print(plan.report(args.appliquer))
        if plan.blocked:
            return 1
        if args.appliquer and not plan.empty:
            apply_plan(gw, plan)
            if args.xlsx:
                gw.save(args.sortie)
                print(f"Classeur migré : {args.sortie}")
            print("✔ Terminé. Vérifiez dans l'application : Préférences → Système → Base de données Google Sheet → diagnostic.")
        return 0
    except (StorageError, OSError) as exc:
        print(f"✘ {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
