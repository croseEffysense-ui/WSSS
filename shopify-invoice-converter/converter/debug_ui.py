"""Mode debug : montre ce que l'application lit dans un PDF (texte, positions, colonnes, lignes, méthodes testées),
et le bandeau « modèle fournisseur utilisé ». La création et la modification d'un modèle passent par l'assistant
(case « ➕ Créer un nouveau modèle » de l'accueil, ou « ✏️ Modifier ce modèle » : template_wizard_ui.py)."""
from __future__ import annotations

from typing import Optional

import pandas as pd
import streamlit as st

from .analysis import METHOD_TAIL, METHOD_TEMPLATE, Analysis
from .formats import TABLE_FIELDS
from .identifiers import identifier_suggestions  # noqa: F401 - conservé ici pour les appels existants
from .models import items_to_df
from .table_parser import ROLE_CONT, ROLE_FOOTER, ROLE_GROUP, ROLE_HEADER, ROLE_IGNORED, ROLE_ITEM, ROLE_OUTSIDE

ROLE_ICONS = {
    ROLE_HEADER: "🟨", ROLE_ITEM: "🟩", ROLE_CONT: "🟦", ROLE_FOOTER: "🟥", ROLE_IGNORED: "▫️", ROLE_OUTSIDE: "⬜", ROLE_GROUP: "🟪",
}


def render_debug(a: Analysis, key: str) -> None:
    """Panneau de debug complet pour une analyse de PDF. `key` rend les widgets uniques par document."""
    st.subheader("🐞 Debug · ce que l'application lit dans ce PDF")
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Pages", len(a.pages) or "?")
    m2.metric("Mots positionnés", sum(len(line.words) for page in a.pages for line in page))
    m3.metric("Méthodes testées", len(a.candidates))
    m4.metric("Articles retenus", len(a.items))
    st.caption(f"Texte brut lu par : {a.text_source or '—'}")
    for note in a.notes:
        st.caption(f"ℹ️ {note}")

    t_methods, t_cols, t_lines, t_cells, t_text, t_words = st.tabs(
        ["Méthodes testées", "Colonnes", "Lignes analysées", "Cellules par article", "Texte brut", "Mots (x, y)"]
    )
    with t_methods:
        _methods_tab(a, key)
    with t_cols:
        _columns_tab(a)
    with t_lines:
        _lines_tab(a, key)
    with t_cells:
        trace = a.table_trace
        if trace and trace.cells:
            st.caption("Texte lu sous chaque en-tête, sur la ligne de chaque article (avant conversion en nombres).")
            st.dataframe(pd.DataFrame(trace.cells), width="stretch", hide_index=True)
        else:
            st.info("Aucun article lu par colonnes.")
    with t_text:
        st.caption("Texte utilisé par les formats « colonnes de fin de ligne ».")
        st.code(a.text or "(vide)", language=None)
        st.download_button("📥 Télécharger le texte", (a.text or "").encode("utf-8"), file_name="texte_pdf.txt", key=f"dbg-dl-{key}")
    with t_words:
        _words_tab(a, key)


def _methods_tab(a: Analysis, key: str) -> None:
    st.caption(
        "En détection automatique, la méthode retenue est celle qui reconnaît le fournisseur (texte « identifiant » "
        "d'un modèle), puis celle qui donne le plus de lignes sans alerte."
    )
    rows = [
        {
            "Retenu": "✅" if c is a.chosen else "",
            "Format": c.name,
            "Méthode": c.method,
            "Articles": len(c.items),
            "Sans alerte": c.ok,
            "Fournisseur reconnu": "oui" if c.supplier_match else "",
            "Lecture": c.describe(),
        }
        for c in sorted(a.candidates, key=lambda c: c.score, reverse=True)
    ]
    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
    with_items = [c for c in a.candidates if c.items]
    if with_items:
        names = [c.name for c in with_items]
        default = names.index(a.chosen.name) if a.chosen and a.chosen.name in names else 0
        pick = st.selectbox("Voir les lignes extraites par", names, index=default, key=f"dbg-pick-{key}")
        st.dataframe(items_to_df(with_items[names.index(pick)].items), width="stretch", hide_index=True)


def _columns_tab(a: Analysis) -> None:
    trace = a.table_trace
    if not trace or not trace.columns:
        st.info(trace.problem if trace and trace.problem else "Lecture par colonnes indisponible pour ce PDF.")
        return
    if a.chosen and a.chosen.method == METHOD_TAIL:
        st.caption("Le format retenu n'utilise pas les colonnes ; voici ce qu'aurait donné la détection automatique des en-têtes.")
    st.caption(
        "Chaque nombre est rangé sous l'en-tête le plus proche (aligné à droite ou centré). "
        "Les colonnes sans champ (Remise, TVA, Taille…) sont lues mais ignorées."
    )
    st.dataframe(
        pd.DataFrame([
            {
                "En-tête sur la facture": c.label,
                "Champ": TABLE_FIELDS.get(c.field, "— ignorée"),
                "x début": round(c.x0, 1),
                "x fin": round(c.x1, 1),
            }
            for c in trace.columns
        ]),
        width="stretch",
        hide_index=True,
    )
    if trace.problem:
        st.warning(trace.problem)


def _lines_tab(a: Analysis, key: str) -> None:
    trace = a.table_trace
    if not trace or not trace.lines:
        st.info("Aucune ligne positionnée (PDF scanné ou illisible ?).")
        return
    st.caption(" · ".join(f"{icon} {role}" for role, icon in ROLE_ICONS.items()))
    show_outside = st.toggle("Afficher aussi les lignes hors tableau (adresses, pied de page…)", key=f"dbg-out-{key}")
    rows = [
        {"Page": lt.page, "y": lt.y, "Rôle": f"{ROLE_ICONS.get(lt.role, '')} {lt.role}", "Texte": lt.text, "Pourquoi": lt.detail}
        for lt in trace.lines
        if show_outside or lt.role != ROLE_OUTSIDE
    ]
    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True, height=min(35 * len(rows) + 40, 600))


def _words_tab(a: Analysis, key: str) -> None:
    if not a.pages:
        st.info("Positions des mots indisponibles.")
        return
    page = st.selectbox("Page", range(1, len(a.pages) + 1), key=f"dbg-page-{key}")
    st.caption("Coordonnées en points PDF (x de gauche à droite, y de haut en bas). Utile pour comprendre un alignement.")
    st.dataframe(
        pd.DataFrame([
            {"y": round(w.top, 1), "x début": round(w.x0, 1), "x fin": round(w.x1, 1), "Mot": w.text}
            for line in a.pages[page - 1]
            for w in line.words
        ]),
        width="stretch",
        hide_index=True,
        height=400,
    )


def supplier_status(a: Analysis, templates: dict[str, dict]) -> tuple[str, str, Optional[dict]]:
    """(niveau « success » | « info » | « warning », message, modèle utilisé ou None) pour le bandeau sous le PDF."""
    chosen = a.chosen
    template = templates.get(chosen.name) if chosen and chosen.method == METHOD_TEMPLATE else None
    if template and chosen.supplier_match:
        return "success", f"🏷️ Modèle fournisseur utilisé : **{chosen.name}** — reconnu grâce à « {template['match']} » dans le PDF.", template
    if template:
        reason = f"son identifiant « {template['match']} » est absent de ce PDF" if template.get("match") else "il n'a pas d'identifiant"
        return "info", f"🏷️ Modèle fournisseur utilisé : **{chosen.name}** (choisi dans la liste ; {reason}).", template
    if chosen:
        return "warning", (
            f"🏷️ **Aucun modèle fournisseur** ne correspond à ce PDF : il a été lu avec « {chosen.name} ». "
            "Créez-en un depuis l'accueil (« ➕ Créer un nouveau modèle ») pour que ses prochaines factures soient reconnues."
        ), None
    return "warning", "🏷️ **Aucun modèle fournisseur** ne correspond à ce PDF. Créez-en un depuis l'accueil (➕).", None


def render_supplier_section(a: Analysis, templates: dict[str, dict], key: str) -> None:
    """Bandeau « modèle fournisseur utilisé » (mode debug). `key` est conservé pour la compatibilité des appels."""
    level, message, _ = supplier_status(a, templates)
    getattr(st, level)(message)
