"""Assistant « Créer un modèle CSV/XLSX » : proposition et mesure d'un modèle sur un fichier tableur exemple.

Mêmes structures que pour un PDF (template_builder : Proposal, Evaluation, ColumnInfo, HeaderChoice) : l'assistant,
les contrôles (quality) et l'enregistrement sont communs ; seules la lecture et la proposition des colonnes changent.
Une colonne du fichier = une colonne du tableau (pas de positions : x0 / x1 = n° de colonne).
Module sans Streamlit : testable isolément.
"""
from __future__ import annotations

from typing import Optional

from .analysis import METHOD_TEMPLATE, Analysis, Candidate, split_non_product_lines
from .formats import SOURCE_TABULAR, supplier_in_text
from .identifiers import supplier_identifiers
from .quality import best_total, fees, line_total, printed_totals
from .tabular_reader import (
    HEADER_SEARCH_ROWS, Table, TabularOptions, comments, find_header_row, guess_mapping, looks_like_header, parse_rows,
    split_labels,
)
from .template_builder import ColumnInfo, Evaluation, HeaderChoice, Proposal, guess_supplier_name

METHOD_HEADERS = "en-têtes du fichier"
EXAMPLES = 3


def tabular_settings(table: Table, header: int) -> dict:
    """Réglages enregistrés dans un modèle tableur : type, feuille, ligne d'en-tête, séparateur, signature des en-têtes."""
    out = {"source": SOURCE_TABULAR, "header_row": str(header + 1), "headers": [h for h in table.headers(header) if h]}
    if table.sheet:
        out["sheet"] = table.sheet
    if table.separator:
        out["csv_sep"] = table.separator
    return out


def header_choices(table: Table) -> list[HeaderChoice]:
    """Lignes d'en-tête possibles (les premières lignes qui ressemblent à un en-tête), pour « l'en-tête n'est pas le bon »."""
    rows = table.rows
    out = [HeaderChoice(1, i, 1, " | ".join(c for c in rows[i] if c), 100)
           for i in range(min(len(rows), HEADER_SEARCH_ROWS)) if looks_like_header(rows[i], rows[i + 1 :])]
    return out


def column_infos(table: Table, header: int, mapping: dict[str, str]) -> list[ColumnInfo]:
    """Colonnes de l'en-tête, avec leur champ et 3 valeurs lues dessous."""
    fields = {p: f for f, label in mapping.items() for p in split_labels(f, label)}
    data = table.rows[header + 1 :]
    out = []
    for i, label in enumerate(table.headers(header)):
        if not label:
            continue
        examples = tuple(v for r in data if i < len(r) and (v := r[i].strip()))[:EXAMPLES]
        out.append(ColumnInfo(label, fields.get(label), examples, float(i), float(i + 1)))
    return out


def evaluate_tabular(table: Table, header: int, mapping: dict[str, str], options: Optional[dict] = None,
                     name: str = "Nouveau modèle", match: str = "") -> Evaluation:
    """Applique un modèle au fichier exemple exactement comme analyze_tabular le fera ensuite (frais retirés compris)."""
    options = options or {}
    items, trace = parse_rows(table, mapping, TabularOptions.from_template(options), header)
    kept, fee_items = split_non_product_lines(items)
    supplier = bool(match) and supplier_in_text(match, table.text)
    candidate = Candidate(name, METHOD_TEMPLATE, kept, trace, supplier_match=supplier, fees=fee_items)
    analysis = Analysis(text=table.text, text_source="fichier tableur", candidates=[candidate], chosen=candidate)
    analysis.notes += [f"💬 Commentaire du fichier : {c}" for c in comments(trace)]
    computed = sum(line_total(i) or 0.0 for i in kept) + sum(f.amount for f in fees(analysis))
    total = best_total(printed_totals(table.text), round(computed, 2)) if kept else None
    return Evaluation(dict(mapping), dict(options), METHOD_HEADERS, analysis, total)


def propose_tabular(table: Table, own: tuple[str, ...] | list[str] = (), header: Optional[int] = None) -> Proposal:
    """Modèle proposé pour le fichier exemple : ligne d'en-tête (ou celle choisie), champs devinés d'après les libellés."""
    proposal = Proposal(totals=printed_totals(table.text))
    proposal.identifiers = supplier_identifiers(table.text, own)
    proposal.supplier_name = guess_supplier_name(proposal.identifiers)
    proposal.headers = header_choices(table)
    if header is None:
        header = find_header_row(table.rows)
    if header is None:
        proposal.problem = ("Aucune ligne d'en-tête reconnue : indiquez le n° de la ligne qui contient les titres des "
                            "colonnes (Référence, Désignation, Quantité…).")
        return proposal
    headers = table.headers(header)
    proposal.header = HeaderChoice(1, header, 1, " | ".join(h for h in headers if h), 100)
    mapping = guess_mapping(headers, table.rows[header + 1 :])
    options = tabular_settings(table, header)
    best = evaluate_tabular(table, header, mapping, options, match=proposal.match)
    if best.total is not None:
        options["total_label"] = best.total.label
    options["reference"] = {"lines": len(best.items), "units": sum(i.qty for i in best.items),
                            **({"total": best.total.value} if best.total else {})}
    best.options = dict(options)
    proposal.mapping, proposal.options, proposal.method, proposal.evaluation = mapping, options, METHOD_HEADERS, best
    proposal.columns = column_infos(table, header, mapping)
    proposal.features = [f"En-tête en ligne {header + 1}" + (f" de la feuille « {table.sheet} »" if table.sheet else "")]
    if table.separator:
        proposal.features.append(f"CSV séparé par « {table.separator} » ({table.encoding})")
    if "sizes" in mapping:
        proposal.features.append(f"Tailles en colonnes : {mapping['sizes']}")
    if not best.items:
        proposal.problem = "En-tête trouvé, mais aucune ligne d'article lue : vérifiez la ligne d'en-tête et les colonnes."
    return proposal


def evaluate_file(file_name: str, data: bytes, mapping: dict[str, str], options: Optional[dict] = None, match: str = "") -> Evaluation:
    """Applique un modèle tableur à un AUTRE fichier du même fournisseur (validation croisée de l'assistant)."""
    from .tabular_reader import read_table

    opts = TabularOptions.from_template(options or {})
    table = read_table(file_name, data, opts.sheet, opts.csv_sep)
    header = find_header_row(table.rows, mapping, opts.header_row)
    return evaluate_tabular(table, header if header is not None else 0, mapping, options, match=match)
