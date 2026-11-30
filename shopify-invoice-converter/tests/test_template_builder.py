"""Proposition automatique d'un modèle (lot 3) : test de référence sur les vraies factures (la proposition, sans
aucune correction, lit les mêmes lignes que le modèle enregistré), en-têtes aux libellés inconnus, et cas synthétiques."""
import string

import pytest

from converter.analysis import AUTO, analyze
from converter.identifiers import squash
from converter.quality import quality_report
from converter.table_parser import ROLE_HEADER
from converter.template_builder import (
    METHOD_LABELS, METHOD_VALUES, best_triplet, extend_description, guess_supplier_name, header_choices, infer_fields,
    propose_template,
)
from converter.identifiers import Identifier, KIND_DOMAIN
from test_real_invoices import EXPECTED, INVOICES, skip_until_model_reads
from test_table_parser import L

OWN = ["FR71419568217", "wallstreetskateshop.com"]


def _same_sku(proposed, saved, mapping):
    """Même référence, ou référence + « -coloris » quand la proposition recolle la colonne voisine (« Article + Couleur »)
    parce qu'une même référence imprimée couvre plusieurs coloris (ex. Carhartt I029208 en 892Y et 014L)."""
    return proposed == saved or (" + " in mapping.get("sku", "") and proposed.startswith(saved + "-"))


def _same_lines(proposal_items, saved_items, mapping, gross=True):
    a, b = _sig(proposal_items, gross), _sig(saved_items, gross)
    return len(a) == len(b) and all(_same_sku(x[0], y[0], mapping) and x[1:] == y[1:] for x, y in zip(a, b))


def _sig(items, gross=True):
    """Ce que lit un modèle, ligne par ligne. `gross=False` : sans le PU brut, qui ne change pas le CSV (le coût est le PU
    net ; un prix unique se range en brut ou en net selon le modèle, la lecture en fait le net dans les deux cas)."""
    return [(i.sku, i.size, i.qty, *((i.unit_price_gross,) if gross else ()), i.unit_price_net, i.total, i.public_price,
             i.description, i.barcode) for i in items]


# ----------------------------- Vraies factures -----------------------------
def _with_model_sizes(proposal_items, proposal, a, templates):
    """La taille écrite dans la désignation (option size_pattern) se choisit à l'écran 4, après la proposition : on
    l'applique à la proposition avant de la comparer au modèle enregistré."""
    from converter.template_builder import evaluate
    pattern = templates.get(a.chosen.name, {}).get("size_pattern")
    if not pattern or not proposal.mapping:
        return proposal_items
    return evaluate(a.pages, a.text, proposal.mapping, {**proposal.options, "size_pattern": pattern}).items


def _real(name):
    from converter.config import load_formats
    pdf = INVOICES / f"{name}.pdf"
    if not pdf.exists():
        pytest.skip(f"{pdf.name} absent")
    profiles, templates, _ = load_formats()
    a = analyze(pdf.read_bytes(), AUTO, profiles, templates)
    skip_until_model_reads(name, a, templates)
    return a, templates


@pytest.mark.skipif(not INVOICES.is_dir(), reason="dossier des factures fournisseurs absent")
@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_proposal_reads_the_same_lines_as_the_saved_model(name):
    a, templates = _real(name)
    proposal = propose_template(a.pages, a.text, OWN)
    assert _same_lines(_with_model_sizes(proposal.items, proposal, a, templates), a.items, proposal.mapping), proposal.mapping
    assert proposal.method == METHOD_LABELS and not proposal.problem
    assert squash(proposal.match) == squash(templates[a.chosen.name]["match"])  # TVA du fournisseur, jamais la nôtre
    assert proposal.evaluation.total is not None  # total imprimé retrouvé
    assert proposal.options["reference"]["lines"] == len(a.items)
    r = quality_report(proposal.analysis, printed_total=proposal.evaluation.total.value, match=proposal.match,
                       name=templates[a.chosen.name].get("supplier", a.chosen.name), own=OWN, templates=templates, replacing=True)
    assert r.can_save, r.text()


def _rename_headers(a):
    """Libellés d'en-tête remplacés par des mots inconnus de même longueur (même largeur imprimée)."""
    heads = {(lt.page, lt.y) for lt in a.chosen.trace.lines if lt.role == ROLE_HEADER}
    names: dict[str, str] = {}
    for lines in a.pages:
        for line in lines:
            if (line.page, round(line.top, 1)) in heads:
                for w in line.words:
                    if w.text not in names:
                        n = len(names)
                        code = "Z" + string.ascii_lowercase[n % 26] + string.ascii_lowercase[(n // 26) % 26]
                        names[w.text] = (code + "q" * len(w.text))[: max(len(w.text), 3)]
                    w.text = names[w.text]


UNKNOWN_LABELS_OK = {"Carhartt", "Encore", "Santa Cruz", "V7", "VPM V1"}  # déduits des seules valeurs


@pytest.mark.skipif(not INVOICES.is_dir(), reason="dossier des factures fournisseurs absent")
@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_unknown_header_labels_are_deduced_from_values_or_blocked(name):
    a, templates = _real(name)
    saved = list(a.items)
    _rename_headers(a)
    proposal = propose_template(a.pages, a.text, OWN)
    items = _with_model_sizes(proposal.items, proposal, a, templates)
    if name in UNKNOWN_LABELS_OK:
        assert _same_lines(items, saved, proposal.mapping, gross=False) and proposal.method == METHOD_VALUES, proposal.mapping
    elif not _same_lines(items, saved, proposal.mapping, gross=False):
        # jamais un modèle faux en silence : ce qui n'est pas reconnu est bloqué par les contrôles
        r = quality_report(proposal.analysis, match=proposal.match, name=name, own=OWN) if proposal.analysis else None
        assert proposal.problem or (r is not None and not r.can_save)


# ----------------------------- Cas synthétiques -----------------------------
def test_triplet_finds_discount_and_prefers_plain_integer_quantity():
    header = L(1, 10, ("Ref", 20), ("Label", 80), ("Aa", 250), ("Bb", 300), ("Cc", 360))
    lines = [L(1, 30 + 10 * n, (f"AB-{n}0", 20), ("Tee", 80), (str(q), 250), (p, 300), (t, 360))
             for n, (q, p, t) in enumerate([(2, "10,00", "19,00"), (1, "30,00", "28,50"), (4, "5,00", "19,00")])]
    from converter.table_parser import _merge_header, _set_zones
    cols = _merge_header([header])
    _set_zones(cols)
    tri = best_triplet(cols, lines)
    assert (cols[tri.qty].label, cols[tri.price].label, cols[tri.total].label) == ("Aa", "Bb", "Cc") and tri.factor == 0.95
    infer_fields(cols, lines)
    assert {c.label: c.field for c in cols} == {"Ref": "sku", "Label": "description", "Aa": "qty", "Bb": "unit_price_gross", "Cc": "total"}
    # Qté × PU = PU × Qté : la quantité est celle écrite sans décimales
    swap = [L(1, 30 + 10 * n, (f"AB-{n}0", 20), ("Tee", 80), (p, 250), (str(q), 300), (t, 360))
            for n, (q, p, t) in enumerate([(2, "54.00", "108.00"), (1, "59.00", "59.00"), (3, "20.00", "60.00")])]
    tri = best_triplet(cols, swap)
    assert cols[tri.qty].label == "Bb" and cols[tri.price].label == "Aa"


def test_extend_description_adds_word_columns_not_code_columns():
    header = L(1, 10, ("Produit", 20), ("Couleur", 140), ("Code", 240), ("Qty", 330), ("Total", 380))
    rows = [L(1, 30, ("Comanche BLACK", 20), ("CHARCOAL NBCK", 140), ("00FXX", 240), ("2", 332), ("90,00", 380)),
            L(1, 40, ("Opus Tee", 20), ("WHITE NUBUCK", 140), ("HZ02", 240), ("1", 332), ("45,00", 380))]
    from converter.table_parser import _merge_header, _set_zones
    cols = _merge_header([header])
    _set_zones(cols)
    cols[0].field = "description"
    assert extend_description(cols, rows)
    assert {c.label: c.field for c in cols}["Couleur"] == "description" and {c.label: c.field for c in cols}["Code"] is None


def test_header_choices_rank_the_line_above_aligned_numbers_first():
    page = [L(1, 5, ("Wall Street Skateshop", 20), ("Lyon France", 300)),
            L(1, 15, ("Conditions générales de vente", 20), ("Paiement comptant", 250), ("Merci", 400)),
            L(1, 40, ("Code", 20), ("Libelle", 80), ("Nombre", 250), ("Montant", 320)),
            L(1, 50, ("AB-100", 20), ("Tee", 80), ("2", 255), ("20,00", 320)),
            L(1, 60, ("AB-200", 20), ("Hoodie", 80), ("1", 255), ("50,00", 320))]
    choices = header_choices([page])
    assert choices and choices[0][0].text == "Code | Libelle | Nombre | Montant"


def test_page_break_label_is_proposed_when_it_recovers_the_next_page():
    header = L(1, 10, ("Ref", 20), ("Designation", 80), ("Qty", 250), ("Total", 320))
    p1 = [header, L(1, 30, ("AB-100", 20), ("Tee", 80), ("2", 252), ("20,00", 320)), L(1, 60, ("A reporter", 20), ("20,00", 320))]
    p2 = [L(2, 30, ("AB-200", 20), ("Hoodie", 80), ("1", 252), ("50,00", 320)), L(2, 60, ("Total HT", 20), ("70,00", 320))]
    proposal = propose_template([p1, p2], "Total HT 70,00", OWN)
    assert [i.sku for i in proposal.items] == ["AB-100", "AB-200"]
    assert proposal.options["page_break_labels"] == ["A reporter"] and proposal.options["total_label"] == "Total HT"


def test_repeated_letterhead_glued_to_a_description_is_proposed_as_ignored():
    header = L(1, 10, ("Ref", 20), ("Designation", 80), ("Qty", 250), ("Total", 320))
    letter = lambda p: L(p, 5, ("SHINER LTD Facture F-42 Page", 20), (f"{p}/2", 260))  # noqa: E731
    p1 = [letter(1), header, L(1, 30, ("AB-100", 20), ("Tee", 80), ("2", 252), ("20,00", 320))]
    p2 = [letter(2), L(2, 13, ("Suite du tee", 80)), L(2, 30, ("AB-200", 20), ("Hoodie", 80), ("1", 252), ("50,00", 320))]
    from converter.table_parser import parse_pages
    items, _ = parse_pages([p1, p2])
    assert items[0].description == "Tee LTD Facture F-42 Page Suite du tee"  # sans option : l'en-tête de lettre pollue
    proposal = propose_template([p1, p2], "Total HT 70,00", OWN)
    assert proposal.options["ignore_lines"] == ["SHINER LTD Facture"]  # sans n° de page ni de facture : vaut pour les suivantes
    assert [(i.sku, i.description) for i in proposal.items] == [("AB-100", "Tee Suite du tee"), ("AB-200", "Hoodie")]


def test_supplier_name_and_scan():
    assert guess_supplier_name([Identifier("village-pm.com", KIND_DOMAIN)]) == "Village Pm"
    assert guess_supplier_name([Identifier("shiner.co.uk", KIND_DOMAIN)]) == "Shiner"
    assert guess_supplier_name([]) == ""
    proposal = propose_template([[], []], "", OWN)
    assert proposal.problem and proposal.items == []
