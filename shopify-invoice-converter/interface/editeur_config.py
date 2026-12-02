"""Interface Streamlit de consultation / édition des fichiers de configuration JSON.

Validation et tri des tableaux (purs, testables sans Streamlit) : tables_config.py ; fiches familles / marques /
collections (regroupement des documents et décomposition inverse) : fiches_config.py.
"""
from __future__ import annotations

import json
from dataclasses import replace
from typing import Callable

import pandas as pd
import streamlit as st

from converter.breakdown import type_icon
from converter.normalizer import color_reads, color_tag
from converter.formats import FIELD_LABELS, TABLE_FIELDS, entry_version, is_archived, keep_hidden_fields, profiles_from_doc
from converter.sizes import DOC_SIZES, SIZE_SYSTEMS, chart_names, validate_charts

from stockage.config import get_store, load_json, save_json
from stockage.fiches_config import (
    ERROR, KIND_CHOICES, SCREEN_BRANDS, SCREEN_COLLECTIONS, SCREEN_FAMILIES, SCREEN_SIZES, SCREEN_WORDS, BrandRow,
    Family, Problem, apply_collection_list, brand_problems, brands_from_docs, chart_usage, collection_usage,
    TAG_AS_COLOR, color_example, color_hints, color_labels, color_problems, color_rows_from_rules, color_status,
    docs_from_brands, docs_from_families, families_from_docs, family_problems, move_family, new_type_key,
    parse_keywords, remove_family, rename_chart, rules_from_color_rows, suggest_color_groups, templates_using_family,
    try_designation, upsert_family, word_list_conflicts,
)
from stockage.sources import DEFAULT_COLOR_LABELS, DOC_COLLECTIONS, DOC_FORMATS, DOC_MAPPING, DOC_RULES
from stockage.tables_config import (
    FORMAT_COLUMNS, clean_list, sort_section, text_df, validate_color_rows, validate_formats, validate_size_charts,
    validate_templates,
)

from .etat import CATALOG_SCREENS, S_SHEET, SETTINGS, SUPPLIERS_TITLE, catalog_section, open_section, ss
from .theme import mark_columns


# ----------------------------- Helpers UI -----------------------------
def _ver() -> int:
    """Version des éditeurs : changée après un tri pour que les tableaux se réaffichent dans le nouvel ordre."""
    return st.session_state.get("cfg_editor_ver", 0)


def _bump() -> None:
    """Après un enregistrement : les éditeurs et les fiches se réaffichent avec les valeurs enregistrées."""
    st.session_state["cfg_editor_ver"] = _ver() + 1


def _sort_button(doc_name: str, data: dict, section: str = "", help: str = "") -> None:
    """Bouton « Trier A → Z » : trie la section et l'enregistre aussitôt."""
    if st.button(
        "🔤 Trier A → Z", key=f"sort_{doc_name}_{section}",
        help=(help + " " if help else "") + "Trie par ordre alphabétique et enregistre aussitôt "
        "(enregistrez d'abord vos modifications en cours, elles seraient perdues).",
    ):
        if _save(doc_name, sort_section(doc_name, data, section), data):
            _bump()
            st.rerun(scope="fragment")


def _show_errors(errors: list[str]) -> None:
    for e in errors:
        st.error(e)


def _show_problems(problems: list[Problem]) -> None:
    """Erreurs (bloquantes) en rouge ⛔, alertes en orange ⚠️ ; le Type Shopify manquant en rouge sans bloquer."""
    for p in problems:
        if p.level == ERROR:
            st.error(f"⛔ {p.message}")
        elif "Type Shopify manquant" in p.message:
            st.error(f"⚠️ {p.message}")
        else:
            st.warning(f"⚠️ {p.message}")


def _save(name: str, data: dict, comment_from: dict, toast: bool = True) -> bool:
    """Sauvegarde en conservant la clé _comment ; retourne True si OK."""
    if "_comment" in comment_from:
        data = {"_comment": comment_from["_comment"], **data}
    try:
        save_json(name, data)
    except OSError as exc:
        st.error(str(exc))
        return False
    if toast:
        st.toast("Modifications enregistrées ✅")
    return True


def _save_changed(docs: list[tuple[str, dict, dict]]) -> bool:
    """Enregistre, dans l'ordre donné, les documents (nom, nouveau, ancien) qui ont changé ; s'arrête à la 1ʳᵉ erreur."""
    return all(new == old or _save(name, new, old, toast=False) for name, new, old in docs)


def _goto(section: str) -> None:
    """Callback : ouvre un autre écran du catalogue (menu de gauche) ; render_business_config relance la page."""
    st.session_state["settings_section"] = st.session_state["w_section"] = catalog_section(section)


def _txt(value) -> str:
    """Cellule de tableau -> texte (vide pour None / NaN / pd.NA)."""
    if value is None or (not isinstance(value, (list, tuple)) and pd.isna(value)):
        return ""
    return str(value).strip()


def _values(value) -> list[str]:
    """Cellule « plusieurs choix » -> liste de textes."""
    if value is None or isinstance(value, str):
        return [value] if value else []
    try:
        return [str(v) for v in value if _txt(v)]
    except TypeError:  # NaN / pd.NA d'une ligne ajoutée
        return []


def _list_editor(title: str, file: str, key: str, label: str, intro: str = "", column_title: str = "",
                 default: tuple[str, ...] = ()) -> None:
    """Éditeur d'une liste d'une colonne ; `default` = valeurs affichées tant que la liste n'est pas enregistrée."""
    data = load_json(file)
    data = data if key in data or not default else {**data, key: list(default)}
    if intro:
        st.caption(intro)
    st.caption(f"{len(data.get(key, []))} élément(s). Ajoutez une ligne avec ➕ en bas du tableau, supprimez en cochant la ligne puis 🗑️.")
    _sort_button(file, data, key)
    edited = st.data_editor(
        text_df(pd.DataFrame({label: data.get(key, [])})), num_rows="dynamic", width="stretch", key=f"ed_{file}_{key}_{_ver()}",
        column_config=mark_columns({label: st.column_config.TextColumn(column_title or label, width="large")}),
    )
    if st.button(f"💾 Enregistrer {title.lower()}", key=f"save_{file}_{key}"):
        values, errors = clean_list(edited[label], title)
        if errors:
            _show_errors(errors)
        elif _save(file, {**data, key: values}, data):
            st.rerun(scope="fragment")


def _try_box(key: str, rules: dict, mapping: dict, collections: dict, intro: str) -> None:
    """« Essayer une désignation » : ce que l'application en ferait, avec ces réglages."""
    text = st.text_input(
        "Désignation telle qu'écrite sur la facture", key=key, placeholder="ex. Santa Cruz Screaming Hand Tee Black M",
        help=intro,
    )
    if not text.strip():
        return
    r = try_designation(text, rules, mapping, collections)
    # couleur : écriture lue -> couleur du titre et étiquette des Tags (vue 🎨 Couleurs)
    color = (f"- **Couleur** : lue « {r.color_read} » → écrite « {r.color} » dans le titre"
             f" · étiquette : {color_tag(r.color, rules) or 'aucune (désactivée)'}\n") if r.color else "- **Couleur** : aucune reconnue\n"
    st.markdown(
        f"- **Famille reconnue** : {r.family or '❌ aucune'}\n"
        f"- **Titre** : {r.title or '—'}\n"
        f"- **Marque (Vendor)** : {r.vendor or '—'}\n"
        f"- **Variante** : {r.variant or 'aucune'}\n"
        + color
        + f"- **Type Shopify** : {r.shopify_type or '—'}\n"
        f"- **Tags** : {r.tags}"
    )
    for w in r.warnings:
        st.caption(f"⚠️ {w}")


# ----------------------------- 👕 Familles de produits -----------------------------
NEW_FAMILY = "__nouvelle__"


def _open_family(type_key) -> None:
    """Callback : ouvre la fiche d'une famille (NEW_FAMILY = nouvelle, None = ferme)."""
    ss["family_open"] = type_key


def _apply_families(change: Callable[[list[Family]], list[Family]], removing: bool = False) -> bool:
    """Applique une modification aux familles relues à l'instant (une autre personne a pu modifier le Sheet), puis
    enregistre les documents changés. Ordre : Type Shopify et collections avant la règle (une famille n'apparaît
    qu'une fois complète) ; l'inverse pour une suppression (la famille disparaît d'abord)."""
    rules, mapping, coll = load_json(DOC_RULES), load_json(DOC_MAPPING), load_json(DOC_COLLECTIONS)
    new_rules, new_mapping, new_coll = docs_from_families(change(families_from_docs(rules, mapping, coll)), rules, mapping, coll)
    docs = [(DOC_MAPPING, new_mapping, mapping), (DOC_COLLECTIONS, new_coll, coll), (DOC_RULES, new_rules, rules)]
    return _save_changed(docs[::-1] if removing else docs)


def _families_tab() -> None:
    rules, mapping, coll = load_json(DOC_RULES), load_json(DOC_MAPPING), load_json(DOC_COLLECTIONS)
    formats = load_json(DOC_FORMATS)
    families = families_from_docs(rules, mapping, coll)
    allowed, charts = coll.get("allowed", []), chart_names(load_json(DOC_SIZES))
    st.caption(
        "Une famille = un genre d'article (t-shirt, roue, board…). L'application la reconnaît grâce à ses **mots** "
        "dans la désignation, puis écrit son nom dans le titre, crée ses variantes et lui donne son Type Shopify "
        "et ses collections."
    )
    st.button("➕ Nouvelle famille", key="fam_new", type="primary", on_click=_open_family, args=(NEW_FAMILY,),
              help="Ajoutée en bas de la liste : montez-la ensuite si ses mots doivent passer avant ceux d'une autre famille.")
    opened = ss.get("family_open")
    if opened == NEW_FAMILY:
        _family_form(Family(""), families, allowed, charts, formats, (rules, mapping, coll))
        st.divider()

    head = st.columns([0.4, 2.2, 2.8, 2.2, 2.6, 1.8], vertical_alignment="center")
    for col, text in zip(head, ["#", "Famille", "Reconnue par", "Type Shopify", "État", ""]):
        col.caption(f"**{text}**")
    for i, f in enumerate(families):
        problems = family_problems(f, families, allowed, charts)
        c = st.columns([0.4, 2.2, 2.8, 2.2, 2.6, 1.8], vertical_alignment="center")
        c[0].markdown(f"**{i + 1}**")
        c[1].markdown(f"{type_icon(f.type_key, f.kind)} **{f.name}**")
        words = ", ".join(k.lstrip("+") for k in f.keywords)
        c[2].caption(words if len(words) <= 45 else words[:44] + "…")
        c[3].markdown(f.shopify_type or ":red[manquant]")
        errors = [p for p in problems if p.level == ERROR]
        c[4].markdown("✅" if not problems else f"⛔ {len(errors)} erreur(s)" if errors else f"⚠️ {len(problems)} point(s) à voir")
        b_up, b_down, b_edit = c[5].columns(3)
        if b_up.button("⬆️", key=f"fam_up_{f.type_key}", type="tertiary", disabled=i == 0, help="Monter (testée avant les suivantes)"):
            if _apply_families(lambda fams, k=f.type_key: move_family(fams, k, -1)):
                st.rerun(scope="fragment")
        if b_down.button("⬇️", key=f"fam_down_{f.type_key}", type="tertiary", disabled=i == len(families) - 1, help="Descendre"):
            if _apply_families(lambda fams, k=f.type_key: move_family(fams, k, 1)):
                st.rerun(scope="fragment")
        b_edit.button("✏️", key=f"fam_edit_{f.type_key}", type="tertiary", help="Ouvrir la fiche", on_click=_open_family, args=(f.type_key,))
        if opened == f.type_key:
            with st.container(border=True):
                _family_form(f, families, allowed, charts, formats, (rules, mapping, coll))
    st.caption(
        "ℹ️ Les familles sont testées **de haut en bas** : si une désignation contient les mots de deux familles, "
        "la plus haute l'emporte (ex. « Hood Tee » : placez Hoodie au-dessus de T-Shirt). ⬆️⬇️ enregistrent aussitôt."
    )
    # « 🔎 Essayer une désignation » : en haut de chaque écran du catalogue (render_business_config)


def _family_form(family: Family, families: list[Family], allowed: list[str], charts: list[str], formats: dict,
                 docs: tuple[dict, dict, dict]) -> None:
    """Fiche d'une famille : tous ses réglages, contrôlés à chaque saisie, enregistrés ensemble."""
    is_new = not family.type_key
    k = f"fam_{family.type_key or 'new'}_{_ver()}_"
    st.markdown("##### ➕ Nouvelle famille" if is_new else f"##### ✏️ Fiche « {family.name} »")
    c1, c2 = st.columns(2)
    label = c1.text_input(
        "Mot écrit dans le titre", value=family.label, key=k + "label", placeholder="ex. T-Shirt",
        help="Écrit après la marque : « Santa Cruz - T-Shirt - Screaming Hand - Black ». "
        "Vide : aucun nom de famille dans le titre.",
    )
    keywords = c2.text_input(
        "Mots qui la font reconnaître *", value=", ".join(family.keywords), key=k + "keywords",
        placeholder="ex. tee, t-shirt, tshirt",
        help="Séparés par des virgules. Majuscules ignorées, mots entiers (« cap » ne trouve pas « capuche »). Ces mots "
        "sont retirés du titre ; avec un + devant (« +half cab ») le mot fait reconnaître la famille mais reste dans le titre.",
    )
    kinds = list(KIND_CHOICES)
    kind = st.radio(
        "Variantes créées *", kinds, index=kinds.index(family.kind) if family.kind in kinds else None,
        format_func=KIND_CHOICES.get, key=k + "kind", horizontal=False,
    )
    c3, c4 = st.columns(2)
    used_types = sorted({str(v) for kk, v in docs[1].items() if not kk.startswith("_") and v})
    shopify_type = c3.selectbox(
        "Type Shopify (Product Type)", used_types,
        index=used_types.index(family.shopify_type) if family.shopify_type in used_types else None,
        accept_new_options=True, key=k + "shopify", placeholder="Choisir ou écrire…",
        help="La catégorie de votre boutique, orthographe exacte (Shopify → Produits → filtre « Type de produit »), "
        "ex. « T-Shirt », « Chaussures ». Écrivez-la si elle n'est pas dans la liste.",
    )
    chart_options = ["", *charts] + ([family.size_chart] if family.size_chart and family.size_chart not in charts else [])
    size_chart = c4.selectbox(
        "Tableau de tailles US → FR", chart_options, index=chart_options.index(family.size_chart),
        format_func=lambda c: c or "— aucun —", key=k + "chart",
        help="Seulement pour les factures en tailles américaines ou anglaises : traduit « 9 » en « 42 ». "
        "Les tailles en lettres (S, M, L…) ne sont jamais traduites.",
    )
    coll_options = [*allowed, *(c for c in family.collections if c not in allowed)]
    c5, c6 = st.columns([4, 1], vertical_alignment="bottom")
    collections = c5.multiselect(
        "Collections Shopify (ajoutées en tag)", coll_options, default=family.collections, key=k + "coll",
        placeholder="Aucune", help="Le produit rejoint ces collections (colonne Tags). Le tag « nouveautés » est toujours ajouté.",
    )
    c6.button("🛍️ Gérer la liste", key=k + "goto_coll", on_click=_goto, args=(SCREEN_COLLECTIONS,),
              help="Ajouter ou renommer une collection (enregistrez d'abord cette fiche).")

    edited = replace(family, label=label.strip(), keywords=parse_keywords(keywords), kind=kind or "",
                     shopify_type=str(shopify_type or "").strip(), size_chart=size_chart or "", collections=list(collections))
    problems = family_problems(edited, families, allowed, charts)
    _show_problems(problems)
    placed = upsert_family(families, edited)
    with st.expander("🔎 Essayer une désignation avec cette fiche (avant d'enregistrer)"):
        _try_box(k + "try", *docs_from_families(placed, *docs),
                 intro="Montre ce que l'application ferait de cette désignation avec les réglages de cette fiche.")
    users = templates_using_family(formats).get(family.type_key, [])
    with st.expander("⚙️ Détails techniques"):
        code = family.type_key or new_type_key(edited.name, [f.type_key for f in families])
        st.caption(f"Code interne : `{code}`" + (" (créé à l'enregistrement)" if is_new else " (fixe : relie la famille au Google Sheet)"))
        if users:
            st.caption(f"« Type si non reconnu » des modèles fournisseurs : {', '.join(users)}")

    b_save, b_close, b_del = st.columns([2, 1, 1])
    blocked = any(p.level == ERROR for p in problems)
    if b_save.button("💾 Enregistrer la famille", key=k + "save", type="primary", disabled=blocked,
                     help="Corrigez d'abord les points ⛔" if blocked else None):
        if _apply_families(lambda fams: upsert_family(fams, edited)):
            st.toast(f"Famille « {edited.name} » enregistrée ✅")
            ss["family_open"] = None
            _bump()
            st.rerun(scope="fragment")
    b_close.button("✖ Fermer", key=k + "close", help="Ferme la fiche sans enregistrer", on_click=_open_family, args=(None,))
    if not is_new:
        with b_del.popover("🗑️ Supprimer", disabled=bool(users),
                           help=f"Impossible : type par défaut du modèle {', '.join(users)}. Changez d'abord ce modèle "
                           f"({SUPPLIERS_TITLE})." if users else None):
            st.caption(f"Supprimer « {family.name} », son Type Shopify et ses collections ? Les produits de cette "
                       "famille ne seront plus reconnus.")
            if st.button("Oui, supprimer", key=k + "delete", type="primary"):
                if _apply_families(lambda fams: remove_family(fams, family.type_key), removing=True):
                    st.toast(f"Famille « {family.name} » supprimée")
                    ss["family_open"] = None
                    _bump()
                    st.rerun(scope="fragment")


# ----------------------------- 🏷️ Marques -----------------------------
def _brands_tab() -> None:
    rules, coll = load_json(DOC_RULES), load_json(DOC_COLLECTIONS)
    rows = brands_from_docs(rules, coll)
    allowed = coll.get("allowed", [])
    st.caption(
        "Une marque trouvée dans la désignation devient la **marque (Vendor)** du produit et le début du titre. "
        "Écrivez-la comme dans Shopify ; les majuscules de la facture n'ont pas d'importance. Ses **collections** "
        "sont ajoutées en tag à tous ses produits."
    )
    _sort_button(DOC_RULES, rules, "brands")
    df = pd.DataFrame({
        "name": pd.Series([r.name for r in rows], dtype="string"),
        "collections": pd.Series([r.collections for r in rows], dtype="object"),
        "detected": pd.Series([r.detected for r in rows], dtype="bool"),
        "key": pd.Series([r.key for r in rows], dtype="string"),
    })
    extras = sorted({c for r in rows for c in r.collections} - set(allowed))
    edited = st.data_editor(
        df, num_rows="dynamic", width="stretch", key=f"ed_brands_{_ver()}",
        column_config=mark_columns({
            "name": st.column_config.TextColumn("Marque (telle qu'affichée dans Shopify)", width="medium"),
            "collections": st.column_config.MultiselectColumn(
                "Collections de la marque", options=[*allowed, *extras], width="large",
                help=f"À choisir parmi « {SCREEN_COLLECTIONS} » (ajoutez-y d'abord une nouvelle collection).",
            ),
            "detected": st.column_config.CheckboxColumn(
                "Cherchée dans les désignations", default=True,
                help="Décochez pour une marque fixée par le modèle fournisseur (ex. Adidas) : elle garde ses collections "
                "sans être cherchée dans les désignations.",
            ),
            "key": None,  # clé d'origine (renommage), masquée
        }),
    )
    new_rows = [BrandRow(_txt(r["name"]), _values(r["collections"]),
                         True if _txt(r["detected"]) == "" else bool(r["detected"]), _txt(r["key"]))
                for _, r in edited.iterrows()]
    new_rows = [r for r in new_rows if r.name or r.collections]
    problems = brand_problems(new_rows, allowed)
    _show_problems(problems)
    if st.button("💾 Enregistrer les marques", key="save_brands", disabled=any(p.level == ERROR for p in problems)):
        new_rules, new_coll = docs_from_brands(new_rows, rules, coll)
        if _save_changed([(DOC_COLLECTIONS, new_coll, coll), (DOC_RULES, new_rules, rules)]):
            st.toast("Marques enregistrées ✅")
            _bump()
            st.rerun(scope="fragment")


# ----------------------------- 🛍️ Collections Shopify -----------------------------
def _collections_tab() -> None:
    data, rules = load_json(DOC_COLLECTIONS), load_json(DOC_RULES)
    usage = collection_usage(rules, data)
    st.caption(
        "Vos collections Shopify, **nom exact**. Seules celles-ci peuvent être ajoutées en tag : choisissez-les ensuite "
        f"dans la fiche d'une famille (« {SCREEN_FAMILIES} ») ou sur la ligne d'une marque (« {SCREEN_BRANDS} »). "
        "Renommer une collection ici la renomme partout ; la supprimer la retire des familles et des marques."
    )
    _sort_button(DOC_COLLECTIONS, data, help="Trie la liste des collections.")
    allowed = data.get("allowed", [])
    df = text_df(pd.DataFrame({
        "name": allowed, "usage": [", ".join(usage.get(c, [])) or "—" for c in allowed], "orig": allowed,
    }, columns=["name", "usage", "orig"]))
    edited = st.data_editor(
        df, num_rows="dynamic", width="stretch", key=f"ed_allowed_{_ver()}", disabled=["usage"],
        column_config=mark_columns({
            "name": st.column_config.TextColumn("Nom exact de la collection Shopify", width="large"),
            "usage": st.column_config.TextColumn("Ajoutée par", help="Familles et marques qui ajoutent ce tag"),
            "orig": None,  # nom d'origine (renommage), masqué
        }, disabled=["usage"]),
    )
    pairs = [(_txt(r["orig"]), _txt(r["name"])) for _, r in edited.iterrows()]
    kept = {old for old, new in pairs if old and new}
    for gone in (c for c in allowed if c not in kept and usage.get(c)):
        st.warning(f"⚠️ « {gone} » sera aussi retirée de : {', '.join(usage[gone])}.")
    new_data, problems = apply_collection_list(pairs, data)
    _show_problems(problems)
    if st.button("💾 Enregistrer les collections", key="save_collections", disabled=any(p.level == ERROR for p in problems)):
        if _save(DOC_COLLECTIONS, new_data, data):
            _bump()
            st.rerun(scope="fragment")


# ----------------------------- 📏 Tableaux de tailles -----------------------------
NEW_CHART = "➕ Nouveau tableau…"


def _sizes_tab() -> None:
    doc, rules, formats = load_json(DOC_SIZES), load_json(DOC_RULES), load_json(DOC_FORMATS)
    st.caption(
        "Correspondances taille étrangère → taille française, utilisées **seulement** pour les factures en tailles "
        "US/UK. Un tableau (ex. « Chaussures ») se choisit dans la fiche d'une famille ou dans un modèle fournisseur. "
        "Les tailles en lettres (S, M, L…) ne sont jamais converties. Les valeurs fournies sont des barèmes courants : "
        "vérifiez-les pour vos marques."
    )
    for e in validate_charts(doc.get("charts", [])):
        st.warning(e)
    names = chart_names(doc)
    if "sizes_pick_next" in ss:  # après un renommage ou une création : le tableau reste affiché
        ss["sizes_pick"] = ss.pop("sizes_pick_next")
    if ss.get("sizes_pick") not in [*names, NEW_CHART]:
        ss.pop("sizes_pick", None)
    pick = st.selectbox("Tableau", [*names, NEW_CHART], key="sizes_pick")
    if pick == NEW_CHART:
        chart = st.text_input("Nom du nouveau tableau", key="sizes_new_name", placeholder="ex. Chaussures DVS").strip()
        if not chart:
            st.info("Donnez un nom au tableau, puis saisissez ses tailles.")
            return
        if chart.lower() in {n.lower() for n in names}:
            st.error(f"⛔ Un tableau « {chart} » existe déjà : choisissez-le dans la liste.")
            return
    else:
        chart = pick
    users = chart_usage(rules, formats).get(chart.lower(), [])
    st.caption(f"Utilisé par : {', '.join(users)}" if users else
               f"Ce tableau n'est utilisé par personne : choisissez-le dans la fiche d'une famille (« {SCREEN_FAMILIES} ») "
               "ou dans un modèle fournisseur.")
    c_sort, c_rename = st.columns([1, 1])
    with c_sort:
        _sort_button(DOC_SIZES, doc, help="Trie les tableaux, puis les tailles dans l'ordre des pointures (9 avant 10).")
    if pick != NEW_CHART:
        with c_rename.popover("✏️ Renommer ce tableau"):
            new_name = st.text_input("Nouveau nom", value=chart, key=f"sizes_rename_{chart}")
            if st.button("Renommer partout", key="sizes_rename_go",
                         help="Renomme aussi le tableau dans les familles et les modèles fournisseurs qui l'utilisent."):
                sizes2, rules2, formats2, errors = rename_chart(chart, new_name, doc, rules, formats)
                if errors:
                    _show_errors(errors)
                elif _save_changed([(DOC_SIZES, sizes2, doc), (DOC_RULES, rules2, rules), (DOC_FORMATS, formats2, formats)]):
                    st.toast(f"Tableau renommé en « {new_name.strip()} » ✅")
                    ss["sizes_pick_next"] = new_name.strip()
                    _bump()
                    st.rerun(scope="fragment")
    rows = [r for r in doc.get("charts", []) if str(r.get("chart", "")).lower() == chart.lower()]
    edited = st.data_editor(
        text_df(pd.DataFrame(rows, columns=["system", "from", "to"])),
        num_rows="dynamic",
        width="stretch",
        key=f"ed_sizes_{chart}_{_ver()}",
        column_config=mark_columns({
            "system": st.column_config.SelectboxColumn("Tailles de la facture en", options=SIZE_SYSTEMS, required=True, default="US"),
            "from": st.column_config.TextColumn("Taille écrite sur la facture", required=True, help="ex. 9, 9.5, 9 1/2, W30, 7 1/8"),
            "to": st.column_config.TextColumn("Taille française", required=True, help="Ce qui sera écrit dans Shopify, ex. 42,5"),
        }),
    )
    if st.button("💾 Enregistrer les tailles", key="save_sizes"):
        filled = edited[pd.Series([any(_txt(v) for v in r) for r in edited.itertuples(index=False)],
                                  index=edited.index, dtype=bool)]  # lignes vides ignorées
        new_rows, errors = validate_size_charts(filled.assign(chart=chart))
        kept = [r for r in doc.get("charts", []) if str(r.get("chart", "")).lower() != chart.lower()]  # autres tableaux inchangés
        if not new_rows and users:
            errors.append(f"Ce tableau est utilisé par {', '.join(users)} : il ne peut pas être vidé. "
                          "Choisissez d'abord un autre tableau dans ces fiches.")
        errors = errors or validate_charts([*kept, *new_rows])
        if errors:
            _show_errors(errors)
        elif _save(DOC_SIZES, {**doc, "charts": [*kept, *new_rows]}, doc):
            ss["sizes_pick_next"] = chart if new_rows else None
            _bump()
            st.rerun(scope="fragment")


# ----------------------------- ✂️ Mots du titre -----------------------------
COLORS_HELP_MD = """
1. **L'application cherche une couleur** dans la désignation de la facture (ou dans la colonne Couleur du modèle) :
   une écriture de la colonne **Couleur dans le titre** ou de la colonne **Aussi écrite sur les factures**.
   Si plusieurs couleurs apparaissent, la plus à droite gagne. Les expressions de plusieurs mots sont acceptées
   (« Heather Grey », « Black Dirty Wash »).
2. **Elle l'écrit à la fin du titre, toujours de la même façon** : « Gray », « Gris » et « GRY » deviennent tous
   « Grey ». ➜ Deux articles qui ne diffèrent que par cette écriture deviennent **un seul produit** (avec ses tailles).
   Une couleur différente donne toujours un **autre produit**.
3. **Elle ajoute l'étiquette aux Tags** du produit (ex. « Gris ») : elle sert aux collections automatiques et aux
   filtres de la boutique. Choisissez-la dans la liste ; « (couleur du titre) » = la couleur du titre elle-même.

**Exemple** : avec la ligne *Grey · Gray ; Gris · Gris*, la désignation « Santa Cruz Screaming Hand Tee **GRAY** M »
donne le titre « Santa Cruz - T-Shirt - Screaming Hand - **Grey** » et les Tags « nouveautés, …, **Gris** ».
"""


def _colors_editor(rules: dict) -> None:
    """🎨 Couleurs : une ligne par couleur du titre, ses autres écritures et son étiquette (Tags)."""
    st.markdown("**🎨 Couleurs des produits** (fin du titre et étiquette des Tags)")
    with st.expander("❓ Comment ça marche (3 étapes)"):
        st.markdown(COLORS_HELP_MD)
    rows = color_rows_from_rules(rules)
    proposal = ss.get("colors_proposal")  # lignes proposées par ✨, pas encore enregistrées
    shown = proposal or rows
    labels, ignored = color_labels(rules), rules.get("title_ignore", [])
    problems, hints = color_problems(shown, labels, ignored), color_hints(shown)

    grouped = sum(1 for r in rows if r.variants)
    todo = len({p.message for p in problems}) + len(hints)
    st.caption(f"📊 **{len(rows)}** couleur(s) dans les titres · **{grouped}** avec d'autres écritures · "
               f"**{sum(len(r.variants) for r in rows)}** autre(s) écriture(s) reconnue(s) · "
               + (f"**{todo}** point(s) à vérifier" if todo else "rien à vérifier ✅"))
    for word in word_list_conflicts(color_reads(rules), ignored):
        st.warning(f"⚠️ « {word} » est dans les deux listes : il est supprimé avant d'être lu comme couleur.")
    _show_problems([p for p in problems if "Mots supprimés" not in p.message])
    if hints:
        st.info("💡 Couleurs seules qui ressemblent à une autre ligne : "
                + ", ".join(f"**{c}** (≈ {t})" for c, t in hints.items())
                + ". Pour les écrire pareil, déplacez-les dans « Aussi écrite sur les factures », ou utilisez "
                "✨ Proposition de regroupement ci-dessous.")
    if proposal:
        st.info("✨ **Proposition affichée dans le tableau : rien n'est encore enregistré.** Vérifiez, ajustez si besoin, "
                "puis 💾 Enregistrer les couleurs. Pour revenir aux couleurs enregistrées : ✖️ Annuler la proposition.")

    df = pd.DataFrame({
        "state": [color_status(r, shown, problems) for r in shown],
        "color": [r.color for r in shown],
        "variants": [" ; ".join(r.variants) for r in shown],
        "tag": [r.tag or TAG_AS_COLOR for r in shown],  # pas d'étiquette particulière : choix explicite (pas « None »)
        "example": [color_example(r) for r in shown],
    })
    options = list(dict.fromkeys([TAG_AS_COLOR, *labels, *(r.tag for r in shown if r.tag)]))  # étiquette hors liste visible
    disabled = ["state", "example"]
    st.caption("Ajoutez une couleur avec ➕ en bas du tableau, supprimez en cochant la ligne puis 🗑️. "
               "Plusieurs écritures : séparez-les par « ; ».")
    edited = st.data_editor(
        text_df(df), num_rows="dynamic", width="stretch", hide_index=True, disabled=disabled,
        key=f"ed_colors_{_ver()}_{'proposal' if proposal else 'saved'}",
        column_config=mark_columns({
            "state": st.column_config.TextColumn("État", width="medium",
                                                 help="✅ prête · 💡 ressemble à une autre ligne · ⚠️ à vérifier · ⛔ conflit à corriger"),
            "color": st.column_config.TextColumn("Couleur dans le titre", width="medium",
                                                 help="Écrite telle quelle à la fin du titre. Un mot ou une expression (« Heather Grey »)."),
            "variants": st.column_config.TextColumn("Aussi écrite sur les factures", width="large",
                                                    help="Autres écritures de CETTE couleur, séparées par « ; » (ex. Gray ; Gris ; GRY). "
                                                    "Elles sont remplacées par la couleur du titre : même produit."),
            "tag": st.column_config.SelectboxColumn("Étiquette boutique", options=options, width="medium",
                                                    help="Ajoutée aux Tags du produit (collections, filtres de la boutique). "
                                                    f"{TAG_AS_COLOR} = la couleur du titre elle-même. Liste modifiable : "
                                                    "🏷️ Étiquettes proposées, plus bas."),
            "example": st.column_config.TextColumn("Exemple obtenu", width="large",
                                                   help="Fin du titre et étiquette ajoutée (d'après les couleurs enregistrées)."),
        }, disabled=disabled, columns=df.columns),
    )
    st.caption("ℹ️ Regrouper des couleurs change le titre, donc l'adresse (handle) du produit : un article déjà importé "
               "dans Shopify sous l'ancienne écriture (ex. « …-noir ») sera créé comme un nouveau produit.")
    c_save, c_sort, c_cancel = st.columns(3)
    if c_save.button("💾 Enregistrer les couleurs", key="save_colors", type="primary", width="stretch"):
        new_rows, errors = validate_color_rows(edited, labels, ignored)
        if errors:
            _show_errors(errors)
        elif _save(DOC_RULES, rules_from_color_rows(new_rows, rules), rules):
            ss.pop("colors_proposal", None)
            _bump()
            st.rerun(scope="fragment")
    with c_sort:
        _sort_button(DOC_RULES, rules, "colors", help="Trie les couleurs (leurs écritures et étiquettes suivent).")
    if proposal and c_cancel.button("✖️ Annuler la proposition", key="cancel_colors_proposal", width="stretch"):
        ss.pop("colors_proposal", None)
        st.rerun(scope="fragment")

    with st.expander("✨ Proposition de regroupement (rien n'est enregistré sans votre accord)"):
        proposed, changes = suggest_color_groups(rows)
        if not changes:
            st.caption("Rien à proposer : aucune couleur évidente à regrouper, toutes ont une étiquette.")
        else:
            st.caption("Synonymes évidents (anglais / français, abréviations) et étiquettes françaises pour les couleurs "
                       "qui n'en ont pas. « Mettre dans le tableau » remplit le tableau ci-dessus : vous vérifiez, ajustez, "
                       "puis vous enregistrez. Les couleurs inconnues de l'application ne bougent pas.")
            st.markdown("\n".join(f"- {c}" for c in changes))
            if st.button("✨ Mettre dans le tableau", key="colors_proposal_btn"):
                ss["colors_proposal"] = proposed
                st.rerun(scope="fragment")

    with st.expander("🧪 Essayer une désignation (couleur, titre et étiquette obtenus)"):
        tried = rules_from_color_rows(proposal, rules) if proposal else rules
        _try_box("try_colors", tried, load_json(DOC_MAPPING), load_json(DOC_COLLECTIONS),
                 "Avec les couleurs enregistrées" + (" (ou la proposition ✨ affichée)" if proposal else "")
                 + " : modifications du tableau non enregistrées non comprises.")


def _words_tab() -> None:
    rules = load_json(DOC_RULES)
    _colors_editor(rules)
    st.divider()
    c_labels, c_ignore = st.columns(2, gap="large")
    with c_labels:
        st.markdown("**🏷️ Étiquettes proposées** (colonne Étiquette boutique des couleurs)")
        _list_editor(
            "Étiquettes", DOC_RULES, "color_labels", "Étiquette",
            intro="Noms **français grand public** proposés dans la liste déroulante « Étiquette boutique » : ils "
            "apparaissent dans les Tags, les collections et les filtres de la boutique. Pas de virgule.",
            column_title="Étiquette (ex. Bleu marine)", default=tuple(DEFAULT_COLOR_LABELS),
        )
    with c_ignore:
        st.markdown("**✂️ Mots supprimés** des désignations")
        _list_editor(
            "Mots retirés", DOC_RULES, "title_ignore", "Mot",
            intro="Mots **sans intérêt** retirés avant de fabriquer le titre (ex. « (EU) », « ADULT »), "
            "même collés à un autre mot : « T-Shirt(EU) ».",
            column_title="Mot ou expression à retirer des titres",
        )


# ----------------------------- Modèles de facture (page 🚚 Fournisseurs) -----------------------------
def _is_template(entry: dict) -> bool:
    return bool(entry.get("table"))


def _templates_editor(doc: dict) -> None:
    st.markdown("**Modèles par en-têtes de colonnes** (recommandé : fonctionne quel que soit le nombre de colonnes)")
    st.caption(
        "Pour chaque information, recopiez l'en-tête de la colonne tel qu'il est écrit sur la facture "
        "(ex. Qté → « Quantité Totale », PU Net → « Prix Net »). Le plus simple : la carte « ➕ Créer un nouveau "
        "modèle » de la grille des modèles (assistant pas à pas). **Identifiant** = texte présent sur les factures "
        "de ce fournisseur (nom, n° de TVA) pour que la détection automatique le choisisse. **Tailles** = système "
        "des tailles de ses factures (vide = déjà FR/EU) ; **Tableau tailles** = correspondances à utiliser quand la "
        "famille de produits n'est pas reconnue (ex. fournisseur de chaussures)."
    )
    families = {f.type_key: f.name for f in families_from_docs(load_json(DOC_RULES), {}, {})}
    rows = [
        {"name": f.get("name", ""), "match": f.get("match", ""),
         **{label: f["table"].get(fld) for fld, label in TABLE_FIELDS.items()},
         "size_system": f.get("size_system", ""), "size_chart": f.get("size_chart", ""),
         "default_vendor": f.get("default_vendor", ""), "default_type": f.get("default_type", ""),
         "version": str(entry_version(f) or f.get("version", "")), "version_label": f.get("version_label", ""),
         "archived": "oui" if is_archived(f) else "non", "notes": f.get("notes", "")}
        for f in doc.get("formats", []) if _is_template(f)
    ]
    edited = st.data_editor(
        text_df(pd.DataFrame(rows, columns=["name", "version", "version_label", "archived", "match", *TABLE_FIELDS.values(),
                                             "size_system", "size_chart", "default_vendor", "default_type", "notes"])),
        num_rows="dynamic",
        width="stretch",
        key=f"ed_templates_{_ver()}",
        column_config=mark_columns({
            "name": st.column_config.TextColumn("Fournisseur", required=True),
            "version": st.column_config.TextColumn(
                "Version", help="1, 2, 3… : une ligne par version du modèle d'un même fournisseur. La plus récente non archivée est la version actuelle.",
            ),
            "version_label": st.column_config.TextColumn("Libellé de la version", help="Ex. « factures depuis mars 2026 »"),
            "archived": st.column_config.SelectboxColumn(
                "Archivée", options=["non", "oui"], help="« oui » : version masquée (ni proposée, ni utilisée par la détection), sans être supprimée.",
            ),
            "match": st.column_config.TextColumn(
                "Texte qui le reconnaît", help="Présent sur toutes ses factures : nom de la société, n° de TVA… (pas le vôtre !)",
            ),
            **{lab: st.column_config.TextColumn(
                f"Colonne « {lab} »", help=f"En-tête exact, sur la facture, de la colonne qui contient : {lab}"
                + (" (plusieurs colonnes possibles : Produit + Couleur)" if fld == "description" else ""),
            ) for fld, lab in TABLE_FIELDS.items()},
            "size_system": st.column_config.SelectboxColumn("Ses tailles sont en", options=SIZE_SYSTEMS, help="Vide = tailles déjà FR/EU"),
            "default_vendor": st.column_config.TextColumn(
                "Marque si absente de la désignation", help="Seulement si le fournisseur EST la marque (ex. Adidas, DVS). Jamais un distributeur.",
            ),
            "default_type": st.column_config.SelectboxColumn(
                "Famille si non reconnue", options=list(families), format_func=lambda k: families.get(k, k),
                help="Famille de produits utilisée quand aucun mot de la désignation n'en reconnaît une (ex. Shoes pour un fournisseur de chaussures).",
            ),
            "size_chart": st.column_config.SelectboxColumn(
                "Tableau de tailles par défaut", options=chart_names(load_json(DOC_SIZES)),
                help="Utilisé quand la famille de produits n'est pas reconnue (ex. fournisseur de chaussures).",
            ),
            "notes": st.column_config.TextColumn("Notes"),
        }),
    )
    if st.button("💾 Enregistrer les modèles", key="save_templates"):
        templates, errors = validate_templates(edited)
        names = {t["name"].lower() for t in templates}
        errors += [f"« {f['name']} » existe déjà dans les formats fin de ligne" for f in doc.get("formats", [])
                   if not _is_template(f) and str(f.get("name", "")).lower() in names]
        if errors:
            _show_errors(errors)
        elif _save(DOC_FORMATS, {**doc, "formats": keep_hidden_fields(doc.get("formats", []), [*(f for f in doc.get("formats", []) if not _is_template(f)), *templates])}, doc):
            st.rerun(scope="fragment")


def _formats_tab() -> None:
    doc = load_json(DOC_FORMATS)
    _, problems = profiles_from_doc(doc)
    for p in problems:
        st.warning(p)
    _sort_button(DOC_FORMATS, doc, help="Trie les modèles de facture et les formats « fin de ligne » par nom de fournisseur.")
    _templates_editor(doc)
    st.divider()
    st.markdown("**Formats « colonnes de fin de ligne »** (références de la forme AAA-BBB-1234)")
    st.caption(
        "**Colonne 1 → 5** = colonnes numériques à la fin d'une ligne article, "
        "**de gauche à droite** comme sur la facture (laissez vide les cases inutilisées). "
        "Le format est ensuite proposé dans la grille des modèles (une carte par format)."
    )
    rows = []
    for f in (f for f in doc.get("formats", []) if not _is_template(f)):
        cols = [FIELD_LABELS.get(c) for c in f.get("columns", [])]
        row = {"name": f.get("name", "")}
        row.update({c: (cols[i] if i < len(cols) else None) for i, c in enumerate(FORMAT_COLUMNS)})
        row["notes"] = f.get("notes", "")
        rows.append(row)
    df = text_df(pd.DataFrame(rows, columns=["name", *FORMAT_COLUMNS, "notes"]))
    options = list(FIELD_LABELS.values())
    edited = st.data_editor(
        df,
        num_rows="dynamic",
        width="stretch",
        key=f"ed_formats_{_ver()}",
        column_config=mark_columns({
            "name": st.column_config.TextColumn("Fournisseur / format", required=True),
            **{c: st.column_config.SelectboxColumn(
                f"{i}ᵉ nombre en fin de ligne" if i > 1 else "1ᵉʳ nombre en fin de ligne", options=options,
                help="Ce que représente ce nombre, en lisant la fin de la ligne article de gauche à droite.",
            ) for i, c in enumerate(FORMAT_COLUMNS, start=1)},
            "notes": st.column_config.TextColumn("Notes"),
        }),
    )
    if st.button("💾 Enregistrer les formats", key="save_formats"):
        formats, errors = validate_formats(edited)
        templates = [f for f in doc.get("formats", []) if _is_template(f)]
        names = {str(t.get("name", "")).lower() for t in templates}
        errors += [f"« {f['name']} » existe déjà comme modèle par en-têtes" for f in formats if f["name"].lower() in names]
        if errors:
            _show_errors(errors)
        elif _save(DOC_FORMATS, {**doc, "formats": keep_hidden_fields(doc.get("formats", []), [*formats, *templates])}, doc):
            st.rerun(scope="fragment")


@st.fragment  # _formats_tab se recharge par st.rerun(scope="fragment") : il doit tourner dans un fragment
def render_invoice_models() -> None:
    """Modèles de facture des fournisseurs (page « 🚚 Fournisseurs »)."""
    _formats_tab()


# ----------------------------- Données métier -----------------------------
HELP_MD = """
Sur chaque ligne de facture, l'application lit la **désignation** et la **découpe en morceaux** ; ce qui reste
devient le nom du produit. Exemple : `Santa Cruz Screaming Hand Tee Black M`

| Morceau | Reconnu grâce à | Devient dans Shopify |
|---|---|---|
| **Santa Cruz** | 🏷️ Marques | la marque (*Vendor*) + ses collections |
| **Tee** | 👕 Familles de produits | « T-Shirt » dans le titre, le *Type* et les collections de la famille |
| **M** | (variantes de la famille) | la variante *Taille = M* (📏 convertie si la facture est en tailles US) |
| **Black** | ✂️ Mots du titre | la fin du titre |
| Screaming Hand | *(reste)* | le nom du produit |

➡️ **Santa Cruz - T-Shirt - Screaming Hand - Black**, variante Taille **M**. Les lignes qui donnent le même titre
forment un seul produit. Ce qui n'est pas reconnu reste dans le titre : corrigez-le à l'étape 2, ou ajoutez le mot
manquant au bon endroit. Les alertes ⚠️ de l'étape 2 et Préférences → 📋 Santé de la configuration disent ce qui manque.
"""


# Écrans du catalogue (ex-sous-sections de « Données métier »), un par entrée du menu de gauche
BUSINESS_SECTIONS = [SCREEN_FAMILIES, SCREEN_BRANDS, SCREEN_COLLECTIONS, SCREEN_SIZES, SCREEN_WORDS]
SCREEN_RENDERERS = {SCREEN_FAMILIES: _families_tab, SCREEN_BRANDS: _brands_tab, SCREEN_COLLECTIONS: _collections_tab,
                    SCREEN_SIZES: _sizes_tab, SCREEN_WORDS: _words_tab}


@st.fragment  # les éditeurs se rechargent seuls (st.rerun(scope="fragment")), comme dans l'ancienne fenêtre
def render_business_config(section: str) -> None:
    """Consultation/édition d'un écran du catalogue (Catalogue produits, menu de gauche) : aide, essai, éditeur."""
    # Un bouton du fragment a changé d'écran (« Gérer la liste ») ou de page (lien Google Sheet) : page entière
    if ss.get("page") != SETTINGS or CATALOG_SCREENS.get(ss.get("settings_section")) != section:
        st.rerun()
    with st.expander("❓ Comment l'application lit une désignation"):
        st.markdown(HELP_MD)
    with st.expander("🔎 Essayer une désignation"):
        _try_box("try_all", load_json(DOC_RULES), load_json(DOC_MAPPING), load_json(DOC_COLLECTIONS),
                 "Montre ce que l'application ferait de cette désignation avec les réglages enregistrés.")
    st.divider()
    SCREEN_RENDERERS[section]()
    store = get_store()
    if store.url:  # le détail et « 📄 Ouvrir le Google Sheet » : Préférences → Système → Google Sheet
        c_where, c_link = st.columns([4, 1], vertical_alignment="center")
        c_where.caption(f"💾 Modifications enregistrées dans **{store.description}**, partagées avec toute l'équipe.")
        c_link.button("📚 Google Sheet", key="cat-goto-sheet", on_click=open_section, args=(S_SHEET,), width="stretch",
                      help="Préférences → Système et dépannage → Base de données Google Sheet : ouvrir, recharger, diagnostic.")
    else:
        st.info(
            "Les modifications sont écrites dans le dossier `config/`. En local, pensez à les committer sur GitHub ; "
            "sur un hébergement éphémère (ex. Streamlit Cloud) elles seraient perdues au redémarrage : "
            "connectez Google Sheets (voir README) ou téléchargez le JSON et committez-le."
        )


def render_raw_json() -> None:
    """Vue et export du JSON brut d'un fichier de config (Préférences → Système → Outils avancés)."""
    name = st.selectbox("Fichier", [DOC_RULES, DOC_MAPPING, DOC_COLLECTIONS, DOC_FORMATS, DOC_SIZES])
    alpha = st.toggle("🔤 Afficher les clés par ordre alphabétique", key="raw_sort", help="Affichage seulement : le fichier n'est pas modifié.")
    text = json.dumps(load_json(name), ensure_ascii=False, indent=2, sort_keys=alpha)
    st.code(text, language="json")
    st.download_button("📥 Télécharger", text.encode("utf-8"), file_name=name, mime="application/json")
