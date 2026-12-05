"""Dépôt libre (PDF, CSV, XLSX) sur la carte d'un fournisseur : que faire du fichier (formats.drop_plan), champs repris
pour créer le modèle de l'autre type, rattachement au même fournisseur (une carte, deux badges)."""
from converter.formats import (
    DROP_CREATE, DROP_MISMATCH, DROP_READ, DROP_UNSUPPORTED, SOURCE_PDF, SOURCE_TABULAR, attach_choices, drop_plan,
    formats_from_doc, next_version, upsert_template,
)
from converter.logos import model_cards

PDF_ROW = {"name": "Carhartt WIP", "table": {"sku": "Réf", "qty": "Qté", "unit_price_net": "PU"}, "match": "FR12345678901",
           "logo": "carhartt.png", "default_vendor": "Carhartt WIP", "default_type": "Tshirt", "size_system": "US",
           "ignore_lines": ["Report"], "page_break_labels": ["A reporter"], "total_label": "Total HT"}
TAB_ROW = {"name": "V7", "table": {"sku": "Code produit", "qty": "Quantité livrée"}, "source": "tableur", "version": 2}


def _load(*rows):
    doc = {"formats": [dict(r) for r in rows]}
    profiles, templates, problems = formats_from_doc(doc)
    assert not problems
    return doc, profiles, templates


def test_pdf_only_supplier_and_xlsx_proposes_prefilled_creation():
    _, _, templates = _load(PDF_ROW)
    plan = drop_plan(templates, "Carhartt WIP", "export.XLSX", SOURCE_PDF)
    assert plan.action == DROP_CREATE and plan.source == SOURCE_TABULAR and plan.model == "Carhartt WIP"
    assert plan.message == "Carhartt WIP n'a pas encore de modèle CSV/XLSX."
    # identité reprise ; colonnes et options de lecture PDF jamais reprises ; pas de n° de TVA pour un tableur
    assert plan.seed == {"default_vendor": "Carhartt WIP", "default_type": "Tshirt", "size_system": "US"}
    # un PDF sur le même fournisseur : lecture normale, avec la version actuelle
    assert drop_plan(templates, "Carhartt WIP", "facture.pdf", SOURCE_PDF).action == DROP_READ


def test_tabular_only_supplier_and_pdf_proposes_creation_too():
    _, _, templates = _load({**TAB_ROW, "version": 1, "match": "V7 DISTRIBUTION"})
    plan = drop_plan(templates, "V7", "facture.pdf", SOURCE_TABULAR)
    assert plan.action == DROP_CREATE and plan.source == SOURCE_PDF and plan.seed == {"match": "V7 DISTRIBUTION"}


def test_both_types_switch_to_the_file_type_without_losing_it():
    _, _, templates = _load({**PDF_ROW, "name": "V7"}, TAB_ROW)
    tab_key = next(k for k, t in templates.items() if t.get("source") == "tableur")
    # après le dépôt, le type affiché suit l'extension : lecture avec la version tableur actuelle
    plan = drop_plan(templates, "V7", "Commande V7.xlsx", SOURCE_TABULAR)
    assert plan.action == DROP_READ and plan.model == tab_key
    # type changé à la main sur PDF : le fichier est gardé, retour vers CSV/XLSX proposé
    plan = drop_plan(templates, "V7", "Commande V7.xlsx", SOURCE_PDF)
    assert plan.action == DROP_MISMATCH and plan.source == SOURCE_TABULAR and plan.model == tab_key
    assert "Commande V7.xlsx" in plan.message and "PDF" in plan.message
    assert drop_plan(templates, "V7", "V7.pdf", SOURCE_PDF).action == DROP_READ


def test_created_tabular_model_is_attached_to_the_same_supplier():
    doc, _, templates = _load(PDF_ROW)
    plan = drop_plan(templates, "Carhartt WIP", "export.xlsx", SOURCE_PDF)
    # ce que l'assistant enregistre : nouvelle version du même nom, identité reprise, réglages tableur
    doc = upsert_template(doc, "Carhartt WIP", {"sku": "Code", "qty": "Quantité livrée"}, "",
                          size_system=plan.seed["size_system"], default_vendor=plan.seed["default_vendor"],
                          options={"source": SOURCE_TABULAR, "header_row": "1", "headers": ["Code", "Quantité livrée"]},
                          version=next_version(doc, "Carhartt WIP"), created="2026-12-05")
    profiles, templates, problems = formats_from_doc(doc)
    cards = model_cards(doc, profiles, templates)
    assert not problems and [c.name for c in cards] == ["Carhartt WIP"]
    assert cards[0].sources == (SOURCE_PDF, SOURCE_TABULAR) and cards[0].versions == 2 and cards[0].logo == "carhartt.png"
    # désormais lu directement, sans proposition de création ; la version PDF est inchangée
    assert drop_plan(templates, "Carhartt WIP", "export.xlsx", SOURCE_TABULAR).action == DROP_READ
    assert templates["Carhartt WIP"]["table"] == PDF_ROW["table"]


def test_legacy_column_format_and_unknown_extension():
    _, profiles, templates = _load({"name": "Ancien", "columns": ["qty", "unit_price_net", "total"]})
    assert "Ancien" in profiles
    assert drop_plan(templates, "Ancien", "f.pdf").action == DROP_READ  # format « colonnes » : PDF seulement
    assert drop_plan(templates, "Ancien", "f.xlsx").action == DROP_UNSUPPORTED
    assert drop_plan(templates, "Ancien", "f.xlsm").action == DROP_UNSUPPORTED


def test_attach_choices_sorted_without_case_or_accents():
    _, _, templates = _load({**PDF_ROW, "name": "vans"}, {**PDF_ROW, "name": "Éléments"}, {**PDF_ROW, "name": "Adidas"},
                            {**TAB_ROW, "name": "Adidas", "version": 2})
    assert attach_choices(templates) == ["Adidas", "Éléments", "vans"]


# ----------------------------- Pictogrammes des cartes d'action -----------------------------
def _icon_pixels(kind, plus=False):
    import io

    from PIL import Image

    from converter.logos import THUMB_SIZE, action_icon

    img = Image.open(io.BytesIO(action_icon(kind, plus)))
    assert img.format == "PNG" and img.size == THUMB_SIZE  # même format que les logos fournisseurs
    return img.convert("RGB")


def _share(img, test):
    colors = img.getcolors(maxcolors=img.width * img.height)  # [(nombre de pixels, couleur)]
    return sum(n for n, c in colors if test(*c)) / (img.width * img.height)


def test_action_icons_are_png_of_card_size_with_their_colors():
    from converter.logos import ICON_AUTO, ICON_PDF, ICON_TABULAR

    red = lambda r, g, b: r > 150 and g < 90 and b < 90  # noqa: E731
    green = lambda r, g, b: g > 110 and r < 90 and b < 110  # noqa: E731
    pdf, tab, auto = _icon_pixels(ICON_PDF, True), _icon_pixels(ICON_TABULAR, True), _icon_pixels(ICON_AUTO)
    assert _share(pdf, red) > 0.03 and _share(pdf, green) == 0  # bandeau rouge « PDF »
    assert _share(tab, green) > 0.03 and _share(tab, red) == 0  # grille verte
    assert _share(auto, red) == 0 and _share(auto, green) == 0  # loupe neutre
    for img in (pdf, tab, auto):  # fond blanc et marge des logos : coins vides, dessin centré
        w, h = img.size
        assert img.getpixel((0, 0)) == img.getpixel((w - 1, h - 1)) == (255, 255, 255)
        assert all(img.getpixel((x, 1)) == (255, 255, 255) for x in range(w))  # rien dans la marge haute
    assert _icon_pixels(ICON_PDF, True).tobytes() != _icon_pixels(ICON_PDF).tobytes()  # médaillon « + »
