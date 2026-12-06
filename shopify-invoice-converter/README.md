# Facture / BL fournisseur → CSV Shopify

Application Streamlit qui convertit un PDF fournisseur (facture ou bon de livraison) en CSV d'import Shopify.

## Parcours utilisateur
1. **Choisir** le modèle de facture du fournisseur sur l'accueil (grille de logos, ou « Détection automatique ») → 2. **Déposer** le PDF : un contrôle vérifie que le n° de TVA du modèle figure dans le PDF et signale, avec un bouton pour basculer, un autre fournisseur reconnu (l'alerte ne bloque jamais) → 3. **Vérifier** les lignes dans un tableau éditable (indicateurs et alertes) → 4. **Télécharger** le CSV. « ← Changer de modèle » ramène à l'accueil.

**Nouveau fournisseur** : case « ➕ Créer un nouveau modèle ». Un assistant en 6 écrans (facture exemple → fournisseur et n° de TVA → colonnes du tableau, avec un aperçu de la page → tailles → vérification chiffrée → enregistrement) propose le modèle tout seul et contrôle la lecture (total HT, unités, pages, lignes oubliées, n° de TVA) : les points à vérifier sont signalés avec des conseils pour améliorer la lecture, mais l'enregistrement reste toujours possible (seuls un nom vide ou un nom déjà pris sans choisir « nouvelle version » / « correction » l'empêchent). Un n° de TVA qui est le nôtre ou celui d'un autre fournisseur n'est pas enregistré. Une 2ᵉ facture du même fournisseur peut confirmer le modèle. En cas d'échec, « 🆘 Je n'y arrive pas » télécharge un dossier de diagnostic (anonymisable) à envoyer à l'administrateur. « ✏️ Modifier ce modèle avec cette facture » (écran d'analyse) rouvre l'assistant sur un modèle existant. Les logos s'ajoutent dans `assets/logos/<nom-du-fournisseur>.png` (sinon : initiales).

## Lancer
Sous Windows : double-cliquer sur `Demarrer.bat` (prépare l'environnement Python puis ouvre l'application). Sinon :
```bash
python -m venv .venv && source .venv/bin/activate   # Windows : .venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py
pytest                      # tous les tests (~2 min 30)
pytest -m "not golden"      # passe rapide, sans le filet golden
```

## Structure
```
app.py          # point d'entrée Streamlit
converter/      # cœur métier, sans Streamlit : lecture des PDF, règles, CSV
stockage/       # configuration (JSON local ou Google Sheets), journal, diagnostic de connexion
interface/      # pages Streamlit : accueil, analyse, assistant, Fournisseurs, Catalogue produits, Préférences
config/         # règles métier (JSON) ; aussi graine de départ du Google Sheet
assets/         # logos des fournisseurs (assets/logos/) et du shop (assets/brand/)
data/product_template.csv   # template Shopify (ordre des colonnes)
tests/          # tests par domaine + filet golden (voir DOCUMENTATION.md § 6)
```
Rôle de chaque fichier, dépendances et guide de modification : `DOCUMENTATION.md`.

## Lecture des factures
La **détection automatique** essaie, dans cet ordre de préférence :
1. les **modèles par en-têtes** enregistrés, en priorité celui dont l'*identifiant* (nom, n° de TVA…) figure dans le PDF ;
2. la **lecture automatique du tableau** : l'en-tête (« Quantité », « Prix Net », « Montant HT »…, même sur 2-3 lignes) est reconnu, et chaque nombre est rangé sous l'en-tête le plus proche. Elle fonctionne quel que soit le nombre de colonnes : les colonnes inutiles (Remise, TVA, Taille…) sont ignorées. Sans colonne de prix net mais avec une remise, le PU Net est calculé à partir de Total ÷ Qté. Une colonne **« Taille / Quantité »** (`3913 / 1  40 / 1  42 / 2…`, éventuellement sur plusieurs lignes) donne **une ligne par taille** : variante Shopify « Taille », SKU `LC1068-3913`, pointures Adidas décodées (`3913` = 39 1/3, `4223` = 42 2/3), avec une alerte si la somme des tailles ne correspond pas à la Qté totale ;
3. les formats **« colonnes de fin de ligne »** ci-dessous.

**🐞 Mode debug** (⚙️ Préférences → Système et dépannage → Outils avancés) : sous le PDF déposé, on voit les méthodes testées, les colonnes détectées, le rôle de chaque ligne (en-tête, article, suite, pied, ignorée) et pourquoi, le texte brut et les coordonnées des mots.

**Modèle fournisseur** : en mode debug, un bandeau 🏷️ indique le modèle fournisseur utilisé (et le texte qui l'a fait reconnaître), ou qu'aucun modèle ne correspond. Pour créer ou corriger un modèle : l'assistant (« ➕ Créer un nouveau modèle » sur la grille, ou « ✏️ Modifier ce modèle avec cette facture » sur l'écran d'analyse).

Les factures **sans colonne Qté** dont les quantités sont dans une grille sous chaque article (`Taille: 5 5.5 6…` puis `Quantité: 2 2 1…`, ex. Encore) sont lues aussi : chaque quantité est associée à la taille au-dessus d'elle, une ligne par taille (les quantités 0 sont ignorées). Dans un modèle, la description peut réunir plusieurs colonnes : `Description = Produit + Couleur`.

Un modèle peut aussi désigner une colonne **`Taille (une par ligne)`** (une seule taille par article, jamais lue comme « taille / qté » : `10/12` reste une taille ; exclusive de `Tailles / Quantités`) et une colonne **`Couleur`**. La taille lue est prioritaire sur celle du nom et convertie en FR selon les réglages de tailles du modèle ; la couleur lue est prioritaire sur celle du nom, placée en fin de titre sans doublon (une autre couleur = un autre produit), écrite comme dans la liste `colors` si elle y figure, sinon acceptée telle quelle avec un avertissement. Cellule vide = comportement habituel (taille et couleur cherchées dans le nom).

**Tailles US → FR** : les tailles étrangères sont converties en tailles françaises dans le CSV (Option « Taille »), à l'aide de tableaux de correspondance modifiables dans **🏷️ Catalogue produits → 📏 Tableaux de tailles** (`config/size_conversions.json`, onglet Sheets « Tailles »). Chaque **famille de produits** désigne son tableau (champ « Tableau de tailles US → FR » de sa fiche : chaussures, pantalons W30 → 40, vêtements, casquettes 7 1/8 → 57…). Un **modèle fournisseur** indique le système de ses factures (`size_system` = US/UK, vide = déjà FR/EU) et un tableau par défaut (`size_chart`) quand le type n'est pas reconnu. Ce réglage du modèle est le seul : il est rappelé à l'étape 2 (« 📏 Tailles US converties… »), sans choix manuel ; en détection automatique, aucune conversion. Une taille écrite « US 9 » est toujours convertie ; S, M, L… jamais. Une taille absente du tableau reste inchangée avec une alerte. Les barèmes fournis sont des valeurs courantes, à vérifier pour vos marques.

## Règles du CSV (prompt « Shopify Product CSV »)
- **Rien n'est inventé** : sans prix public TTC sur la facture, le prix de vente reste **vide** (le calcul coût × coefficient × TVA n'est fait que si vous l'activez dans Catalogue produits → Prix et colonnes du CSV). SKU et code-barres sont recopiés **à l'identique** ; toutes les tailles d'un produit partagent le même SKU.
- **Titre** : `Marque Type - Nom - Couleur` (largeur pour les boards, `Dureté - Diamètre` pour les roues). Les mots-clés du type sont retirés du nom, sauf ceux précédés de `+` (noms de modèles : `+stan smith`, `+half cab`) ; les « Mots retirés des titres » (onglet « Réglages » du Sheet : `(EU)`, `ADULT`…) aussi. Les couleurs peuvent faire plusieurs mots (« Black Dirty Wash »).
- **Variantes** : taille (2M → M, S/M gardé, pointures codées M08 → 8), largeur de board au 1/8 de pouce (8.06 → 8, 8.375), dureté + diamètre. Handle et noms d'option répétés sur chaque ligne ; même SKU + même variante = quantités additionnées.
- **Status** `active`, inventaire suivi (`shopify`, `DENY`, `manual`), poids 0,5 kg (board 1 kg), pas de publication sur la boutique en ligne.
- **Tags** : `nouveautés` + collections de la famille de produits (sa fiche) + collections de la marque (écran « 🏷️ Marques ») ; seules les collections de « 🛍️ Collections Shopify » sont utilisées.
- **Contrôles** : total d'unités rapproché avec le total annoncé par la facture quand il y figure ; un produit sans Type bloque le téléchargement tant que vous ne l'avez pas confirmé.
- **Modèle fournisseur** : « Marque si absente de la désignation » (seulement si le fournisseur est la marque) et « Type si non reconnu » (ex. fournisseur de chaussures) ne servent que lorsque la désignation ne dit rien.

Limite : les PDF scannés (images sans texte) demandent un OCR préalable.

## Formats de factures par fournisseur
**Modèles par en-têtes** (recommandé) : pour chaque information (SKU / Référence, Description, Qté, PU HT (brut), PU Net, Total, Prix public TTC), on indique l'en-tête de colonne tel qu'il est écrit sur la facture, plus un *identifiant* facultatif. Dans Google Sheets, ils se trouvent dans l'onglet « Modèles de facture », colonnes « Identifiant » et « En-têtes », p. ex. `SKU / Référence = Numéro d'Article ; Qté = Quantité Totale ; PU Net = Prix Net`.

**Colonnes de fin de ligne** (méthode historique) : un format décrit les colonnes chiffrées de la fin d'une ligne article, **de gauche à droite** (jusqu'à 5 : Qté, PU HT (brut), PU Net, Total, Prix public TTC ; la Qté est obligatoire). Ces formats ne s'éditent plus dans l'interface : ceux déjà présents dans `supplier_formats.json` (entrées `columns`) restent lus.

**« 🚚 Fournisseurs »** (carte de l'accueil, ou bouton de la grille des modèles) : modèles par en-têtes, modifiez ou supprimez-en, puis **💾 Enregistrer**. Les modèles enregistrés forment la grille des modèles (dans l'ordre de la config) et alimentent la détection automatique.

**Logo** : champ facultatif `logo` de chaque format (colonne « Logo » de l'onglet « Modèles de facture ») = nom du fichier dans `assets/logos/` (.png, .jpg, .webp). Vide ou absent : le fichier nommé d'après le fournisseur (`Santa Cruz (Shiner)` → `santa-cruz-shiner.jpg`), sinon une pastille avec ses initiales. Les logos sont recadrés automatiquement au même format.

**Options avancées d'un modèle** (facultatives ; vide = lecture automatique) — colonnes de l'onglet « Modèles de facture » (en-têtes français : « Disposition des tailles », « Lignes ignorées »…, l'ancien nom anglais reste accepté), listes séparées par « ; » :
- `item_layout` : `stacked` quand chaque article tient sur plusieurs lignes (référence, puis tailles, puis quantités et prix : ex. Obey) ; vide = une ligne par article ;
- `size_layout` : disposition des tailles, `grid` (grille sous l'article, avec libellés « Taille: / Quantité: » ou sans : « XXS XS S M » puis les quantités alignées), `pairs` (« 40 / 1 » dans une colonne), `column` (une taille par ligne), `none` ;
- `sku_prefix` : libellé devant la référence dans la désignation (« Art.-Nr. ») ; `table` accepte aussi `SKU / Référence = Article + Couleur` (référence recollée par un tiret) et `Code-barres (EAN) = EAN` ;
- `decimal` : `,` ou `.` quand « 1,234 » est ambigu ;
- `ignore_lines` : textes des lignes du tableau à ignorer (mots entiers) ; `page_break_labels` : lignes de report de page (« À reporter ») qui ne ferment pas le tableau ;
- `total_label` / `units_label` : libellés du total HT et du total d'unités imprimés (contrôles avant enregistrement) ; `reference` : lignes, unités et total de la facture exemple.

**Versions d'un modèle** : quand un fournisseur change la présentation de ses factures, on ajoute une **nouvelle version** de son modèle au lieu de le remplacer ; l'ancienne reste utilisable pour ses anciennes factures.
- Création : « ✏️ Modifier ce modèle avec cette facture », puis à l'écran 6 « Nouvelle version vN » (choix par défaut) avec un libellé facultatif (« factures depuis mars 2026 »). « Corriger la version vN » remplace la version, pour une erreur de lecture. Avec « ➕ Créer un nouveau modèle », un nom déjà enregistré demande le même choix (jamais de remplacement en silence). Marque, type, tailles et logo sont repris de la version précédente.
- Utilisation : une seule carte par fournisseur sur l'accueil (« (2 versions) »). Sous son nom, « Version du modèle » : **Automatique** par défaut (la version qui lit le mieux la facture ; à égalité, la plus récente), ou une version précise. Une ligne indique la version qui a lu la facture ; si une version imposée lit moins bien qu'une autre, une alerte propose « 🔁 Utiliser la version vN » (sans bloquer). La détection automatique teste aussi toutes les versions.
- Archivage : « 🗂️ Archiver une version » la masque (accueil, sélecteur, détection) sans la supprimer ; pour la rétablir, « 🚚 Fournisseurs », colonne « Archivée » = non. La suppression définitive se fait dans le Google Sheet.
- Google Sheets : une ligne par version dans « Modèles de facture », même « Fournisseur », colonnes facultatives « Version » (vide = 1 ; la plus haute non archivée est la version actuelle), « Libellé de version », « Créée le » et « Archivée » (`oui`). Deux lignes avec le même nom et le même n° de version sont signalées et la seconde est ignorée.

Dans Google Sheets : onglet « Modèles de facture » (colonnes « Fournisseur », « Colonnes (ancien modèle) », « Notes ») ; la colonne est une liste séparée par des virgules, p. ex. `Qté, PU Net, Total` (variantes acceptées : `qty`, `quantité`, `pu ht`, `prix public`…).

## Navigation
L'accueil propose trois entrées, rangées par tâche :
- **🧾 Convertir une facture** : grille des modèles → assistant ou analyse → CSV. « ← Changer de modèle » ramène à la grille.
- **🚚 Fournisseurs** : modèles de facture (colonnes, identifiant, tailles, versions, archivage) et « ➕ Créer un modèle » (assistant).
- **🏷️ Catalogue produits** : menu à gauche, un écran par sujet, contrôlé à chaque saisie, avec en haut l'aide « ❓ Comment l'application lit une désignation » et « 🔎 Essayer une désignation ». **👕 Familles de produits** (une fiche par famille : mots qui la reconnaissent, mot du titre, variantes, Type Shopify, collections, tableau de tailles ; ordre de détection par ⬆️⬇️), **🏷️ Marques** (et leurs collections), **🛍️ Collections Shopify**, **📏 Tableaux de tailles**, **✂️ Mots du titre** (couleurs, mots supprimés), **💶 Prix et colonnes du CSV** (prix de vente de secours, 🧩 template Shopify : réglages de la session seulement). Le code interne d'une famille (`type_key`) est généré à sa création et ne change plus. Les fichiers `config/*.json` sont réécrits : pensez à les committer.

Les cartes Fournisseurs et Catalogue, et le menu du Catalogue, indiquent le nombre de points de configuration à compléter. Les alertes de l'analyse ont un bouton vers l'écran à corriger. Ces deux pages restent accessibles même si la configuration est invalide.

La **roue crantée ⚙️** (en haut à gauche) ouvre les **Préférences** : 🎨 mes préférences (thème, compte à venir, records du mini-jeu), puis **🔧 Système et dépannage**, bientôt réservé à la connexion :
- **📋 Santé de la configuration** : les points à compléter (Product Types manquants, collections vides, formats invalides, tableaux de tailles introuvables…), chacun avec « Corriger » vers le bon écran ;
- **📚 Base de données Google Sheet** : état de la connexion (ouvrir, recharger, réessayer), diagnostic pas à pas et journal d'exécution ;
- **🛠️ Outils avancés** : 🐞 mode debug (session seulement), vue et export du JSON brut.

Un fil d'Ariane et le bouton **🏠 Accueil** sont présents sur chaque page. Le modèle ouvert et le PDF déposé sont conservés quand on passe par une autre page (les corrections non téléchargées des tableaux, elles, sont réinitialisées).

## Stocker la configuration dans Google Sheets (optionnel)

Par défaut la config vit dans `config/*.json`. Pour la partager en équipe et l'éditer comme un tableur :

1. **Google Cloud** : créez un projet, activez l'**API Google Sheets**, créez un **compte de service** et téléchargez sa clé JSON.
2. **Google Sheets** : créez un Sheet vide et **partagez-le en Éditeur** avec l'e-mail `client_email` du compte de service.
3. **Secrets** : copiez `.streamlit/secrets.toml.example` en `.streamlit/secrets.toml` (ou collez-le dans *Secrets* sur Streamlit Cloud) et renseignez l'URL/ID du Sheet et la clé.
   Alternative sans Streamlit secrets : variables d'environnement `CONFIG_SHEET_ID` et `GOOGLE_SERVICE_ACCOUNT_JSON` (contenu du JSON).
4. Relancez l'app. Au premier démarrage, les **onglets sont créés et remplis automatiquement** depuis `config/*.json`.

Un onglet par objet manipulé ; **plusieurs valeurs dans une cellule : séparées par « ; »** (jamais une virgule : elle
apparaît dans des noms de collections et dans les tailles « 3,5 »). L'onglet **Guide** du Sheet détaille chaque onglet.

| Onglet | Colonnes | Rôle |
|---|---|---|
| Types de produits | Mot du titre, Code, Mots reconnus, Variantes, Tableau de tailles, Type Shopify, Collections | Un type par ligne, **dans l'ordre de détection** : mots reconnus, variantes (deck, wheel, apparel, cap, other), Type Shopify exact, collections |
| Marques | Marque, Collections, Cherchée dans les factures | Marques reconnues et leurs collections (« non » : marque fixée par un modèle seulement) |
| Collections | Collection | Liste fermée des collections Shopify (contrôle des deux onglets précédents) |
| Couleurs | Couleur | Couleurs reconnues |
| Réglages | Réglage, Valeur | Mots retirés des titres, Types à tailles numériques, Nos identifiants |
| Modèles de facture | Fournisseur, Colonnes (ancien modèle), Notes, Identifiant, En-têtes… (25 colonnes) | Un modèle par fournisseur et par version |
| Tailles | Tableau, Système, Taille d'origine, Taille FR | Tableaux de tailles US/UK → FR |
| Records du jeu | Pseudo, Score, Date | Records du mini-jeu (rempli par l'application) |

Vous pouvez éditer **dans le Sheet** (nouvelles lignes, suppression, modification ; l'ordre des colonnes est libre ; les en-têtes sont reconnus sans tenir compte des majuscules ni des accents, ne les renommez pas) **ou dans l'app** (🏷️ Catalogue produits, 🚚 Fournisseurs). L'app relit le Sheet toutes les ~30 s, ou immédiatement via **🔄 Recharger**.
`CONFIG_BACKEND=json` force le mode local. Si Google Sheets est configuré mais inaccessible, l'app affiche l'erreur et bascule sur les JSON locaux.

## Migrer le Google Sheet (ancien format → format actuel)

Avant décembre 2026, le Sheet comptait 13 onglets en anglais (`brands`, `product_types`, `type_mapping`, `collections_by_type`…).
L'application lit encore cet **ancien format** (détecté automatiquement) mais n'y enregistre plus la configuration (seuls les
records du jeu y sont encore écrits) : le diagnostic et la page Système le signalent. La migration se lance à la main :

1. **Déployez d'abord cette version** de l'application (Streamlit Cloud) : une version plus ancienne, face à un Sheet migré, recréerait les anciens onglets depuis `config/*.json`.
2. **Sauvegardez le Sheet** : Fichier → Créer une copie, **et** Fichier → Télécharger → Microsoft Excel (.xlsx).
3. **Simulation sur l'export** (rien n'est écrit, l'export n'est jamais modifié) : `.venv\Scripts\python.exe -m stockage.migration --xlsx "export.xlsx"`.
   Pour voir le résultat : ajoutez `--sortie "export-migre.xlsx" --appliquer` (crée une copie migrée).
4. **Simulation sur le vrai Sheet** : `.venv\Scripts\python.exe -m stockage.migration --sheet` (mêmes secrets que l'application).
5. **Migration** : `.venv\Scripts\python.exe -m stockage.migration --sheet --appliquer`. Les nouveaux onglets sont écrits puis relus
   et comparés aux données d'origine ; seulement alors, les anciens onglets (et LISEZ-MOI, « Copie de … ») sont renommés
   « ANCIEN · … » — **jamais supprimés** — et l'onglet Guide est écrit. Relancée, la commande ne fait rien.
6. **Vérification** : application → ⚙️ Préférences → Système → 📚 Base de données Google Sheet → 🔄 Recharger, puis ▶️ Lancer le diagnostic.
7. **Retour arrière** si besoin : `.venv\Scripts\python.exe -m stockage.migration --sheet --annuler` (simulation) puis avec `--appliquer` :
   les nouveaux onglets deviennent « REJETÉ · … », les anciens reprennent leur nom. Sinon : Fichier → Historique des versions.

Les onglets « ANCIEN · … » peuvent être supprimés à la main une fois tout vérifié (relisez d'abord « ANCIEN · copie supplier_formats » :
le rapport de migration indique les modèles qu'elle contient en plus).

## Dépannage de la connexion Google Sheets

Ouvrez **⚙️ Préférences → Système et dépannage → 📚 Base de données Google Sheet** (ou « 📚 Voir le diagnostic » sous l'alerte) puis **▶️ Lancer le diagnostic** : l'application teste chaque maillon dans l'ordre et désigne **le premier blocage** avec une piste de résolution.

| Étape testée | Panne typique détectée |
|---|---|
| Fichiers `secrets.toml` | fichier absent, mal nommé (`secrets.toml.txt`), **TOML invalide** (ligne/colonne indiquées) |
| Choix du backend / champs du compte de service | section manquante, `type` ≠ `service_account`, clé incomplète |
| Clé privée lisible | `private_key` corrompue ou `\n` mal collés (corrigés automatiquement si littéraux) |
| Réseau / horloge | pare-feu, proxy, VPN, horloge décalée |
| Jeton OAuth | clé révoquée ou supprimée, horloge |
| Accès au Sheet | **API Google Sheets non activée** (lien direct fourni), Sheet non partagé avec le compte de service, ID/URL faux, fichier `.xlsx` non converti |
| Format et onglets / en-têtes | Sheet à l'ancien format (à migrer), onglet manquant, colonne renommée, collection inconnue ou séparée par une virgule |
| Droit d'écriture (option) | Sheet partagé en « Lecteur » au lieu d'« Éditeur » |

L'onglet **Journal d'exécution** affiche tous les logs (niveau DEBUG compris, requêtes HTTP incluses). Ils sont aussi écrits dans la console et dans `logs/converter.log`. **Les secrets (clé privée, jetons) sont masqués automatiquement.** Les deux boutons « Télécharger » produisent un rapport/journal que vous pouvez partager sans risque. `LOG_LEVEL=INFO` réduit le bruit de la console.
Après correction, cliquez sur **🔁 Réessayer la connexion**.

## À compléter avant la première vraie utilisation
- `product_type_mapping.json` : seule la correspondance `wallet → Porte Feuille` est renseignée ; les autres
  sont vides (une alerte s'affiche tant qu'elles le sont). Ajoutez votre table officielle.
- `collections.json` : liste blanche vide. Le template CSV n'a pas de colonne « Collection » : les collections
  autorisées sont ajoutées dans `Tags`.
- `product_rules.json` : ajoutez vos marques / couleurs / types réels.

## Bonnes pratiques GitHub
- Branche `main` protégée, travail via branches `feature/...` + Pull Requests.
- Ne jamais committer de vraies factures (`*.pdf` est dans `.gitignore`) ; utiliser des PDF anonymisés pour les tests.
- Ajouter un workflow GitHub Actions lançant `pytest` à chaque push.
- Versionner les fichiers `config/*.json` : ce sont vos règles métier, elles doivent être relues en PR.
- Épingler les versions dans `requirements.txt` une fois le projet stabilisé.
