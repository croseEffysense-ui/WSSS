"""Répartition par type d'article (indicateurs de l'étape 2)."""
from converter.breakdown import DEFAULT_ICON, UNKNOWN_ICON, UNKNOWN_LABEL, type_breakdown, type_icon
from converter.normalizer import Product

RULES = [
    {"type_key": "tee", "kind": "apparel", "label": "T-Shirt", "keywords": ["tee"]},
    {"type_key": "cap", "kind": "cap", "label": "Casquette", "keywords": ["cap"]},
    {"type_key": "shoes", "kind": "other", "label": "Chaussures", "keywords": ["shoe"]},
    {"type_key": "hoodie", "kind": "apparel", "label": "Hoodie", "keywords": ["hoodie"]},
    {"type_key": "crew", "kind": "apparel", "label": "Crewneck", "keywords": ["crewneck"]},
]


def _product(sku, qty=1, cost=10.0, type_key="tee", product_type="T-Shirt", kind="apparel"):
    return Product(title="Test", handle="test", vendor="", product_type=product_type, type_key=type_key, kind=kind,
                   tags="", sku=sku, barcode="", price=None, cost=cost, qty=qty, weight_g=0)


def test_types_multiples_tries_par_unites_decroissantes():
    products = [
        _product("T1", qty=3), _product("T2", qty=2),
        _product("C1", qty=10, type_key="cap", product_type="Casquette", kind="cap"),
        _product("S1", qty=5, type_key="shoes", product_type="Chaussures", kind="other"),
    ]
    rows = type_breakdown(products, RULES)
    assert [(r.label, r.units, r.refs) for r in rows] == [("Casquette", 10, 1), ("Chaussures", 5, 1), ("T-Shirt", 5, 2)]
    assert [r.icon for r in rows] == ["🧢", "👟", "👕"]  # égalité d'unités : départage par libellé
    assert rows[2].value == 50.0


def test_type_vide_en_tete_et_signale():
    products = [_product("T1", qty=8), _product("X1", qty=2, type_key="", product_type="", kind="other"),
                _product("X2", qty=1, type_key="", product_type="", kind="other")]
    rows = type_breakdown(products, RULES)
    assert rows[0].unknown and rows[0].label == UNKNOWN_LABEL and rows[0].icon == UNKNOWN_ICON
    assert (rows[0].units, rows[0].refs) == (3, 2)
    assert not rows[1].unknown


def test_type_shopify_vide_repli_sur_le_label_de_la_regle():
    rows = type_breakdown([_product("H1", qty=2, type_key="hoodie", product_type="")], RULES)
    assert rows[0].label == "Hoodie" and rows[0].shopify_type_missing and not rows[0].unknown


def test_meme_product_type_regroupe_plusieurs_type_key():
    products = [_product("H1", type_key="hoodie", product_type="Sweat"), _product("C1", type_key="crew", product_type="Sweat")]
    rows = type_breakdown(products, RULES)
    assert len(rows) == 1 and (rows[0].label, rows[0].units, rows[0].refs) == ("Sweat", 2, 2)


def test_quantites_nulles_et_cout_absent():
    products = [_product("T1", qty=0), _product("T1", qty=0), _product("C1", qty=4, cost=None, type_key="cap",
                                                                        product_type="Casquette", kind="cap")]
    rows = type_breakdown(products, RULES)
    assert [(r.label, r.units, r.refs, r.value) for r in rows] == [("Casquette", 4, 1, 0.0), ("T-Shirt", 0, 1, 0.0)]


def test_coherence_avec_le_total_des_unites_et_la_valeur():
    products = [_product(f"S{n}", qty=n, cost=1.5 * n, type_key=k, product_type=t)
                for n, (k, t) in enumerate([("tee", "T-Shirt"), ("cap", ""), ("", ""), ("shoes", "Chaussures")] * 3)]
    rows = type_breakdown(products, RULES)
    assert sum(r.units for r in rows) == sum(p.qty for p in products)
    assert abs(sum(r.value for r in rows) - sum((p.cost or 0) * p.qty for p in products)) < 1e-9


def test_liste_vide_et_icones_de_repli():
    assert type_breakdown([], RULES) == []
    assert type_icon("inconnu", "wheel") == "🛞"
    assert type_icon("inconnu", "inconnu") == DEFAULT_ICON
