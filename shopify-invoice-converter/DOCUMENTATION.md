# 📘 Documentation technique — Convertisseur Facture/BL → CSV Shopify

> Ce document décrit l'architecture, le rôle de chaque fichier, les flux d'exécution et la marche à suivre pour faire évoluer le projet. Pour l'usage courant, voir `README.md`.

---

## 1. 📌 Vue d'ensemble du projet

### Objectif
Application web interne qui :
1. **Convertit** une facture ou un bon de livraison (BL) fournisseur au format PDF en **fichier CSV d'import produits Shopify** (colonnes identiques au template, variantes regroupées, règles de titre/prix/poids/tags appliquées).
2. **Rapproche** un Bon de Commande (PO) d'un BL : liste des écarts + quantités dans l'ordre exact du PO, prêtes à être collées dans Shopify.
3. Permet de **gérer les règles métier** (marques, couleurs, types, mapping, collections) depuis l'interface, sans toucher au code.

Le traitement est **100 % déterministe** (regex + règles de config) : aucun appel LLM. La configuration peut vivre dans des fichiers JSON (défaut) ou dans un **Google Sheet** servant de petite base de données partagée (optionnel).

### Stack technique

| Domaine | Outil |
|---|---|
| Langage | Python 3.10+ |
| Interface | Streamlit ≥ 1.50 (`st.data_editor`, `st.dialog`, `st.tabs`) |
| Données tabulaires | pandas ≥ 2.0 |
| Lecture PDF | pypdf ≥ 4.0 (PDF texte uniquement, pas d'OCR) |
| Configuration | Fichiers JSON dans `config/` **ou** Google Sheets (gspread ≥ 6, compte de service) |
| Tests | pytest |
| Versionnement | Git / GitHub |

---

## 2. 🗂 Structure, contenu et rôle des fichiers

### Arborescence

```text
shopify-invoice-converter/
├── app.py                          # Point d'entrée Streamlit (UI + orchestration)
├── assets/logos/                   # Logos des fournisseurs (page d'accueil)
├── converter/                      # Package métier
│   ├── __init__.py
│   ├── config.py                   # Constantes, façade load/save vers le backend actif, `load_profiles`, colonnes template
│   ├── formats.py                  # Formats fournisseurs : colonnes numériques, alias, validation (pur)
│   ├── storage.py                  # Backends de config : JSON local / Google Sheets (gspread)
│   ├── logs.py                     # Journalisation : console + fichier + tampon mémoire, masquage des secrets
│   ├── diagnostics.py              # Diagnostic pas à pas de la connexion Google Sheets (pur)
│   ├── diagnostics_ui.py           # Diagnostic & journal (Paramètres Shopify → Base de données Google Sheet)
│   ├── config_ui.py                # Fenêtre d'édition de la config + validations
│   ├── models.py                   # LineItem + conversions DataFrame <-> objets
│   ├── pdf_parser.py               # PDF -> lignes articles
│   ├── normalizer.py               # Règles métier : LineItem -> Product
│   ├── shopify_builder.py          # Product -> DataFrame au format Shopify
│   ├── logos.py                    # Cartes de l'accueil, logos, pastille d'initiales (Pillow, pur)
│   ├── model_check.py              # Contrôle du modèle choisi : n° de TVA, autre fournisseur reconnu (pur)
│   ├── identifiers.py              # N° de TVA (espacé, coupé, reconstitué du SIREN), SIREN, domaines ; les nôtres exclus (pur)
│   ├── quality.py                  # Contrôles avant enregistrement d'un modèle : totaux imprimés, frais, seuils (pur)
│   ├── template_builder.py         # Proposition automatique d'un modèle à partir d'une facture exemple (pur)
│   ├── page_image.py               # Aperçu annoté d'une page (colonnes colorées, en-tête, articles) (Pillow)
│   ├── diagnostic_bundle.py        # Dossier de diagnostic .zip, anonymisation, rejeu sans PDF (pur)
│   └── template_wizard_ui.py       # Assistant « Créer / Modifier un modèle » (Streamlit)
├── config/                         # Règles métier éditables (versionnées)
│   ├── product_rules.json
│   ├── product_type_mapping.json
│   ├── collections.json          # (aussi graine de départ pour le Google Sheet)
│   └── supplier_formats.json     # formats de factures par fournisseur
├── data/
│   └── product_template.csv        # Template Shopify (ordre/nom des colonnes)
├── tests/
│   └── test_pipeline.py            # Tests unitaires et de bout en bout (logique pure)
├── requirements.txt
├── .streamlit/secrets.toml.example # Modèle de secrets (Google Sheets) — le vrai secrets.toml n'est jamais commité
├── .gitignore                      # Exclut notamment *.pdf (factures réelles)
├── README.md
└── DOCUMENTATION.md                # Ce fichier
```

### `app.py` — Interface et orchestration
- **Rôle** : seul fichier qui parle à l'utilisateur. Il enchaîne les modules, ne contient **aucune règle métier**.
- **Contenu clé** :
  - Navigation par `st.session_state` (pas de barre latérale ni de multipage) : `ss.page` = accueil (`render_landing`, 2 boutons), analyser (`ss.model` : grille `render_home`, assistant `WIZARD`, analyse `render_convert`) ou paramètres (`render_settings`, section dans `ss.settings_section` : Données métier, Réglages de conversion, Santé (`config_health`), Base de données Google Sheet, Avancé). Fil d'Ariane `render_breadcrumb` + 🏠 Accueil sur chaque page. La page Paramètres est affichée **avant** le chargement de la config : elle reste accessible si la config est invalide. Le PDF déposé est copié dans `ss.preloaded_pdf` pour survivre au changement de page.
  - `_init_store()` (`@st.cache_resource`) : lit les secrets, appelle `build_store`, retourne `(store, erreur)` ; en cas d'erreur l'app **bascule sur les JSON locaux** et affiche le message. Bloc « Base de configuration » dans la barre latérale (source active, lien, 🔄 Recharger).
  - Chargement de la config (`load_json` ×3 + `template_columns`) avec arrêt propre (`st.stop()`) si invalide.
  - `_analyze` (mise en cache par contenu) : lecture du PDF avec le modèle choisi (ou `AUTO`).
  - `render_home(cards)` : page d'accueil, grille de `GRID_COLUMNS` (5) cartes `st.container(border=True)` = image homogène (`_logo_image`, mise en cache) + bouton ; 1ʳᵉ case « ➕ Créer un nouveau modèle » (assistant), 2ᵉ « Détection automatique », puis une carte par fournisseur (`model_cards`, « (N versions) » s'il en a plusieurs).
  - État : `st.session_state.model` (None = accueil) ; `render_model_header` (logo, nom, « ← Changer de modèle ») ; `render_model_check` affiche le résultat de `check_model` avec un bouton « Basculer » qui change `model` sans perdre le PDF déposé.
  - `render_convert(choice)` : dépôt du PDF, contrôle, puis étapes « Vérifiez les lignes » et « Téléchargez le CSV » avec indicateurs (lignes, produits, unités, valeur d'achat, alertes), aperçu limité aux colonnes utiles (`PREVIEW_COLUMNS`) et CSV daté. En mode debug : `render_supplier_section` (bandeau seul) et panneau de debug. Bouton « ✏️ Modifier ce modèle avec cette facture » (`_edit_model`) ; `ss.model == WIZARD` affiche l'assistant (`render_wizard`) ; une facture passée par l'assistant est reprise par `ss.preloaded_pdf`.

### `converter/config.py` — Configuration (façade)
- **Rôle** : point unique pour les constantes et l'accès à la config, quel que soit le backend.
- **Contenu clé** :
  - Constantes métier : `TAG_NEW` (`nouveautés`), `WEIGHT_NORMAL_G` (500), `WEIGHT_DECK_G` (1000), `WEIGHT_UNIT` (`kg`).
  - `config_health(rules, mapping, collections, formats=None)` : liste des points de configuration à compléter (affichée dans Paramètres Shopify → Santé de la configuration) ; contrôle aussi les formats fournisseurs si `formats` est fourni.
  - `load_profiles()` : formats fournisseurs enregistrés → `({nom: liste ordonnée des champs numériques}, problèmes)`. **C'est ce qui adapte le parseur à la facture d'un fournisseur.** Les formats invalides sont ignorés et signalés, pas bloquants.
  - `set_store` / `get_store` : backend actif (par défaut `LocalJsonStore(CONFIG_DIR)`). `load_json(name)` / `save_json(name, data)` **délèguent** au backend : le reste du code ne sait pas d'où vient la config.
  - `template_columns(uploaded=None)` : colonnes du template (upload > `data/product_template.csv`), ordre conservé.
  - `FALLBACK_COLUMNS` : lu **à l'import du module** depuis `data/product_template.csv`.

### `converter/storage.py` — Backends de configuration ⚠️ *composant sensible*
- **Rôle** : lire/écrire les 4 documents de config (`product_rules.json`, `product_type_mapping.json`, `collections.json`, `supplier_formats.json`) via une interface unique `ConfigStore` (`load`, `save`, `refresh`, `description`, `url`). **N'importe ni Streamlit ni le reste du projet.**
- **Contenu clé** :
  - `StorageError` (sous-classe d'`OSError`, message lisible) ; `VALID_KINDS`.
  - `LocalJsonStore` : fichiers JSON, écriture atomique.
  - `SHEET_SCHEMAS` / `DOC_SHEETS` : description des onglets du Sheet (colonnes attendues) et du document auquel ils appartiennent.
  - `sheets_to_doc` / `doc_to_sheets` : conversions **pures** document ↔ onglets (colonnes dans un ordre libre, lignes vides ignorées).
  - `SheetsStore` : cache mémoire à TTL (30 s) pour limiter le quota d'API (**une seule lecture groupée** de tous les onglets) ; **création et pré-remplissage** des onglets manquants depuis la config locale ; à l'enregistrement, **seuls les onglets modifiés** sont réécrits.
  - `GSpreadGateway` : accès réel (compte de service) ; **journalise chaque étape avec sa durée** (`_step`) et traduit toute erreur en message actionnable via `explain_google_error` (API non activée + lien, partage, ID faux, `.xlsx`, quota, clé révoquée, horloge, réseau…) ; met en forme les onglets créés.
  - `resolve_settings` (d'où viennent les paramètres), `extract_spreadsheet_id`, `normalize_service_account` (corrige les `\\n` littéraux), `describe_service_account` (résumé **sans secret**).
  - `build_store(secrets, env, local)` : choisit le backend (voir §6). Lève `StorageError` si Google Sheets est configuré mais inutilisable.

### `converter/logs.py` — Journalisation
- **Rôle** : rendre chaque exécution traçable sans jamais fuiter de secret.
- **Contenu clé** : `redact()` (masque clés PEM, `private_key`, jetons `ya29.`, JWT, en-têtes Authorization) ; `RedactingFormatter` ; `RingBufferHandler` (2000 dernières lignes, lues par l'UI) ; `setup_logging()` **idempotent** (console, `logs/converter.log` rotatif, tampon) branché sur les loggers `converter`, `urllib3.connectionpool`, `google.auth`, `gspread` (les requêtes HTTP deviennent visibles) ; `get_entries` / `entries_text` / `clear_entries`. Niveau console : variable `LOG_LEVEL` (DEBUG par défaut).

### `converter/diagnostics.py` — Diagnostic de connexion (pur)
- **Rôle** : localiser le premier maillon défaillant de la chaîne secrets → clé → réseau → jeton → Sheet → onglets → lecture → écriture.
- **Contenu clé** : `Step` (statut `ok/warn/error/skip/info`, détail, piste, durée, trace) ; `run_diagnostics()` : étapes de type `chain` (ignorées après un échec) ou `config` (réseau et horloge, testés dès que Sheets est configuré) ; `inspect_secrets_files()` / `secrets_toml_problem()` (Streamlit lève **la même erreur** pour un `secrets.toml` absent ou invalide : on relit le TOML nous-mêmes pour donner ligne/colonne) ; `report_text()` (rapport partageable, secrets masqués). `diagnostics_ui.py` n'est que l'affichage (`@st.dialog`, onglets Diagnostic et Journal, téléchargements).

### `converter/models.py` — Modèle de données
- **Rôle** : structure commune entre parseur et UI.
- **Contenu clé** :
  - `LineItem` (dataclass) : `sku`, `description`, `qty`, `unit_price_gross` (PU HT brut), `unit_price_net` (PU net après remise), `total`, `public_price` (TTC), `barcode` (texte), `warnings`.
  - `EDITOR_COLUMNS` : correspondance attribut → libellé de colonne affiché dans le tableau éditable.
  - `items_to_df` / `df_to_items` : aller-retour avec l'éditeur Streamlit (gestion des `NaN`, des vides et de la colonne « Alertes »).

### `converter/template_builder.py` — Proposition automatique d'un modèle
- **Rôle** : à partir d'une facture exemple, proposer le modèle (`table` + options) que l'assistant fera confirmer. 100 % déterministe.
- **Principe « proposer puis mesurer »** : plusieurs candidats sont construits puis appliqués à la facture (`evaluate`, identique à
  `analyze`) et mesurés (`Evaluation.score` : total imprimé retrouvé, unités annoncées, lignes sans alerte, Qté × PU = Total,
  lignes lues) ; le meilleur gagne, à égalité le plus sûr. Candidats : (1) en-tête reconnu par ses libellés, complété des colonnes
  de mots voisines (`extend_description` : « Produit + Couleur ») ; (2) même en-tête, chiffres réattribués par le calcul
  (`best_triplet`, remise constante comprise : Carhartt) ; (3) en-têtes aux libellés inconnus classés par l'alignement des nombres
  (`header_choices`) et champs déduits des valeurs (`infer_fields` : référence = un code unique par ligne, désignation = 1re colonne
  de mots, quantité sans décimales…). Chaque candidat est aussi essayé avec les dispositions `LAYOUT_VARIANTS` (article sur plusieurs lignes `item_layout = stacked`, grille de tailles sans libellés `size_layout = grid`) ; une référence imprimée pour plusieurs coloris est recollée à la colonne voisine (`_sku_with_colour` : « STYLE NUMBER + CLR »). Options proposées seulement si elles améliorent la mesure : `page_break_labels` (« À reporter »),
  `ignore_lines` (en-tête de lettre répété collé à une désignation, sans n° de page ni de facture) ; plus `total_label` et `reference`.
- **Résultats sur les 7 vraies factures** : proposition identique au modèle enregistré 7/7 ; avec des libellés d'en-tête inconnus
  (test `test_unknown_header_labels_are_deduced_from_values_or_blocked`), 5/7 identiques, Adidas et Vans ne lisent aucune ligne
  et sont donc bloqués par les contrôles (jamais de modèle faux en silence).

### `converter/template_wizard_ui.py` — Assistant « Créer / Modifier un modèle »
- **Rôle** : 6 écrans en langage simple (facture exemple, fournisseur et n° de TVA — le nôtre n'est jamais proposé —, colonnes avec aperçu annoté et « L'en-tête n'est pas le bon ? », tailles, vérification, enregistrement). État dans `st.session_state['wiz']` ; calculs mis en cache (`_read`, `_propose`, `_evaluate`). Aucune règle : tout vient de template_builder, quality, identifiers, page_image, diagnostic_bundle. L'enregistrement (`upsert_template` + `save_json`) est désactivé tant qu'un contrôle ⛔ subsiste, y compris sur les factures supplémentaires (validation croisée, `template_builder.evaluate_pdf`). Fournisseur déjà enregistré (modification, ou même nom) : choix obligatoire à l'écran 6 entre `SAVE_NEW` (nouvelle version `next_version`, libellé facultatif, date du jour ; défaut quand on modifie) et `SAVE_FIX` (correction de la version ouverte, `_target_version`) ; sans choix, le contrôle « Nom du modèle » bloque. Réglages pré-remplis depuis `_base` (version modifiée, sinon version actuelle du même fournisseur). Renommer un modèle en cours de modification crée un nouveau modèle et laisse l'ancien intact.

### `converter/diagnostic_bundle.py` — Dossier de diagnostic
- `build_bundle` : .zip avec rapport.txt, trace.json, modele_propose.json, mots.json, texte.txt, page_N.png et le PDF (seulement sur demande). `anonymize_pages` / `anonymize_text` : lettres brouillées de façon reproductible sauf en-têtes et références ; sans image ni PDF. `load_pages_fixture(mots.json)` rejoue la lecture sans le PDF : un dossier reçu devient un test de non-régression (tests/fixtures/).

### `converter/table_parser.py` — Options facultatives d'un modèle
- `ParseOptions` (construit par `ParseOptions.from_template(modèle)` dans `analysis.analyze`) : `size_layout`, `sku_prefix`,
  `decimal`, `ignore_lines`, `page_break_labels`. Valeurs par défaut = lecture automatique **inchangée** : chaque branche ne
  s'active que si l'option est renseignée. Le modèle accepte aussi `table.sku = "A + B"` (référence recollée par un tiret,
  alerte si un morceau manque) et `table.barcode`. Un en-tête contenant des chiffres n'est accepté que si ces libellés sont
  exactement ceux du modèle. Schéma, validation et conservation à l'enregistrement : `formats.template_options`,
  `validate_options`, `keep_hidden_fields` ; Sheet : colonnes facultatives de `supplier_formats`.

### `converter/pdf_parser.py` — Extraction PDF ⚠️ *composant sensible*
- **Rôle** : transformer un PDF texte en `list[LineItem]`.
- **Contenu clé** :
  - Regex : `SKU_RE` (au moins un tiret, une lettre, un chiffre), `BARCODE_RE` (8–14 chiffres), `NUMBER_RE`, `IGNORE_RE` (en-têtes), `FOOTER_RE` (totaux/pied de page).
  - `PdfExtractionError` : exception à message **affichable tel quel** dans l'UI.
  - `extract_text` : mode `layout` de pypdf avec repli sur le mode standard ; gère PDF chiffré, corrompu, vide (scan).
  - `parse_text` : découpe en **blocs** (un SKU en début de ligne ouvre un bloc ; un pied de page le ferme).
  - `_parse_block` : récupère description, Gencod et **les N derniers nombres** (N = taille du profil) ; vérifie `Qté × PU Net ≈ Total`.
  - `parse_pdf` : point d'entrée direct (profil imposé) ; lève `PdfExtractionError` si aucun article.
  - `detect_profile(text, profiles)` : essaie tous les profils et retient celui qui produit le plus de lignes **sans alerte** (à égalité, le plus de colonnes). La vérification `Qté × PU Net = Total` sert de discriminant.

### `converter/normalizer.py` — Règles métier ⚠️ *composant sensible*
- **Rôle** : transformer un `LineItem` en `Product` (une ligne de variante).
- **Contenu clé** :
  - `Product` (dataclass) : titre, handle, vendor, type, tags, SKU, barcode, prix, coût, quantité, poids, options 1/2, alertes.
  - `normalize_size` (`2M→M`, `3L→L`, `4XL→XL`, `S/M` conservé), `detect_brand`, `detect_type` (retourne la règle **et** la désignation sans le mot-clé du type, pour éviter « Wallet - Wallet »), `slugify`, `_pop_token`.
  - `normalize_item` : applique, selon le `kind` du type détecté :
    - `deck` → option **Largeur**, titre terminé par la largeur ;
    - `wheel` → options **Dureté** + **Diamètre**, titre terminé par `99D - 56mm` ;
    - autres → option **Taille** si une taille explicite est détectée, couleur en fin de titre.
  - Coût = PU Net (repli PU brut) ; prix = prix public TTC (repli : coût × coef × TVA, avec alerte) ; poids 500 g / 1000 g (deck) ; tag `nouveautés` + collection autorisée éventuelle.

### `converter/shopify_builder.py` — Génération du CSV
- **Rôle** : produire le DataFrame final, colonnes et ordre **identiques au template**.
- **Contenu clé** :
  - `consolidate` : additionne les quantités des lignes identiques (même handle + SKU + options).
  - `build_dataframe` : 1ʳᵉ ligne d'un produit = infos complètes ; lignes suivantes = titre/vendor/type/tags vides, mais handle et options **répétés**. Valeurs fixes : `Inventory tracker=shopify`, `Continue selling when out of stock=DENY`, `Fulfillment service=manual`, `Status=Active`, `Published on online store=FALSE`.

### `converter/logos.py` — Cartes de l'accueil et logos
- **Rôle** : savoir quels modèles afficher et avec quelle image, sans Streamlit (Pillow seulement).
- **Contenu clé** : `model_cards(doc, profiles, templates)` (formats valides, ordre de la config ; une carte par fournisseur, `ModelCard.versions` = nombre de versions utilisables, logo pris sur n'importe laquelle de ses lignes) ; `resolve_logo(logo, name, directory)` (fichier déclaré, puis `slugify(name)` + extension standard, sinon `None`) ; `logo_thumbnail` (logo centré sans déformation sur un cadre fixe `THUMB_SIZE`, ou pastille `initials(name)` si absent ou illisible : jamais d'exception) ; `symbol_image` (cases ➕ et AUTO).

### `converter/model_check.py` — Contrôle du modèle choisi
- **Rôle** : vérifier, sur la même analyse (toutes les méthodes y sont déjà testées), que le PDF correspond au modèle imposé.
- **Contenu clé** : `check_model(choice, templates, analysis)` → `ModelCheck(level, message, suggestion)`. n° de TVA (`match`) trouvé → succès ; absent → alerte, avec le fournisseur reconnu par sa TVA s'il y en a un ; modèle sans TVA → comparaison avec `analysis.best_candidate` (la lecture générique des tableaux n'est jamais proposée). Version imposée alors qu'une autre version du même fournisseur lit plus de lignes sans alerte (`_better_version`) → alerte avec cette version en suggestion (bouton « Utiliser la version vN » dans app.py). Ne bloque jamais.

### `converter/identifiers.py` — Identifiants du fournisseur
- **Rôle** : trouver dans le texte d'une facture les identifiants proposables comme « texte qui reconnaît le fournisseur ».
- **Contenu clé** : `find_identifiers(text, own)` (TVA compacte ou espacée validée par format pays et clé française — un IBAN n'est jamais pris ; SIREN/SIRET validés par Luhn ; TVA française reconstituée à partir du SIREN quand elle est coupée, ex. V7 ; domaines e-mail et web), `supplier_identifiers` (sans les nôtres, TVA d'abord), `is_own`. Nos identifiants : réglage `own_identifiers` de `product_rules.json` (onglet `settings` du Sheet), lu par `config.own_identifiers()`.

### `converter/quality.py` — Contrôles avant enregistrement d'un modèle
- **Rôle** : dire, chiffres à l'appui, si un modèle lit correctement sa facture exemple (✅ ok, ⚠️ avertissement, ⛔ bloquant).
- **Contenu clé** : `printed_totals(text)` (totaux imprimés, HT/TTC/TVA, « 13 430,34 » ambigu proposé sous ses deux lectures), `best_total`, `fees(analysis)` (frais exclus du CSV mais comptés dans le total : lignes retirées `Candidate.fees` et lignes ignorées « Shipment » + montant), `quality_report(analysis, printed_total=, match=, name=, own=, templates=, replacing=)`. Seuils : total lignes + frais = total imprimé à max(0,05 € ; 0,1 %) près, unités = unités annoncées, ≥ 95 % de lignes sans alerte et Qté × PU Net = Total, aucune page du tableau ni ligne d'article oubliée, TVA présente, pas la nôtre ni celle d'un autre modèle (avec `replacing`, les versions du même fournisseur ne comptent pas comme conflit de nom ni de TVA).

### Versions d'un modèle (`converter/formats.py`)
- **Principe** : une ligne par version dans `supplier_formats`, même `name`. Champs facultatifs `VERSION_FIELDS` : `version` (absent = 1), `version_label`, `created`, `archived`. Les modèles existants (sans ces champs) sont la version 1 : rien ne change pour eux (CSV identique).
- **Chargement** (`formats_from_doc`) : versions archivées écartées ; doublon (nom, version) ou n° illisible signalés et ignorés. Clés de `templates` : la version actuelle (n° le plus élevé non archivé) garde le nom du fournisseur, les anciennes deviennent `version_key` « Nom · v1 ». Ordre : versions d'un fournisseur regroupées, actuelle d'abord (à score égal, `best_candidate` garde la première). Chaque modèle porte `supplier` et `version`.
- **Fonctions** : `entry_version`, `is_archived`, `current_version`, `next_version` (archivées comprises : un n° n'est jamais réutilisé), `archive_version` (jamais de suppression), `supplier_versions(templates)`, `version_caption`. `upsert_template(..., version=None)` remplace la version actuelle à sa place (ou crée la v1) ; avec un n°, remplace ou ajoute cette version seulement. `keep_hidden_fields` reporte les champs cachés par (nom, version) ; le logo, commun au fournisseur, vient de n'importe quelle version.
- **Analyse** (`analysis.analyze(..., versions)`) : en mode « Automatique » de la version, `best_version` retient la meilleure lecture parmi les versions du fournisseur choisi ; version imposée = analyse avec sa clé. **App** : `ss.model` = fournisseur, `ss.model_version` = clé imposée (vide = automatique) ; `render_versions` (sélecteur + « 🗂️ Archiver une version ») affiché seulement s'il y a plusieurs versions.

### `converter/config_ui.py` — Édition de la configuration depuis l'UI
- **Rôle** : consulter/ajouter/supprimer des éléments des JSON via `config_dialog()` (`@st.dialog`). Il passe par `load_json`/`save_json` : il fonctionne donc à l'identique avec JSON ou Google Sheets.
- **Contenu clé** : onglets Marques, Couleurs, Types, Mapping, Collections, JSON brut ; `KINDS` ; fonctions **pures** de validation (`clean_list`, `validate_types`, `validate_mapping`, `validate_collections`) ; `_save` (conserve la clé `_comment`). Un nouveau `type_key` crée une entrée vide dans le mapping.

### `config/*.json` — Règles métier
| Fichier | Contenu |
|---|---|
| `product_rules.json` | `brands`, `colors`, `product_types` (`keywords`, `type_key`, `kind`, `label`), `sized_numeric_kinds` |
| `product_type_mapping.json` | `type_key` → Product Type Shopify **exact** (vide = alerte) |
| `collections.json` | `allowed` (liste blanche) et `by_type_key` (type → collection, ajoutée dans `Tags`) |
| `supplier_formats.json` | `formats` : liste de `{name, columns, notes}` — `columns` = colonnes numériques de fin de ligne article, de gauche à droite (`qty`, `unit_price_gross`, `unit_price_net`, `total`, `public_price`) ; `qty` obligatoire, pas de doublon. Champ facultatif `logo` = fichier de `assets/logos/` (conservé par les éditeurs de Paramètres grâce à `formats.keep_logos`) |

### `data/product_template.csv`
Référence de la **structure** Shopify (57 colonnes). Seul l'en-tête est utilisé par le code.

### `tests/test_pipeline.py`
Couvre : masquage des secrets dans les logs, diagnostic (premier blocage, étapes ignorées, `secrets.toml` invalide ou mal nommé), traduction des erreurs Google, stockage Google Sheets (passerelle simulée : amorçage, aller-retour, cache, écritures minimales, édition directe, erreurs de colonnes, choix du backend), parsing (multi-lignes, Gencod, profil simple, détection automatique de profil), santé de la config, titres sans doublon de type, normalisation des tailles, génération CSV (regroupement, titres roues, type wallet), validations de config, aller-retour `save_json`. Aucun test ne touche l'interface Streamlit ni de vrai PDF.

---

## 3. 🔗 Graphique et carte des dépendances

### Flux de données

```text
PDF ──extract_text──▶ texte ──parse_text──▶ LineItem[] ──(édition UI)──▶ LineItem[]
   ──normalize_item (+ config JSON)──▶ Product[] ──build_dataframe (+ colonnes template)──▶ CSV
```

Règles de dépendance : `app.py` importe tout ; `models` et `storage` sont des **feuilles** (n'importent aucun autre module du projet) ; `config` ne dépend que de `storage` ; `normalizer` dépend de `models` et `config` ; `shopify_builder` dépend de `normalizer` et `config` ; `pdf_parser` ne dépend que de `models` ; `logos` est une feuille (Pillow) ; `model_check` ne dépend que d'`analysis`.

### Diagramme

```mermaid
graph TD
    APP["app.py<br/>(UI Streamlit)"]
    CUI["converter/config_ui.py"]
    CFG["converter/config.py"]
    MOD["converter/models.py"]
    PARS["converter/pdf_parser.py"]
    NORM["converter/normalizer.py"]
    BUILD["converter/shopify_builder.py"]
    LOGO["converter/logos.py"]
    CHK["converter/model_check.py"]
    STORE["converter/storage.py"]
    JSON[("config/*.json")]
    GS[("Google Sheet")]
    TPL[("data/product_template.csv")]
    TESTS["tests/test_pipeline.py"]

    APP --> CUI
    APP --> DIAGUI["converter/diagnostics_ui.py"]
    DIAGUI --> DIAG["converter/diagnostics.py"]
    DIAG --> STORE
    DIAG --> LOGS["converter/logs.py"]
    APP --> LOGS
    APP --> CFG
    APP --> MOD
    APP --> PARS
    APP --> NORM
    APP --> BUILD
    APP --> LOGO
    APP --> CHK

    CUI --> CFG
    PARS --> MOD
    NORM --> MOD
    NORM --> CFG
    BUILD --> NORM
    BUILD --> CFG

    CFG --> STORE
    STORE -. lit / écrit .-> JSON
    STORE -. API gspread .-> GS
    CFG -. lit l'en-tête .-> TPL
    CUI -. édite via save_json .-> JSON

    TESTS -.-> PARS
    TESTS -.-> NORM
    TESTS -.-> BUILD
    TESTS -.-> LOGO
    TESTS -.-> CHK
    TESTS -.-> CUI
    TESTS -.-> CFG
    TESTS -.-> STORE
```

---

## 4. 🚀 Points d'entrée et flux d'exécution

### Point d'entrée
Un seul : **`app.py`**, lancé par `streamlit run app.py`. Streamlit **ré-exécute le script de haut en bas à chaque interaction** ; l'état utile est donc recalculé à chaque fois (seule la lecture du PDF est mise en cache).

### Scénario 1 — Conversion d'une facture
1. `app.py` charge les 3 JSON et les colonnes du template (erreur → message + arrêt), puis affiche l'état de la config.
2. L'utilisateur choisit le modèle du fournisseur sur l'accueil (ou la détection automatique), puis dépose le PDF ; `check_model` contrôle le choix (n° de TVA, autre fournisseur reconnu) sans bloquer.
3. `_parse_document` → `extract_text` puis `detect_profile` / `parse_text` / `_parse_block` → `list[LineItem]` (ou `PdfExtractionError` affichée).
4. L'utilisateur corrige les lignes dans le tableau (`st.data_editor`) ; `df_to_items` reconstruit les `LineItem`.
5. Pour chaque ligne, `normalize_item` applique les règles (marque, type, options, titre, prix, poids, tags) → `Product` + alertes.
6. `build_dataframe` consolide, groupe par handle, remplit les colonnes du template.
7. Aperçu, alertes à vérifier, bouton de téléchargement du CSV.

### Scénario 2 — Modifier la configuration
Bouton 🛠️ → `config_dialog()` → édition → validation (`validate_*`) → `save_json` → backend actif (JSON atomique, ou écriture des seuls onglets modifiés du Google Sheet) → `st.rerun()`. La config étant relue à chaque exécution (cache TTL 30 s côté Sheets, invalidé à chaque écriture), **le changement est immédiatement actif** pour l'utilisateur ; les collègues le voient sous ~30 s ou via 🔄 Recharger.

### Scénario 3 — Modifier la configuration directement dans le Google Sheet
Édition dans le tableur (ajout/suppression/modification de lignes) → l'app relit le Sheet à l'expiration du cache ou au clic sur 🔄 Recharger. Un onglet mal formé (colonne renommée) produit un message d'erreur précis, et la barre latérale signale les incohérences (`config_health` : `kind` invalide, `type_key` en double, mapping manquant).

---

## 5. ✏️ Guide de modification du code

### Bonnes pratiques
- **Séparation des couches** : l'UI (`app.py`, `config_ui.py`) n'embarque aucune règle métier ; les modules `converter/*` (hors `config_ui`) **n'importent pas Streamlit**. Conservez cette règle, elle rend le code testable.
- **Une seule porte d'entrée pour la config** : tout accès passe par `config.load_json` / `save_json` ; n'ouvrez jamais `config/*.json` ni gspread depuis l'UI ou le métier. Un nouveau backend = une classe respectant `ConfigStore` + une branche dans `build_store`.
- **Logs** : utilisez `logging.getLogger("converter.<module>")` (jamais `print`) ; ne journalisez jamais un secret brut (`redact` est un filet de sécurité, pas une excuse) ; décrivez un compte de service avec `describe_service_account`.
- **Erreurs de config à toute épreuve** : n'avalez jamais une exception de lecture des secrets/config sans la journaliser et l'afficher (c'est ce qui cachait un `secrets.toml` invalide).
- **Quota Google** : ne contournez pas le cache de `SheetsStore` (limite ≈ 60 lectures/min/utilisateur) ; ajoutez de nouveaux champs en les rangeant dans un onglet existant ou en étendant `SHEET_SCHEMAS`/`DOC_SHEETS` **et** les deux fonctions de conversion.
- **Données avant code** : une marque, une couleur, un type ou un mapping se modifie dans `config/*.json` (ou via 🛠️), pas dans le code.
- **Messages d'erreur utilisateur** : levez `PdfExtractionError` (ou `ValueError` avec message clair) ; `app.py` les affiche, ne les masquez pas par un `except` silencieux.
- **Alertes plutôt que silence** : si une donnée est incertaine, ajoutez un texte dans `warnings`, ne devinez pas. Les règles métier interdisent d'inventer SKU, EAN, type ou quantité.
- **Nommage** : `snake_case` (fonctions/variables), `PascalCase` (classes), `MAJUSCULES` (constantes), `_prefixe` pour les helpers privés. Les clés JSON suivent le même style (`type_key`, `by_type_key`).
- **Effets de bord** : seuls `config.save_json` et `config_ui._save` écrivent sur disque ; ne dupliquez pas cette logique. Attention à l'import de `config.py` (lecture du template) et au cache de `_read_text` : il ne dépend que des octets du PDF, donc **pas** de la config JSON — ce qui est voulu, car parsing et normalisation s'exécutent après.
- **Constantes de format Shopify** (`TRUE/FALSE`, `DENY`, `Active`, `kg`) : alignées sur le template ; ne les changer qu'après essai d'un import réel.

### ⚠️ Composants qui risquent de devenir complexes
| Zone | Risque | Conseil |
|---|---|---|
| `pdf_parser._parse_block` | Heuristiques sur la queue numérique ; chaque nouveau format fournisseur tente d'y ajouter des cas | Préférer un **nouveau format fournisseur** (Paramètres Shopify → Données métier → *Modèles de facture*). Si les cas divergent trop, scinder en un parseur par fournisseur derrière une même fonction `parse_pdf`. |
| `normalizer.normalize_item` | Fonction longue (marque, type, options, titre, prix, tags) | La découper par `kind` (une fonction par type de produit) dès qu'une règle de plus s'ajoute. |
| Regex de tailles/largeurs/roues | Faux positifs (un « M » ou un « 8 » dans une désignation) | Ajouter un test par cas réel rencontré avant de modifier la regex. |
| `storage.py` | Deux représentations de la même config (JSON / onglets) à garder synchrones ; dernier enregistrement gagnant ; dépend d'un service externe | Toute évolution du schéma = `SHEET_SCHEMAS` + `sheets_to_doc` + `doc_to_sheets` + test d'aller-retour (`test_sheets_seed_and_roundtrip_equals_local`). |
| `config_ui.py` | Couplage fort UI/fichiers JSON, nombreux onglets | Garder les `validate_*` purs ; une nouvelle zone de config = un nouvel onglet + une validation + un test. |

### Procédure : ajouter ou modifier une fonctionnalité
1. **Écrire le test d'abord** dans `tests/test_pipeline.py` (cas réel anonymisé de préférence).
2. **Identifier la couche** et partir du bas :
   `models.py` (nouveau champ) → `pdf_parser.py` / `formats.py` (extraction) → `normalizer.py` (règle) → `shopify_builder.py` (colonne CSV) → `app.py` (affichage).
3. **Mettre à jour les imports** : dans `app.py`, importer depuis `converter.<module>` ; entre modules, imports **relatifs** (`from .models import LineItem`). Respectez le sens des dépendances du diagramme (pas d'import circulaire : `models`, `formats` et `storage` n'importent que `formats` (pour `storage`) ; `config` n'importe que `storage` et `formats`).
4. **Lancer `pytest`** puis `streamlit run app.py` et vérifier à la main.
5. **Mettre à jour la doc** (`README.md` / ce fichier) et committer.

### Exemples de recettes
- **Nouveau fournisseur / format de facture** : Paramètres Shopify → Données métier → *Modèles de facture* → ajouter une ligne (nom + colonnes numériques dans l'ordre de lecture) → il apparaît dans la grille de l'accueil (déposer son logo dans `assets/logos/<slug>.png`) et dans la détection automatique, sans toucher au code, si les SKU respectent `AAA-BBB-1234`. Sinon, assouplir `SKU_RE` avec un test dédié.
- **Nouveau type de produit** : 🛠️ → *Types de produit* (mots-clés, `type_key`, `kind`, libellé) → compléter le *Mapping* → c'est tout. Un nouveau **`kind`** (comportement d'options inédit) exige en plus : l'ajouter à `config_ui.KINDS` et une branche dans `normalizer.normalize_item`.
- **Nouvelle colonne Shopify à remplir** : ajouter la clé dans le dictionnaire `values` de `build_dataframe` (le nom doit être **exactement** celui du template, sinon elle est ignorée), et le champ correspondant dans `Product` si la valeur vient des règles.
- **Changer une valeur fixe** (poids, tag, statut) : constante dans `config.py` (poids, tag) ou `build_dataframe` (statut, etc.).

---

## 6. 🛠 Guide de prise en main rapide

### Variables d'environnement et secrets
**Tout est optionnel** : sans rien, l'app fonctionne avec `config/*.json`.

| Nom | Où | Rôle |
|---|---|---|
| `[gcp_service_account]` | `.streamlit/secrets.toml` | Clé JSON du compte de service Google |
| `[config_sheet] spreadsheet` | `.streamlit/secrets.toml` | URL ou ID du Google Sheet |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | variable d'env. | Alternative : contenu de la clé JSON |
| `LOG_LEVEL` | variable d'env. | Niveau de la console (`DEBUG` par défaut) |
| `CONFIG_SHEET_ID` | variable d'env. | Alternative : ID/URL du Sheet |
| `CONFIG_BACKEND=json` | variable d'env. | Force les fichiers JSON locaux |

Procédure complète (projet Google Cloud, partage du Sheet, secrets) : section « Stocker la configuration dans Google Sheets » du `README.md`.

### Installation
```bash
git clone <url-du-depot> && cd shopify-invoice-converter
python -m venv .venv
source .venv/bin/activate        # Windows : .venv\Scripts\activate
pip install -r requirements.txt
```

### Lancement
```bash
streamlit run app.py
```
Application disponible sur `http://localhost:8501`.

### Tests
```bash
pytest -q
```

### Premier paramétrage (à faire une fois)
1. **Paramètres Shopify** → Données métier → *5 · Type Shopify* : renseigner les valeurs exactes de vos Product Types (seul `wallet → Porte Feuille` est prérempli).
2. *Collections* : saisir la liste blanche si besoin.
3. *Marques / Couleurs / Types* : compléter avec vos données réelles.
4. Tester avec un PDF **anonymisé** ; ajuster le profil de colonnes ou corriger dans le tableau.
5. Committer `config/*.json`.

### Limites connues
- PDF **texte** uniquement (un scan nécessite un OCR préalable).
- L'extraction repose sur des heuristiques : valider chaque nouveau format fournisseur.
- Le template n'a pas de colonne *Collection* : les collections autorisées sont ajoutées dans `Tags`.
- Les canaux de vente (Whatnot, Point de Vente) ne sont pas dans le CSV : `Published on online store` est à `FALSE` et le reste se règle dans Shopify.
- Avec les JSON locaux sur un hébergement éphémère, les modifications faites via 🛠️ ne survivent pas au redémarrage : utiliser Google Sheets, ou exporter le JSON et le committer.
- Google Sheets : dernier enregistrement gagnant (pas de verrou entre éditeurs simultanés) ; quota de lecture limité (d'où le cache) ; le champ `_comment` des JSON n'est pas stocké dans le Sheet.
- Le `storage.py` réel (`GSpreadGateway`) n'est pas couvert par les tests automatiques (qui utilisent une passerelle simulée) : valider la connexion avec votre vrai Sheet.


## Annexe — Format des titres et lignes de frais
- **Titres** : roues `MARQUE Wheels - Nom - DIAMÈTRE - DURETÉ` (ex. `Wallstreet Wheels - Easy Formula - 52MM - 95A`) ; planches `MARQUE Board - Nom - Couleur` (la largeur n'est qu'une variante : deux largeurs = un produit) ; autres `MARQUE - Type - Nom - Couleur`. Le « Type » est le libellé (`label`) du type de produit ; vide = omis.
- **Tailles** reconnues dans la désignation : lettres, doubles (`S/M`, `JR/XS`…), numériques (vêtements) et pointures `42 EU`.
- **Lignes de frais** (`Delivery Charge…`, `Shipment`, `Frais de port`…) : ignorées avec une note, jamais importées comme produits (`analysis.drop_non_product_lines`).
- **Non-régression** : `tests/test_real_invoices.py` relit les vraies factures du dossier « Factures fournisseurs » (ou `INVOICES_DIR`) et vérifie lignes, unités et total HT imprimé.

## Annexe — Aperçu éditable (étape 3)

L'aperçu de l'étape 3 est un tableau éditable (`converter/preview_edit.py`). Les cellules modifiées sont reprises dans le CSV téléchargé.

- **Listes déroulantes issues de la configuration** : Vendor (onglet marques), Type (table Product Type), Tags (collections autorisées + « nouveautés », sélection multiple), Option 1/2 (noms usuels, tailles lettres et tailles FR des tableaux de conversion).
- **Listes Shopify fixes** : Status, Continue selling, unité de poids, TRUE/FALSE (Published, Charge tax, Requires shipping, Gift card).
- **Valeurs actuelles toujours proposées** : une valeur détectée mais absente de la configuration reste sélectionnable.
- **Non modifiable** : `URL handle` (dérivé du titre, partagé par les variantes). Pas d'ajout/suppression de lignes ici : faites-le à l'étape 2.
- Les modifications sont réinitialisées dès que l'étape 2 change. Le contrôle « produits sans Type » tient compte des Types choisis dans le tableau.
