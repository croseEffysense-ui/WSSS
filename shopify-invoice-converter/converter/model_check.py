"""Contrôle de sécurité du modèle choisi sur la page d'accueil.

Le PDF est lu avec le modèle imposé, mais l'analyse a de toute façon testé toutes les méthodes : on vérifie
sur ce même résultat que le n° de TVA du modèle figure dans le PDF et que la détection automatique ne reconnaît
pas un autre fournisseur. Le contrôle informe, il ne bloque jamais.
Module sans Streamlit : testable isolément.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .analysis import METHOD_AUTO_TABLE, METHOD_TEMPLATE, Analysis, best_candidate
from .formats import SOURCE_TABULAR, template_source

LEVEL_SUCCESS, LEVEL_INFO, LEVEL_WARNING = "success", "info", "warning"


@dataclass(frozen=True)
class ModelCheck:
    level: str  # LEVEL_SUCCESS | LEVEL_INFO | LEVEL_WARNING (nom de la fonction st.* d'affichage)
    message: str
    suggestion: Optional[str] = None  # modèle vers lequel proposer de basculer


def _better_version(choice: str, templates: dict[str, dict], analysis: Analysis, chosen) -> Optional[str]:
    """Autre version du même fournisseur qui lit nettement mieux ce PDF (plus de lignes sans alerte) ; None sinon."""
    supplier = (templates.get(choice) or {}).get("supplier", choice)
    siblings = [c for c in analysis.candidates if c.name != choice and c.method == METHOD_TEMPLATE
                and (templates.get(c.name) or {}).get("supplier") == supplier and c.supplier_match and c.ok > chosen.ok]
    return max(siblings, key=lambda c: c.score).name if siblings else None


def better_text(analysis: Analysis, better: str, chosen) -> str:
    other = next(c for c in analysis.candidates if c.name == better)
    return f"{other.ok} ligne(s) sans alerte au lieu de {chosen.ok}"


def check_model(choice: str, templates: dict[str, dict], analysis: Analysis) -> ModelCheck:
    """Compare le modèle choisi à ce que la détection automatique trouve dans le même PDF."""
    if not analysis.candidates:
        return ModelCheck(LEVEL_INFO, "🛡️ Contrôle du fournisseur impossible : aucun texte exploitable dans ce PDF.")
    match = str((templates.get(choice) or {}).get("match") or "").strip()
    chosen = next((c for c in analysis.candidates if c.name == choice), None)
    if chosen is not None and template_source(templates.get(choice)) == SOURCE_TABULAR:
        return _check_tabular(choice, templates, analysis, chosen)
    if match and chosen is not None and chosen.supplier_match:
        better = _better_version(choice, templates, analysis, chosen)
        if better is not None:
            return ModelCheck(
                LEVEL_WARNING,
                f"⚠️ C'est bien une facture **{templates[choice].get('supplier', choice)}**, mais la version "
                f"v{templates[better].get('version', 1)} du modèle la lit mieux ({better_text(analysis, better, chosen)}).",
                better,
            )
        supplier = (templates.get(choice) or {}).get("supplier", choice)  # « Carhartt WIP · v1 » -> « Carhartt WIP »
        return ModelCheck(LEVEL_SUCCESS, f"🛡️ Contrôle OK : n° de TVA « {match} » trouvé dans le PDF, c'est bien une facture **{supplier}**.")

    # Avec un n° de TVA : seul un AUTRE fournisseur reconnu par son n° de TVA est proposé.
    # Sans n° de TVA : comparaison avec la lecture retenue par la détection automatique (hors lecture générique des tableaux).
    best = best_candidate(analysis.candidates)
    other = None
    if best is not None and best.name != choice and best.method != METHOD_AUTO_TABLE:
        if best.supplier_match or (not match and best.method != METHOD_TEMPLATE):
            other = best.name
    if other is None:  # fournisseur reconnu mais moins bien classé (ex. moins de lignes sans alerte)
        recognized = [c for c in analysis.candidates if c.method == METHOD_TEMPLATE and c.supplier_match and c.name != choice]
        if recognized:
            other = max(recognized, key=lambda c: c.score).name

    if match:
        text = f"⚠️ Le n° de TVA « {match} » du modèle **{choice}** est absent de ce PDF."
        if other:
            return ModelCheck(LEVEL_WARNING, f"{text} La détection automatique y reconnaît plutôt **{other}**.", other)
        return ModelCheck(LEVEL_WARNING, f"{text} Vérifiez qu'il s'agit bien d'une facture {choice} (aucun autre fournisseur enregistré n'est reconnu).")
    if other:
        return ModelCheck(
            LEVEL_WARNING,
            f"⚠️ **{choice}** n'a pas de n° de TVA pour être vérifié, et la détection automatique retient plutôt **{other}** pour ce PDF.",
            other,
        )
    if best is not None and best.name == choice:
        return ModelCheck(LEVEL_INFO, f"🛡️ **{choice}** n'a pas de n° de TVA : la détection automatique retient aussi ce format pour ce PDF.")
    return ModelCheck(LEVEL_INFO, f"🛡️ **{choice}** n'a pas de n° de TVA pour être vérifié ; aucun autre fournisseur enregistré n'est reconnu.")


def _check_tabular(choice: str, templates: dict[str, dict], analysis: Analysis, chosen) -> ModelCheck:
    """Fichier CSV / XLSX : souvent sans n° de TVA ; le fournisseur est reconnu par les en-têtes de ses colonnes."""
    tpl = templates[choice]
    supplier, match = tpl.get("supplier", choice), str(tpl.get("match") or "").strip()
    level, added, gone = chosen.signature or ("", [], [])
    diff = " ; ".join(t for t in (f"colonnes disparues : {', '.join(gone)}" if gone else "",
                                  f"colonnes ajoutées : {', '.join(added)}" if added else "") if t)
    if chosen.supplier_match:
        better = _better_version(choice, templates, analysis, chosen)
        if better is not None:
            return ModelCheck(LEVEL_WARNING, f"⚠️ C'est bien un fichier **{supplier}**, mais la version v{templates[better].get('version', 1)} "
                                             f"du modèle le lit mieux ({better_text(analysis, better, chosen)}).", better)
        how = "mêmes colonnes que le modèle" if level == "same" and tpl.get("headers") else f"identifiant « {match} » trouvé dans le fichier"
        return ModelCheck(LEVEL_SUCCESS, f"🛡️ Contrôle OK : {how}, c'est bien un fichier **{supplier}**.")
    others = [c for c in analysis.candidates if c.method == METHOD_TEMPLATE and c.supplier_match
              and (templates.get(c.name) or {}).get("supplier", c.name) != supplier]
    other = max(others, key=lambda c: c.score).name if others else None
    if other:
        return ModelCheck(LEVEL_WARNING, f"⚠️ Ce fichier ne ressemble pas au modèle **{choice}**"
                                         + (f" ({diff})" if diff else "") + f". La détection automatique y reconnaît plutôt **{other}**.", other)
    if level == "compatible" and not tpl.get("headers"):
        return ModelCheck(LEVEL_INFO, f"🛡️ Le modèle **{choice}** n'a pas de colonnes de référence enregistrées : contrôle limité "
                                      "aux colonnes qu'il utilise, toutes présentes dans ce fichier.")
    if level == "compatible":
        return ModelCheck(LEVEL_INFO, f"🛡️ Les colonnes utilisées par le modèle **{choice}** sont présentes, mais le fichier "
                                      f"diffère ({diff}). Vérifiez qu'il s'agit bien d'un fichier {supplier}.")
    return ModelCheck(LEVEL_WARNING, f"⚠️ Ce fichier ne ressemble pas au modèle **{choice}** : "
                                     + (diff or "ses en-têtes de colonnes sont introuvables") + ".")
