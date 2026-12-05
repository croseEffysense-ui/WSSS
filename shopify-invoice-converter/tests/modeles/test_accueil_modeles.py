"""Page d'accueil : cartes des modèles, résolution des logos, contrôle du modèle choisi, champ `logo` dans le Sheet."""
import io

from PIL import Image

from converter.analysis import AUTO_TABLE, METHOD_AUTO_TABLE, METHOD_TAIL, METHOD_TEMPLATE, Analysis, Candidate
from stockage.config import LOGO_DIR, load_json
from converter.formats import formats_from_doc, keep_logos, upsert_template
from converter.logos import (
    KIND_PROFILE, KIND_TEMPLATE, LOGO_EXTENSIONS, THUMB_SIZE, initials, logo_thumbnail, model_cards, resolve_logo, slugify,
)
from converter.model_check import LEVEL_INFO, LEVEL_SUCCESS, LEVEL_WARNING, check_model
from converter.models import LineItem


# ----------------------------- Logos -----------------------------
def test_slugify_and_initials():
    assert slugify("Vans (VF France)") == "vans-vf-france"
    assert slugify("Santa Cruz (Shiner)") == "santa-cruz-shiner"
    assert slugify("Carhartt WIP") == "carhartt-wip" and slugify("Éléphant & Co") == "elephant-co"
    assert initials("Carhartt WIP") == "CW" and initials("Santa Cruz (Shiner)") == "SC"
    assert initials("V7") == "V7" and initials("Vans (VF France)") == "VA" and initials("") == "?"


def test_resolve_logo_declared_then_slug_then_none(tmp_path):
    (tmp_path / "logo-x.png").write_bytes(b"x")
    (tmp_path / "santa-cruz-shiner.jpg").write_bytes(b"x")
    assert resolve_logo("logo-x.png", "Peu importe", tmp_path) == tmp_path / "logo-x.png"
    # fichier déclaré absent -> slug du nom
    assert resolve_logo("absent.png", "Santa Cruz (Shiner)", tmp_path) == tmp_path / "santa-cruz-shiner.jpg"
    assert resolve_logo("", "Santa Cruz (Shiner)", tmp_path) == tmp_path / "santa-cruz-shiner.jpg"
    assert resolve_logo("", "Inconnu", tmp_path) is None
    # seul le nom de fichier compte : pas de sortie du dossier des logos
    (tmp_path / "sub").mkdir()
    assert resolve_logo("../logo-x.png", "Inconnu", tmp_path / "sub") is None
    assert resolve_logo("..", "Inconnu", tmp_path) is None


def test_resolve_logo_ignores_case(tmp_path):
    # en ligne (Linux), « Obey.WEBP » n'est pas « obey.webp » : la recherche ignore les majuscules
    (tmp_path / "Obey.WEBP").write_bytes(b"x")
    (tmp_path / "Logo-V7.JPG").write_bytes(b"x")
    found = resolve_logo("", "Obey", tmp_path)
    assert found is not None and found.is_file() and found.name.lower() == "obey.webp"
    found = resolve_logo("logo-v7.jpg", "Autre nom", tmp_path)
    assert found is not None and found.is_file() and found.name.lower() == "logo-v7.jpg"


def test_resolve_logo_from_acronym_prefix_or_typo(tmp_path):
    # noms du Sheet en ligne différents des fichiers : sigle entre parenthèses, début de nom commun, faute de frappe
    for f in ("vpm.png", "v7.jpg", "santa-cruz-shiner.jpg", "vans-vf-france.png", "adidas.webp"):
        (tmp_path / f).write_bytes(b"x")
    found = lambda name: (resolve_logo("", name, tmp_path) or tmp_path).name  # noqa: E731
    assert found("Village PM (VPM)") == "vpm.png"  # précision entre parenthèses
    assert found("V7 Distribution (V7)") == "v7.jpg" and found("V7 Distribution") == "v7.jpg"
    assert found("Santa Cruz") == "santa-cruz-shiner.jpg"  # début du nom du fichier, mots entiers
    assert found("Sante cruz") == "santa-cruz-shiner.jpg"  # faute de frappe sur un nom assez long
    # jamais de rapprochement hasardeux : pastille d'initiales
    for name in ("Van", "Vens", "Adidos", "Santa Monica", "Village", "Inconnu"):
        assert resolve_logo("", name, tmp_path) is None, name


def test_shipped_logo_files_are_real_images_with_a_standard_extension():
    # chaque fichier de assets/logos est lisible et porte son vrai format (un WebP nommé .svg n'est jamais trouvé)
    for path in LOGO_DIR.iterdir():
        assert path.suffix.lower() in LOGO_EXTENSIONS, path.name
        with Image.open(path) as img:
            assert img.format.lower() in {"png", "jpeg", "webp"} and img.size[0] > 0, path.name


def test_shipped_logos_all_resolve_and_render_at_fixed_size():
    doc = load_json("supplier_formats.json")
    for entry in doc["formats"]:
        path = resolve_logo(entry.get("logo", ""), entry["name"], LOGO_DIR)
        assert path is not None and path.name == entry["logo"], entry["name"]
        img = Image.open(io.BytesIO(logo_thumbnail(path, entry["name"])))
        assert img.size == THUMB_SIZE


def test_unreadable_or_missing_logo_gives_badge(tmp_path):
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"pas une image")
    for path in (broken, None):
        img = Image.open(io.BytesIO(logo_thumbnail(path, "Carhartt WIP")))
        assert img.size == THUMB_SIZE


def test_model_cards_follow_config_order_and_skip_invalid():
    doc = {"formats": [
        {"name": "Zeta", "columns": ["qty", "total"], "logo": "zeta.png"},
        {"name": "Alpha", "table": {"sku": "Réf", "qty": "Qté"}, "match": "FR1"},
        {"name": "Invalide", "columns": ["total"]},  # sans Qté : ignoré par formats_from_doc
        {"name": "Mid", "table": {"sku": "Code", "qty": "Qty"}},
    ]}
    profiles, templates, problems = formats_from_doc(doc)
    cards = model_cards(doc, profiles, templates)
    assert [c.name for c in cards] == ["Zeta", "Alpha", "Mid"] and problems
    assert [c.kind for c in cards] == [KIND_PROFILE, KIND_TEMPLATE, KIND_TEMPLATE]
    assert cards[0].logo == "zeta.png" and cards[1].logo == ""


def test_model_cards_show_file_types():
    # badges de la carte : PDF par défaut (modèles existants), CSV/XLSX pour un modèle tableur, les deux si mélangés
    doc = {"formats": [
        {"name": "Pdf seul", "table": {"sku": "Réf", "qty": "Qté"}},
        {"name": "Mixte", "table": {"sku": "Réf", "qty": "Qté"}},
        {"name": "Mixte", "table": {"sku": "Code produit", "qty": "Quantité livrée"}, "source": "tableur", "version": 2},
        {"name": "Tableur", "table": {"sku": "Code", "qty": "Qté"}, "source": "tableur"},
    ]}
    profiles, templates, problems = formats_from_doc(doc)
    cards = {c.name: c for c in model_cards(doc, profiles, templates)}
    assert not problems
    assert cards["Pdf seul"].sources == ("pdf",) and cards["Tableur"].sources == ("tableur",)
    assert cards["Mixte"].sources == ("pdf", "tableur") and cards["Mixte"].versions == 2


def test_shipped_config_gives_one_card_per_supplier():
    # une carte par fournisseur ; chaque ligne de supplier_formats est une version de modèle (VPM : v1 et v2)
    doc = load_json("supplier_formats.json")
    profiles, templates, _ = formats_from_doc(doc)
    cards = model_cards(doc, profiles, templates)
    names = {str(f["name"]).strip().lower() for f in doc["formats"]}
    assert len(cards) == len(names) and sum(c.versions for c in cards) == len(doc["formats"])


def test_logo_kept_when_formats_are_saved_again():
    old = [{"name": "Adidas", "table": {"sku": "A", "qty": "Q"}, "logo": "adidas.webp", "notes": ""}]
    # éditeur de Paramètres : entrée reconstruite sans logo
    assert keep_logos(old, [{"name": "adidas", "table": {"sku": "A", "qty": "Q"}, "notes": "x"}])[0]["logo"] == "adidas.webp"
    assert keep_logos(old, [{"name": "Autre", "columns": ["qty"]}]) == [{"name": "Autre", "columns": ["qty"]}]
    # formulaire de modèle (upsert_template) : même nom -> logo conservé
    doc = upsert_template({"formats": old}, "Adidas", {"sku": "Art", "qty": "Qté"}, "FR58085480069")
    assert doc["formats"][0]["logo"] == "adidas.webp" and doc["formats"][0]["table"] == {"sku": "Art", "qty": "Qté"}


# ----------------------------- Contrôle du modèle choisi -----------------------------
def _items(n, warn=0):
    return [LineItem(sku=f"S{i}", qty=1, warnings=["!"] if i < warn else []) for i in range(n)]


TEMPLATES = {"Adidas": {"match": "FR58085480069"}, "Vans": {"match": "FR78353238520"}, "Sans TVA": {"match": ""}}


def _analysis(*candidates):
    return Analysis(text="facture", candidates=list(candidates))


def test_check_vat_found_is_success():
    a = _analysis(Candidate("Adidas", METHOD_TEMPLATE, _items(3), supplier_match=True),
                  Candidate("Vans", METHOD_TEMPLATE, _items(3)))
    c = check_model("Adidas", TEMPLATES, a)
    assert c.level == LEVEL_SUCCESS and c.suggestion is None and "FR58085480069" in c.message


def test_check_vat_absent_and_other_supplier_recognized():
    a = _analysis(Candidate("Adidas", METHOD_TEMPLATE, _items(3)),
                  Candidate("Vans", METHOD_TEMPLATE, _items(3), supplier_match=True),
                  Candidate(AUTO_TABLE, METHOD_AUTO_TABLE, _items(5)))
    c = check_model("Adidas", TEMPLATES, a)
    assert c.level == LEVEL_WARNING and c.suggestion == "Vans"
    assert "FR58085480069" in c.message and "Vans" in c.message


def test_check_other_supplier_recognized_even_with_fewer_lines():
    # Vans reconnu par sa TVA mais sans aucune ligne lue : proposé quand même
    a = _analysis(Candidate("Adidas", METHOD_TEMPLATE, _items(4)),
                  Candidate("Vans", METHOD_TEMPLATE, [], supplier_match=True))
    assert check_model("Adidas", TEMPLATES, a).suggestion == "Vans"


def test_check_vat_absent_nobody_recognized():
    a = _analysis(Candidate("Adidas", METHOD_TEMPLATE, _items(3)), Candidate(AUTO_TABLE, METHOD_AUTO_TABLE, _items(5)),
                  Candidate("Fin de ligne", METHOD_TAIL, _items(9)))
    c = check_model("Adidas", TEMPLATES, a)
    assert c.level == LEVEL_WARNING and c.suggestion is None and "absent" in c.message


def test_check_profile_without_vat_compares_with_auto_detection():
    tail = Candidate("Profil A", METHOD_TAIL, _items(2))
    better = Candidate("Profil B", METHOD_TAIL, _items(6))
    c = check_model("Profil A", TEMPLATES, _analysis(tail, better))
    assert c.level == LEVEL_WARNING and c.suggestion == "Profil B"
    # la détection automatique retient le même format : simple information
    c = check_model("Profil B", TEMPLATES, _analysis(tail, better))
    assert c.level == LEVEL_INFO and c.suggestion is None
    # un fournisseur reconnu par sa TVA l'emporte
    vans = Candidate("Vans", METHOD_TEMPLATE, _items(1), supplier_match=True)
    assert check_model("Profil B", TEMPLATES, _analysis(tail, better, vans)).suggestion == "Vans"


def test_check_profile_never_suggests_generic_table_or_unrecognized_template():
    a = _analysis(Candidate("Profil A", METHOD_TAIL, _items(1)), Candidate(AUTO_TABLE, METHOD_AUTO_TABLE, _items(8)))
    assert check_model("Profil A", TEMPLATES, a).suggestion is None
    a = _analysis(Candidate("Sans TVA", METHOD_TEMPLATE, _items(1)), Candidate("Adidas", METHOD_TEMPLATE, _items(8)))
    assert check_model("Sans TVA", TEMPLATES, a).suggestion is None


def test_check_without_text_is_info():
    assert check_model("Adidas", TEMPLATES, Analysis()).level == LEVEL_INFO


# ----------------------------- Champ logo dans Google Sheets -----------------------------
def test_sheets_roundtrip_keeps_logo():
    from stockage.sources import SHEET_OPTIONAL, T_FORMATS, SheetsStore, doc_to_sheets, sheets_to_doc
    from aides import FakeGateway, _local

    assert "Logo" in SHEET_OPTIONAL[T_FORMATS]
    doc = {"formats": [
        {"name": "Adidas", "table": {"sku": "Numéro d'Article", "qty": "Quantité Totale"}, "match": "FR58085480069",
         "logo": "adidas.webp", "notes": ""},
        {"name": "Fin de ligne", "columns": ["qty", "total"], "logo": "fin.png", "notes": "n"},
        {"name": "Sans logo", "columns": ["qty"], "notes": ""},
    ]}
    sheets = doc_to_sheets("supplier_formats.json", doc)
    header = sheets[T_FORMATS][0]
    assert "Logo" in header and sheets[T_FORMATS][1][header.index("Logo")] == "adidas.webp"
    assert sheets_to_doc("supplier_formats.json", sheets) == doc
    # Sheet créé avant l'ajout de la colonne : lu sans erreur, sans logo
    old_sheet = {"supplier_formats": [["name", "columns", "notes"], ["Vans", "Qté, Total", ""]]}
    assert "logo" not in sheets_to_doc("supplier_formats.json", old_sheet)["formats"][0]
    # amorçage du Sheet depuis les JSON livrés : les logos passent
    store = SheetsStore(FakeGateway(), seed=_local())
    assert [f.get("logo") for f in store.load("supplier_formats.json")["formats"]] == [
        f["logo"] for f in load_json("supplier_formats.json")["formats"]
    ]
