# 📘 Documentation technique — Wall Street Skateshop Shopify Tools

> Architecture, rôle de chaque fichier, flux d'exécution et marche à suivre pour faire évoluer le projet. Pour l'usage courant, voir `README.md`.

---

## 1. 📌 Vue d'ensemble

### Objectif
Application web interne qui :
1. **Convertit** une facture ou un bon de livraison (BL) fournisseur au format PDF en **fichier CSV d'import produits Shopify** (colonnes identiques au template, variantes regroupées, règles de titre/prix/poids/tags appliquées).
2. **Crée et maintient les modèles de facture** des fournisseurs avec un assistant guidé (proposition automatique, contrôles chiffrés, versions).
3. Permet de **gérer les règles métier** (familles de produits, marques, collections, tailles, mots du titre, modèles de facture) depuis l'interface, sans toucher au code.

Le traitement est **100 % déterministe** (positions des mots, regex et règles de config) : aucun appel à une IA. La configuration vit dans des fichiers JSON (défaut) ou dans un **Google Sheet** servant de petite base de données partagée.

### Stack technique

| Domaine | Outil |
|---|---|
| Langage | Python 3.10+ |
| Interface | Streamlit ≥ 1.50 |
| Données tabulaires | pandas ≥ 2.0 |
| Lecture PDF | pdfplumber (positions des mots, faux gras) et pypdf (texte) ; PDF texte uniquement, pas d'OCR |
| Images | Pillow (logos, aperçu annoté) |
| Configuration | Fichiers JSON dans `config/` **ou** Google Sheets (gspread ≥ 6, compte de service) |
| Tests | pytest |

---

## 2. 🗂 Structure et rôle des fichiers

Trois couches, chacune dans son dossier :
- **`converter/`** — le **cœur métier**, pur : lecture des PDF, règles, CSV. N'importe **ni Streamlit, ni le stockage**.
- **`stockage/`** — la **configuration** (JSON local ou Google Sheets), le journal et le diagnostic de connexion. N'importe pas Streamlit.
- **`interface/`** — les **pages Streamlit**. Seule couche qui importe Streamlit ; aucune règle métier.

### Arborescence

```text
shopify-invoice-converter/
├── app.py                          # Point d'entrée : page, journal, connexion à la config, chargement, choix de la page
├── converter/                      # CŒUR MÉTIER (pur)
│   ├── models.py                   # LineItem + aller-retour avec le tableau éditable de l'étape 2
│   ├── pdf_parser.py               # Texte du PDF (pypdf / pdfplumber), faux gras, lecture « colonnes de fin de ligne »
│   ├── table_parser.py             # Lecture par colonnes (positions des mots, en-têtes, tailles, regroupements)
│   ├── analysis.py                 # Essaie toutes les méthodes de lecture et retient la plus cohérente
│   ├── formats.py                  # Schéma des modèles fournisseurs : colonnes, options, versions, validation
│   ├── sizes.py                    # Tableaux de tailles, conversion US/UK → FR, taille dans la désignation
│   ├── identifiers.py              # N° de TVA, SIREN, domaines du fournisseur (les nôtres exclus)
│   ├── normalizer.py               # Règles métier : LineItem → Product (marque, type, titre, options, prix, poids, tags)
│   ├── shopify_builder.py          # Product → DataFrame au format du template Shopify
│   ├── preview_edit.py             # Aperçu éditable de l'étape 3 (listes déroulantes, types des colonnes)
│   ├── breakdown.py                # Répartition par type de l'étape 2
│   ├── model_check.py              # Contrôle du modèle choisi (n° de TVA, autre fournisseur reconnu)
│   ├── quality.py                  # Contrôles avant enregistrement d'un modèle (totaux, unités, frais, seuils)
│   ├── template_builder.py         # Proposition automatique d'un modèle à partir d'une facture exemple
│   ├── page_image.py               # Aperçu annoté d'une page (colonnes colorées, en-tête, articles)
│   ├── diagnostic_bundle.py        # Dossier de diagnostic .zip, anonymisation, rejeu sans PDF
│   └── logos.py                    # Cartes de la grille des modèles, logos, pastille d'initiales
├── stockage/                       # CONFIGURATION ET STOCKAGE
│   ├── config.py                   # Façade load_json / save_json vers la source active, santé de la config, template
│   ├── sources.py                  # Sources de config : JSON local / Google Sheets (gspread), conversions onglets ↔ JSON
│   ├── migration.py                # Migration du Sheet ancien format → format actuel (python -m stockage.migration)
│   ├── tables_config.py            # Validation et tri des tableaux éditables (listes, tailles, modèles de facture)
│   ├── fiches_config.py            # Fiches familles / marques / collections : vue sur les documents et décomposition inverse
│   ├── journal.py                  # Journalisation : console + fichier + tampon mémoire, masquage des secrets
│   └── diagnostic.py               # Diagnostic pas à pas de la connexion Google Sheets
├── interface/                      # PAGES STREAMLIT
│   ├── etat.py                     # Navigation, réglages de session, connexion à la config, données chargées (AppData)
│   ├── bandeau.py                  # Bandeau (logo, planche animée) et fil d'Ariane
│   ├── accueil.py                  # Accueil (3 entrées), grille des modèles fournisseurs, page Fournisseurs
│   ├── page_analyse.py             # Écran d'analyse : versions, contrôle du modèle, étapes 2 et 3, CSV
│   ├── page_parametres.py          # Page Catalogue produits (5 écrans + prix et colonnes du CSV)
│   ├── page_preferences.py         # Préférences (thème, records) et menu « Système et dépannage »
│   ├── page_systeme.py             # Système et dépannage : santé, Google Sheet, outils avancés
│   ├── editeur_config.py           # Écrans du catalogue et modèles de facture (page Fournisseurs)
│   ├── assistant.py                # Assistant « Créer / Modifier un modèle » (6 écrans)
│   ├── debug.py                    # Mode debug : ce que l'application lit dans le PDF
│   └── onglets_diagnostic.py       # Diagnostic et journal (Système → Base de données Google Sheet)
├── config/                         # Règles métier (JSON, aussi graine de départ du Google Sheet)
├── assets/logos/, assets/brand/    # Logos des fournisseurs, logo du shop (bandeau)
├── data/product_template.csv       # Template Shopify (57 colonnes ; seul l'en-tête est utilisé)
├── tests/                          # Voir § 6
├── pytest.ini, requirements.txt, Demarrer.bat
├── .streamlit/secrets.toml.example # Modèle de secrets (Google Sheets) — le vrai secrets.toml n'est jamais commité
└── README.md, DOCUMENTATION.md
```

### Cœur métier (`converter/`)

**`analysis.py`** — `analyze(pdf, choice, profiles, templates, versions)` lit le PDF avec toutes les méthodes, de la plus spécifique à la plus générale : (1) modèles par en-têtes enregistrés, (2) en-têtes reconnus automatiquement, (3) formats « colonnes de fin de ligne ». Chaque lecture est un `Candidate` noté par `score` (fournisseur reconnu > lignes sans alerte > méthode > nombre de lignes) ; `best_candidate` retient la meilleure, `best_version` la meilleure parmi les versions d'un fournisseur. Les lignes de frais (`NON_PRODUCT_RE` : « Delivery Charge… », « Shipment », « Frais de port ») sont retirées par `split_non_product_lines` et gardées à part pour le contrôle du total. Ne lève jamais d'exception : voir `Analysis.error`.

**`pdf_parser.py`** ⚠️ *composant sensible* — `extract_text` (pypdf, mode `layout` avec repli ; PDF chiffré, corrompu, scan), `extract_text_plumber` et `dedupe_chars` / `dedupe_page` (**faux gras** : caractères imprimés deux fois, lus une seule fois sans jamais retirer « ll »), `parse_text` / `_parse_block` (lecture « fin de ligne » : un SKU AAA-BBB-1234 ouvre un bloc, les N derniers nombres sont mappés sur les colonnes du format). `PdfExtractionError` : message affichable tel quel.

**`table_parser.py`** ⚠️ *composant sensible* — `extract_pages` (mots positionnés, faux gras dédoublonné), `find_header` (en-tête sur 1 à 3 lignes), `assign_fields` (champ de chaque colonne, d'après le modèle ou `HEADER_SYNONYMS`), `parse_pages` (articles + `TableTrace` pour le debug) : désignation qui déborde, description au-dessus de la référence, **lignes de regroupement** (sous-totaux d'un modèle), tailles « 40 / 1 », grilles « Taille: / Quantité: » ou sans libellés, articles sur plusieurs lignes. `ParseOptions.from_template(modèle)` : options facultatives (`size_layout`, `item_layout`, `sku_prefix`, `decimal`, `ignore_lines`, `page_break_labels`, `size_pattern`) ; valeurs par défaut = lecture automatique inchangée.

**`formats.py`** — Schéma du document `supplier_formats` : `formats_from_doc` (→ formats « fin de ligne », modèles par en-têtes, problèmes), `validate_format` / `validate_table` / `validate_options`, conversions texte ↔ champ pour le Sheet (`columns_*`, `table_*`, `reference_*`), `supplier_in_text` (le texte identifiant du fournisseur figure-t-il dans le PDF ?), `upsert_template`, `keep_hidden_fields` / `keep_logos` (champs conservés quand un éditeur réécrit les formats), `drop_plan` (fichier déposé sur l'écran d'un fournisseur : lire, revenir au type du fichier, ou créer le modèle de ce type avec l'identité reprise, `identity_fields`), `attach_choices` (fournisseurs proposés en détection automatique pour un tableur inconnu).
- **Versions d'un modèle** : une ligne par version dans `supplier_formats`, même `name`. Champs facultatifs `VERSION_FIELDS` : `version` (absent = 1), `version_label`, `created`, `archived`. Versions archivées écartées au chargement ; la version actuelle (n° le plus élevé non archivé) garde le nom du fournisseur, les anciennes deviennent « Nom · v1 ». Fonctions : `entry_version`, `is_archived`, `current_version`, `next_version` (un n° n'est jamais réutilisé), `archive_version` (jamais de suppression), `supplier_versions`, `version_caption`.

**`sizes.py`** — Tableaux de correspondance US/UK → FR (`charts_from_doc`, `validate_charts`), `convert_size`, `size_key`, motifs de taille dans la désignation (`SIZE_PATTERNS`, dont `board` : largeur de planche « 7.50 X 28.25 », jamais proposé automatiquement ; `size_from_text`, `suggest_size_pattern`, `preview_sizes`).

**`identifiers.py`** — `find_identifiers(text, own)` : TVA compacte ou espacée validée (format pays, clé française ; un IBAN n'est jamais pris), SIREN/SIRET (Luhn), TVA française reconstituée à partir du SIREN, domaines ; `supplier_identifiers` (sans les nôtres, TVA d'abord), `is_own`. Nos identifiants : réglage `own_identifiers` (lu par `stockage.config.own_identifiers`).

**`normalizer.py`** ⚠️ *composant sensible* — `normalize_item` : `LineItem` → `Product` selon le `kind` du type détecté (`deck` → Largeur, `wheel` → Dureté + Diamètre, autres → Taille ; tailles converties en FR) ; `detect_brand`, `detect_type` (règle **et** désignation sans le mot-clé du type), `detect_color`, `product_tags`, `slugify` (handles et noms de fichiers de logos). Constantes métier : `TAG_NEW` (`nouveautés`), `WEIGHT_NORMAL_G` (500), `WEIGHT_DECK_G` (1000).

**`shopify_builder.py`** — `consolidate` (quantités des lignes identiques additionnées) et `build_dataframe` (colonnes et ordre **identiques au template** ; 1ʳᵉ ligne d'un produit complète, suivantes avec handle et options répétés ; valeurs fixes Shopify ; `WEIGHT_UNIT` = `kg`).

**`preview_edit.py`** — Aperçu éditable de l'étape 3 : `dropdown_options`, `to_editable` / `from_editable` (voir annexe).

**`breakdown.py`** — `type_breakdown` : une carte par type présent dans la facture (unités, références, valeur), non reconnus en tête.

**`model_check.py`** — `check_model(choice, templates, analysis)` → `ModelCheck(level, message, suggestion)` : n° de TVA du modèle trouvé, absent (avec le fournisseur reconnu s'il y en a un), ou autre version du même fournisseur qui lit mieux. Ne bloque jamais.

**`quality.py`** — Contrôles avant enregistrement d'un modèle (✅ ok / ⚠️ attention ; en interne avertissement ou grave), informatifs seulement : `printed_totals`, `best_total`, `fees`, `orphan_lines`, `quality_report(analysis, printed_total=, match=, name=, own=, templates=, replacing=)`. Seuils : total lignes + frais = total imprimé à max(0,05 € ; 0,1 %) près, unités = unités annoncées, ≥ 95 % de lignes sans alerte et Qté × PU Net = Total, aucune page ni ligne d'article oubliée, TVA présente, ni la nôtre ni celle d'un autre modèle. `resolution_actions` : conseils pour améliorer la lecture d'un contrôle grave. `QualityReport.can_save` : prérequis techniques remplis (`PREREQUISITE_KEYS` : nom non vide, nom existant seulement avec nouvelle version / correction) ; `reads_well` : aucun contrôle grave. `saved_match` : n° de TVA enregistré (vide s'il est le nôtre ou celui d'un autre fournisseur). `reading_doubts` : contrôles graves à l'usage (informe sans bloquer).

**`template_builder.py`** — Principe « proposer puis mesurer » : plusieurs candidats sont construits puis appliqués à la facture (`evaluate`, identique à `analyze`) et mesurés (`Evaluation.score` : total imprimé retrouvé, unités annoncées, lignes sans alerte, Qté × PU = Total, lignes lues). Candidats : en-tête reconnu par ses libellés (`extend_description` : « Produit + Couleur »), même en-tête avec chiffres réattribués par le calcul (`best_triplet`), en-têtes inconnus classés par l'alignement des nombres (`header_choices`, `infer_fields`), chacun essayé avec les dispositions `LAYOUT_VARIANTS`. `evaluate_pdf` : validation croisée sur une autre facture.

**`page_image.py`**, **`diagnostic_bundle.py`** — Aperçu annoté d'une page (`render_page`) ; dossier .zip de diagnostic (`build_bundle` : rapport, trace, modèle proposé, mots, texte, images, PDF sur demande), anonymisation reproductible (`anonymize_pages`), rejeu sans PDF (`load_pages_fixture` : un dossier reçu devient un test, `tests/fixtures/`).

**`logos.py`** — `model_cards` (une carte par fournisseur, `versions` = nombre de versions), `resolve_logo` (fichier déclaré, sinon `slugify(nom)` + extension), `logo_thumbnail` (logo centré sur un cadre fixe, ou pastille d'initiales), `action_icon` (pictogrammes dessinés des cartes d'action : feuille + loupe, bandeau rouge « PDF », grille verte, médaillon « + » ; fond blanc et marge des logos), `symbol_image` (pastille texte de repli).

### Configuration et stockage (`stockage/`)

**`config.py`** — Point unique d'accès à la config : `set_store` / `get_store` (source active, par défaut `LocalJsonStore(CONFIG_DIR)`), `load_json(nom)` / `save_json(nom, données)` qui **délèguent** à la source active ; `load_formats`, `own_identifiers`, `config_health` (points à compléter), `template_columns` (upload > `data/product_template.csv`). Chemins : `CONFIG_DIR`, `LOGO_DIR`.

**`sources.py`** ⚠️ *composant sensible* — Interface unique `ConfigStore` (`load`, `save`, `refresh`, `description`, `url`). `LocalJsonStore` (écriture atomique). `SHEET_COLUMNS` (clé interne → en-tête français) / `SHEET_SCHEMAS` / `SHEET_OPTIONAL` / `DOC_SHEETS` : un onglet par objet ; un onglet peut alimenter plusieurs documents (Types de produits → règles, Type Shopify, collections ; Marques → règles, collections). Listes dans une cellule : « ; ». `LEGACY_*` : ancien format (13 onglets anglais), lu, détecté par `detect_format`, jamais écrit (sauf les records). `sheets_to_doc` / `doc_to_sheets` / `docs_to_sheets` : conversions **pures** document ↔ onglets (ordre des colonnes libre, en-têtes sans casse ni accents, ancien nom anglais accepté). `SheetsStore` : cache mémoire à TTL (30 s, une lecture groupée), `format` détecté, création et pré-remplissage des onglets manquants (jamais dans un Sheet à l'ancien format, alors en lecture seule), réécriture des seuls onglets modifiés (onglets partagés recalculés avec les autres documents relus du cache). `GSpreadGateway` : accès réel, chaque étape journalisée, erreurs traduites par `explain_google_error`. `build_store(secrets, env, local)` : choix de la source.

**`tables_config.py`** — Fonctions pures des tableaux éditables : `validate_size_charts`, `validate_templates`, `clean_list`, `text_df`, `sort_section` (« Trier A → Z » ; jamais les familles, dont l'ordre décide de la détection).

**`fiches_config.py`** — Fonctions pures des écrans du Catalogue produits, sans changer le format de stockage : `families_from_docs` / `docs_from_families` (une fiche par famille = règle de `product_types` + Type Shopify + collections du type), `brands_from_docs` / `docs_from_brands` (marque + `by_brand`), `apply_collection_list` (renommage et suppression propagés), `new_type_key` (code généré depuis le nom, jamais modifié ensuite), `move_family`, `family_problems` / `keyword_conflicts` / `brand_problems` (contrôles), `chart_usage` / `rename_chart`, `collection_usage`, `try_designation` (essai avec `normalize_item`), `KIND_CHOICES` (variantes en langage courant), noms des écrans (`SCREEN_*`, repris par `config_health`). Ce qui n'est pas modifié est rendu tel quel (ordre, valeur texte ou liste, réglages orphelins) : testé par aller-retour (`tests/configuration/test_fiches.py`).

**`journal.py`** — `redact()` (clés PEM, `private_key`, jetons, JWT, Authorization), `RingBufferHandler` (2000 dernières lignes, lues par l'interface), `setup_logging()` **idempotent** (console, `logs/converter.log` rotatif, tampon) branché sur les loggers `converter.*`, `urllib3.connectionpool`, `google.auth`, `gspread`. Niveau console : `LOG_LEVEL`.

**`diagnostic.py`** — Localise le premier maillon défaillant (secrets → clé → réseau → jeton → Sheet → onglets → lecture → écriture) : `run_diagnostics`, `inspect_secrets_files` / `secrets_toml_problem` (Streamlit lève la même erreur pour un `secrets.toml` absent ou invalide), `report_text` (rapport partageable, secrets masqués). Étape « Format et onglets attendus » (ancien format signalé, anciens onglets ignorés) ; `sheet_content_problems` : saisies à vérifier (collection inconnue ou séparée par une virgule, code en double, type sans mot reconnu, réglage absent).

**`migration.py`** — Migration du Sheet ancien format → format actuel, lancée à la main (`python -m stockage.migration --sheet|--xlsx … [--appliquer] [--annuler]`) : `plan_migration` (rapport, normalisations de même effet, points bloquants : valeur contenant « ; »), `apply_plan` (écriture, relecture comparée, puis archivage « ANCIEN · … », jamais de suppression), `plan_rollback`, `guide_rows` (onglet Guide tiré de `SHEET_COLUMNS`), `XlsxGateway` (simulation sur un export .xlsx). Idempotente.

### Interface (`interface/`)

Navigation par `st.session_state` (pas de multipage) : `ss.page` = accueil, analyser (`ss.model` : `None` = grille, `WIZARD` = assistant, sinon le fournisseur), fournisseurs, paramètres = Catalogue produits (`ss.settings_section`) ou préférences (`ss.prefs_section` : mes préférences ou une section de Système et dépannage). Une session d'une version précédente (`settings_section` = `data`, `health`, `sheet`, `advanced` ; `model` = `SUPPLIERS`) est redirigée par `init_session`. `open_section` mène à un écran du catalogue ou de Système ; `health_link` donne l'écran qui corrige un point de santé. Les réglages vivent dans des clés `opt_*` pour survivre au changement de page ; la facture déposée est gardée dans `ss.preloaded_pdf` (`WizardPdf`).

- **`etat.py`** : constantes de navigation, `init_session`, `go`, `open_section`, `read_secrets` et `init_store` (`@st.cache_resource` : en cas d'erreur, retour aux JSON locaux avec le message), `health_points`, `AppData` (config chargée une fois par exécution et passée aux pages).
- **`bandeau.py`** : `render_header` (HTML/CSS via `st.html`, classes `ws-hdr-*`, planche dessinée en CSS car le SVG est filtré ; à revérifier après une mise à jour de Streamlit), `render_breadcrumb`.
- **`accueil.py`** : `render_landing` (3 cartes), `render_home` (grille de 5 cartes : ➕ créer, détection automatique, un fournisseur par carte), navigation `pick_model` / `back_home` / `use_model` / `open_suppliers`. `render_suppliers` : page « 🚚 Fournisseurs » qui affiche les modèles de facture (`editeur_config.render_invoice_models`, fragment autour de `_formats_tab`) ; quitter la page relance l'application, la grille relit donc la config.
- **`page_analyse.py`** : `render_model_header` (logo, versions, archivage), `render_convert` (dépôt, contrôle du modèle, mode debug, étape 2 éditable avec indicateurs et répartition, étape 3 aperçu éditable et CSV daté). `_analyze` est mis en cache par contenu.
- **`page_parametres.py`** : `render_settings` (Catalogue produits : menu avec points de santé, écrans du catalogue, prix et colonnes du CSV) ; s'affiche **avant** le chargement de la config, comme la page Fournisseurs, pour rester accessible si elle est invalide.
- **`page_preferences.py`**, **`page_systeme.py`** : Préférences (thème, compte, records) et « Système et dépannage » (`render_system` : santé, Google Sheet, outils avancés), réservé à la connexion quand elle existera.
- **`editeur_config.py`** : écrans du catalogue (`render_business_config(écran)`, fragment Streamlit : `_families_tab` / `_family_form`, `_brands_tab`, `_collections_tab`, `_sizes_tab`, `_words_tab`), modèles de facture (`_formats_tab`) et JSON brut (`render_raw_json`), via `load_json` / `save_json` : identique en JSON ou Google Sheets. Une fiche relit les documents au moment d'enregistrer et n'écrit que ceux qui changent.
- **`assistant.py`** : 6 écrans (facture exemple, fournisseur et n° de TVA, colonnes avec aperçu annoté, tailles, vérification, enregistrement). État dans `ss['wiz']` ; aucune règle : tout vient de `template_builder`, `quality`, `identifiers`, `page_image`, `diagnostic_bundle`. Enregistrement désactivé tant qu'un contrôle ⛔ subsiste ; fournisseur déjà enregistré : choix entre nouvelle version et correction de la version ouverte.
- **`debug.py`**, **`onglets_diagnostic.py`** : panneau de debug ; diagnostic et journal.

### `config/*.json` — Règles métier
| Fichier | Contenu |
|---|---|
| `product_rules.json` | `brands`, `colors`, `product_types` (`keywords`, `type_key`, `kind`, `label`, `size_chart`), `sized_numeric_kinds`, `own_identifiers`, `title_ignore` |
| `product_type_mapping.json` | `type_key` → Product Type Shopify **exact** (vide = alerte) |
| `collections.json` | `allowed` (liste blanche), `by_type_key` et `by_brand` (collections ajoutées dans `Tags`) |
| `size_conversions.json` | `charts` : lignes (`chart`, `system`, `from`, `to`) |
| `supplier_formats.json` | `formats` : modèles par en-têtes (`table`, `match`, options, versions, `logo`) ou formats « fin de ligne » (`columns`, méthode historique : plus éditables dans l'interface, encore lus s'ils sont présents) |

---

## 3. 🔗 Dépendances

### Flux de données

```text
PDF ──extract_pages / extract_text──▶ mots positionnés + texte ──analyze (toutes méthodes)──▶ LineItem[]
   ──(étape 2, éditable)──▶ normalize_item (+ config) ──▶ Product[] ──build_dataframe (+ template)──▶ CSV (étape 3, éditable)
```

### Sens des imports

```mermaid
graph TD
    APP["app.py"] --> UI["interface/"]
    APP --> ST["stockage/"]
    APP --> CORE["converter/"]
    UI --> ST
    UI --> CORE
    ST --> CORE
    ST -. lit / écrit .-> JSON[("config/*.json")]
    ST -. API gspread .-> GS[("Google Sheet")]
```

Règles : `converter/` n'importe **que** `converter/` ; `stockage/` importe `converter/` (schémas des formats et des tailles) ; seule `interface/` importe Streamlit. Dans `converter/` : `models` est une feuille ; `pdf_parser` → `models` ; `table_parser` → `pdf_parser`, `formats`, `sizes` ; `analysis` → `table_parser`, `pdf_parser`, `formats` ; `normalizer` → `models`, `sizes` ; `shopify_builder` → `normalizer`.

---

## 4. 🚀 Points d'entrée et flux d'exécution

### Point d'entrée
Un seul : **`app.py`**, lancé par `streamlit run app.py` (ou `Demarrer.bat`). Streamlit **ré-exécute le script de haut en bas à chaque interaction** ; seuls la connexion à la config, l'analyse du PDF et les images sont mis en cache.

### Scénario 1 — Conversion d'une facture
1. `app.py` connecte la source de config, affiche le bandeau, charge la config dans `AppData` (erreur → message + lien vers Paramètres).
2. L'utilisateur choisit le modèle (ou la détection automatique) et dépose le PDF ; `analyze` lit le PDF ; `check_model` contrôle le choix sans bloquer.
3. Étape 2 : l'utilisateur corrige les lignes (`st.data_editor`) ; `df_to_items` reconstruit les `LineItem`.
4. `normalize_item` applique les règles → `Product` + alertes ; `build_dataframe` produit le tableau au format du template.
5. Étape 3 : aperçu éditable (`to_editable` / `from_editable`), contrôle des produits sans Type, téléchargement du CSV.

### Scénario 2 — Créer ou modifier un modèle
Grille → « ➕ Créer un nouveau modèle » (ou « ✏️ Modifier ce modèle avec cette facture ») → `interface/assistant.py` : `propose_template` → choix de l'utilisateur → `evaluate` + `quality_report` → `upsert_template` + `save_json`.

### Scénario 3 — Modifier la configuration
Catalogue produits (ou Fournisseurs) → édition → contrôles immédiats (`fiches_config.*_problems`, `tables_config.validate_*`) → décomposition en documents (`fiches_config.docs_from_*`) → `save_json` → source active (JSON atomique, ou seuls les onglets modifiés du Google Sheet). Modification directe dans le Google Sheet : relue à l'expiration du cache (~30 s) ou via 🔄 Recharger.

---

## 5. ✏️ Guide de modification du code

### Bonnes pratiques
- **Séparation des couches** : aucune règle métier dans `interface/` ; `converter/` et `stockage/` n'importent pas Streamlit. C'est ce qui rend le code testable.
- **Une seule porte d'entrée pour la config** : tout accès passe par `stockage.config.load_json` / `save_json`. Une nouvelle source = une classe respectant `ConfigStore` + une branche dans `build_store`.
- **Format de la config** : toute évolution du schéma = `SHEET_COLUMNS` (+ `_OPTIONAL_KEYS`) + `sheets_to_doc` + `docs_to_sheets` + test d'aller-retour (dont `tests/configuration/test_format_sheet.py` sur la copie anonymisée du vrai Sheet) ; les données existantes doivent se charger sans migration (champs nouveaux facultatifs). Un changement d'onglets = une migration (`stockage/migration.py`) : simulation par défaut, vérification par relecture, archivage sans suppression.
- **Logs** : `logging.getLogger("converter.<module>")`, jamais `print` ; ne journalisez jamais un secret brut.
- **Erreurs** : levez `PdfExtractionError` ou `ValueError` avec un message clair ; ne les masquez pas par un `except` silencieux.
- **Alertes plutôt que silence** : une donnée incertaine va dans `warnings`. Les règles métier interdisent d'inventer SKU, EAN, type, prix ou quantité.
- **Constantes Shopify** (`TRUE/FALSE`, `DENY`, `Active`, `kg`) : alignées sur le template ; ne les changer qu'après essai d'un import réel.

### Procédure : ajouter ou modifier une fonctionnalité
1. **Écrire le test d'abord** dans le dossier de tests du domaine (cas réel anonymisé de préférence : `diagnostic_bundle` → `tests/fixtures/`).
2. Partir du bas : `models.py` → `table_parser.py` / `formats.py` (lecture) → `normalizer.py` (règle) → `shopify_builder.py` (colonne CSV) → `interface/` (affichage).
3. **Lancer `pytest`**. Si une sortie golden change, vérifier que c'est voulu (diff dans `tests/golden/_local/actuel/`), puis la figer à nouveau (`tests/golden/regenerer.py`).
4. `streamlit run app.py` et vérifier à la main ; mettre à jour la doc.

### Exemples de recettes
- **Nouveau fournisseur** : « ➕ Créer un nouveau modèle » (assistant), logo dans `assets/logos/<slug>.png`.
- **Nouvelle famille de produits** : Catalogue produits → 👕 Familles de produits → ➕ Nouvelle famille (une seule fiche). Un nouveau **`kind`** exige en plus : `VALID_KINDS` (`stockage/sources.py`), `KIND_CHOICES` (`stockage/fiches_config.py`) et une branche dans `normalizer.normalize_item`.
- **Nouvelle colonne Shopify à remplir** : clé dans `values` de `build_dataframe` (nom **exact** du template) et champ dans `Product` si la valeur vient des règles.

---

## 6. 🧪 Tests

`pytest` (configuration dans `pytest.ini`). Durée : ~2 min 30, dont ~1 min 45 pour le filet golden ; `pytest -m "not golden"` pour une passe rapide.

| Dossier | Contenu |
|---|---|
| `tests/lecture/` | Lecture par colonnes, faux gras, regroupements, règles de lecture, articles sur plusieurs lignes, options d'un modèle, colonnes de fin de ligne |
| `tests/export_csv/` | Règles du CSV Shopify, normalisation, aperçu éditable, répartition par type |
| `tests/tailles/` | Conversion US/UK → FR, taille dans la désignation |
| `tests/modeles/` | Formats, versions, grille des modèles et logos, identifiants du fournisseur |
| `tests/assistant/` | Proposition de modèle, contrôles qualité, résolution des blocages, aperçu et dossier de diagnostic, facture VPM V2 |
| `tests/configuration/` | Éditeurs de config, santé, stockage JSON / Google Sheets (passerelle simulée), format du Sheet et migration (copie anonymisée `tests/fixtures/sheet_ancien_anonymise.json`), journal et diagnostic |
| `tests/test_factures_reelles.py` | Les vraies factures de « Factures fournisseurs » : lignes, unités, total HT, fournisseur reconnu |
| `tests/test_golden.py` | **Filet golden** (ci-dessous) |
| `tests/aides.py` | Outils partagés (lignes synthétiques, config de référence, Google Sheet simulé, factures attendues) |

### Filet golden
Fige, octet pour octet, ce que l'application produit, pour garantir qu'un nettoyage ou une réorganisation ne change rien :
- pour chaque facture de « Factures fournisseurs » et chaque choix de la grille (détection automatique, chaque fournisseur, chaque version imposée, profil « fin de ligne ») : lignes lues, contrôle du modèle, alertes et répartition de l'étape 2, **CSV final** (et variante « prix de secours ») ;
- pour chaque facture : proposition de l'assistant et texte de ses contrôles ;
- aller-retour JSON ↔ onglets du Google Sheet des 5 documents, santé de la config, cartes et miniatures des logos.

La config utilisée est une copie figée (`tests/golden/config_figee/`) : modifier `config/` ne casse pas le filet. Git ne garde que les **empreintes** (`tests/golden/empreintes.json`) ; les sorties complètes, qui contiennent le contenu des vraies factures, restent sur ce PC (`tests/golden/_local/`, ignoré par Git). En cas d'écart, la sortie obtenue est écrite dans `tests/golden/_local/actuel/` et le début du diff est affiché. Pour accepter **volontairement** un changement : `.venv\Scripts\python.exe tests\golden\regenerer.py`. Les sorties dépendent des versions de pypdf, pdfplumber, pandas et Pillow : après une mise à jour de ces bibliothèques, contrôler le diff puis régénérer.

---

## 7. 🛠 Prise en main rapide

### Variables d'environnement et secrets
**Tout est optionnel** : sans rien, l'app fonctionne avec `config/*.json`.

| Nom | Où | Rôle |
|---|---|---|
| `[gcp_service_account]` | `.streamlit/secrets.toml` | Clé JSON du compte de service Google |
| `[config_sheet] spreadsheet` | `.streamlit/secrets.toml` | URL ou ID du Google Sheet |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | variable d'env. | Alternative : contenu de la clé JSON |
| `CONFIG_SHEET_ID` | variable d'env. | Alternative : ID/URL du Sheet |
| `CONFIG_BACKEND=json` | variable d'env. | Force les fichiers JSON locaux |
| `LOG_LEVEL` | variable d'env. | Niveau de la console (`DEBUG` par défaut) |
| `INVOICES_DIR` | variable d'env. | Autre dossier de vraies factures pour les tests |

Procédure complète (projet Google Cloud, partage du Sheet, secrets) : `README.md`, « Stocker la configuration dans Google Sheets ».

### Limites connues
- PDF **texte** uniquement (un scan nécessite un OCR préalable).
- Le template n'a pas de colonne *Collection* : les collections autorisées sont ajoutées dans `Tags`.
- Les canaux de vente ne sont pas dans le CSV : `Published on online store` est à `FALSE`, le reste se règle dans Shopify.
- Avec les JSON locaux sur un hébergement éphémère, les modifications faites dans Paramètres ne survivent pas au redémarrage : utiliser Google Sheets.
- Google Sheets : dernier enregistrement gagnant (pas de verrou entre éditeurs) ; quota de lecture limité (d'où le cache) ; le champ `_comment` des JSON n'est pas stocké dans le Sheet.
- `GSpreadGateway` (accès réel au Sheet) n'est pas couvert par les tests automatiques (passerelle simulée) : valider la connexion avec le vrai Sheet.

---

## Annexe — Format des titres et lignes de frais
- **Titres** : roues `MARQUE Wheels - Nom - DIAMÈTRE - DURETÉ` (ex. `Wallstreet Wheels - Easy Formula - 52MM - 95A`) ; planches `MARQUE Board - Nom - Couleur` (la largeur n'est qu'une variante : deux largeurs = un produit) ; autres `MARQUE - Type - Nom - Couleur`. La couleur vient de la colonne « Couleur » du modèle si elle est renseignée (retirée du nom pour éviter le doublon ; non utilisée pour les roues), sinon de la désignation (`detect_color`). Le « Type » est le libellé (`label`) du type de produit ; vide = omis.
- **Tailles** reconnues dans la désignation : lettres, doubles (`S/M`, `JR/XS`…), numériques (vêtements) et pointures `42 EU`.
- **Lignes de frais** (`Delivery Charge…`, `Shipment`, `Frais de port`…) : ignorées avec une note, jamais importées comme produits (`analysis.split_non_product_lines`), mais comptées dans le contrôle du total.

## Annexe — Aperçu éditable (étape 3)

L'aperçu de l'étape 3 est un tableau éditable (`converter/preview_edit.py`). Les cellules modifiées sont reprises dans le CSV téléchargé.

- **Listes déroulantes issues de la configuration** : Vendor (onglet marques), Type (table Product Type), Tags (collections autorisées + « nouveautés », sélection multiple), Option 1/2 (noms usuels, tailles lettres et tailles FR des tableaux de conversion).
- **Listes Shopify fixes** : Status, Continue selling, unité de poids, TRUE/FALSE (Published, Charge tax, Requires shipping, Gift card).
- **Valeurs actuelles toujours proposées** : une valeur détectée mais absente de la configuration reste sélectionnable.
- **Non modifiable** : `URL handle` (dérivé du titre, partagé par les variantes). Pas d'ajout/suppression de lignes ici : faites-le à l'étape 2.
- Les modifications sont réinitialisées dès que l'étape 2 change. Le contrôle « produits sans Type » tient compte des Types choisis dans le tableau.
