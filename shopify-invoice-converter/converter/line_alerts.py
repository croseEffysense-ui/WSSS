"""Étape 2 : tableau des lignes lues, modifications de l'éditeur et alertes rattachées à chaque ligne.

Module pur (aucune dépendance à Streamlit). Une ligne avec un SKU donne exactement un produit (`df_to_items` puis
`normalize_item`, dans l'ordre) : les alertes d'un produit (extraction + normalisation) reviennent donc à sa ligne
par position. Les lignes sans SKU sont ignorées par `df_to_items` et n'ont pas d'alerte.
"""
from __future__ import annotations

import pandas as pd

from .models import EXTRACTION_ALERTS, LineItem, items_to_df, row_sku

STATUS = "État"
ALERTS = "Alertes"
ALERT_MARK = "⚠️"  # ligne en alerte, suivi du nombre d'alertes (status_cell) ; vide quand tout va bien
SEPARATOR = " | "  # même séparateur que la colonne « Alertes » de items_to_df
FIRST_LINE = 1  # numéro affiché de la première ligne (index du tableau)


def _unique(warnings) -> list[str]:
    """Alertes sans doublon ni texte vide, ordre conservé."""
    return list(dict.fromkeys(w for w in warnings if w))


def status_cell(alerts: list[str]) -> str:
    """Cellule État d'une ligne : « ⚠️ N » (N = alertes listées dans Alertes), vide sans alerte. Format unique, partagé
    par editor_frame et with_alerts : alerts_changed compare donc toujours deux valeurs écrites pareil."""
    return f"{ALERT_MARK} {len(alerts)}" if alerts else ""


def _numbered(df: pd.DataFrame) -> pd.DataFrame:
    """Lignes numérotées à partir de FIRST_LINE, comme dans le tableau affiché."""
    return df.set_axis(pd.RangeIndex(FIRST_LINE, FIRST_LINE + len(df)), axis=0)


def editor_frame(items: list[LineItem]) -> pd.DataFrame:
    """Tableau initial de l'étape 2 : colonne État en tête, alertes d'extraction gardées dans une colonne cachée."""
    df = items_to_df(items)
    df[EXTRACTION_ALERTS] = df[ALERTS]  # brutes : relues par df_to_items
    alerts = [_unique(str(a).split(SEPARATOR)) for a in df[ALERTS]]  # même dédoublonnage que line_alerts
    df[ALERTS] = [SEPARATOR.join(a) for a in alerts]
    df.insert(0, STATUS, [status_cell(a) for a in alerts])
    return _numbered(df)


def apply_editor_edits(df: pd.DataFrame, state: dict | None) -> pd.DataFrame:
    """Tableau après les modifications en attente de st.data_editor (même ordre que Streamlit : cellules, suppressions,
    ajouts). `state` = {"edited_rows": {position: {colonne: valeur}}, "deleted_rows": [positions], "added_rows": [...]} ;
    les positions désignent les lignes de `df`. `df` n'est pas modifié ; colonnes inconnues ignorées."""
    state = state or {}
    columns = list(df.columns)
    rows = [dict(zip(columns, values)) for values in df.itertuples(index=False, name=None)]
    for pos, changes in (state.get("edited_rows") or {}).items():
        pos = int(pos)
        if 0 <= pos < len(rows):
            rows[pos].update({c: v for c, v in changes.items() if c in columns})
    deleted = {int(p) for p in state.get("deleted_rows") or []}
    rows = [r for n, r in enumerate(rows) if n not in deleted]
    for added in state.get("added_rows") or []:
        rows.append({c: added.get(c) for c in columns})
    return _numbered(pd.DataFrame(rows, columns=columns))


def line_alerts(df: pd.DataFrame, product_warnings: list[list[str]]) -> list[list[str]]:
    """Alertes de chaque ligne du tableau (sans doublon, ordre conservé) : les produits sont rattachés, dans l'ordre,
    aux lignes qui ont un SKU ; une ligne sans SKU n'en a pas. `product_warnings` = Product.warnings de chaque produit."""
    produced = iter(product_warnings)
    out: list[list[str]] = []
    for _, row in df.iterrows():
        warnings = next(produced, []) if row_sku(row) else []
        out.append(_unique(warnings))
    return out


def with_alerts(df: pd.DataFrame, alerts: list[list[str]]) -> pd.DataFrame:
    """Copie du tableau avec les colonnes État et Alertes recalculées (seules colonnes modifiées)."""
    out = df.copy()
    out[STATUS] = [status_cell(a) for a in alerts]
    out[ALERTS] = [SEPARATOR.join(a) for a in alerts]
    return out


def alerts_changed(df: pd.DataFrame, alerts: list[list[str]]) -> bool:
    """Vrai si les colonnes État / Alertes affichées ne correspondent plus aux alertes calculées."""
    expected = with_alerts(df, alerts)
    return any(
        not df[c].fillna("").astype(str).reset_index(drop=True).equals(expected[c].astype(str).reset_index(drop=True))
        for c in (STATUS, ALERTS)
    )

