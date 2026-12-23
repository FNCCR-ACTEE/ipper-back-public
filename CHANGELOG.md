# Changelog

## Unreleased

### Référentiels géographiques : les tables fusionnées comme seule source (IS-2040)

- `REFERENTIEL_BACKEND` disparaît : les données de référence (RNB, adresses BAN,
  cadastre) sont lues **et** écrites dans les tables `referentiel_*` de la base
  principale, en SQL. Les appels HTTP à l'API référentiels et leurs réglages
  (`RNB_API_URL`, `RNB_API_TOKEN`, `RNB_API_TIMEOUT`) sont supprimés, avec les
  `502`/`504` qu'ils pouvaient produire : `503` (`ReferentielUnavailableError`)
  reste la seule réponse d'infrastructure, les sémantiques de données
  (400/404/422) sont inchangées.
- L'API simulée (`RNB_MOCK_ENABLED`, `RNB_MOCK_FIXTURES_PATH`) et le rattrapage de bascule
  (`python -m app.cli.referentiel_cutover`, et le runbook qui le décrivait) sont
  retirés : un environnement charge le jeu de données (versionné ou restauration
  d'un dump) et n'a plus de copie à synchroniser. `test-e2e-prepare` charge donc
  toujours le jeu de données versionné.
- L'applicateur des `data_diff` externes n'écrit plus qu'en SQL : un lot et ses
  marques de statut sont validés dans **une** transaction, et les requêtes
  partent une par une. `DATA_DIFF_EXTERNAL_TOKEN` et
  `DATA_DIFF_EXTERNAL_MAX_CONCURRENCY` disparaissent, et
  `DATA_DIFF_EXTERNAL_GET_CHUNK_SIZE` devient
  `DATA_DIFF_EXTERNAL_DELETE_CHUNK_SIZE` (son seul usage est le nombre de clés
  par `DELETE`).
- `23505` (violation d'unicité, donc un index unique que l'applicateur ne
  modélise pas) et `21000` (clés dupliquées dans une même instruction) ne sont
  plus traités comme des lignes fautives : la table s'arrête au lieu de marquer
  les événements de l'équipe data `skipped`.
- `/api/v1/health` ne publie plus de champ `backend`. Les deux sondes
  référentielles interrogent les tables : leurs titres, ceux qu'exploitent les
  dashboards, ne changent pas, leurs définitions nomment désormais la table lue,
  et leur ligne de log passe de `RNB API…` / `Adresse API…` à `RNB referentiel…`
  / `Adresse referentiel…` — à répercuter côté monitoring.
- Le réglage `ADRESSE_SYNC_CONCURRENCY` disparaît avec les requêtes HTTP qu'il
  bornait ; la synchronisation des adresses rapporte `missing_from_referentiel`
  au lieu des compteurs d'échec par lot.

## Sprint 31 — livraison finale (2026-12-08)

Cette livraison clôt le sprint 31. Elle s'ajoute à la livraison intermédiaire du
2026-11-27 (`rel/sprint-31-0`), documentée plus bas : les deux sections forment le
changelog complet du sprint.

### Consentement GRDF : preuve figée et PDF de preuve (IS-2075, IS-2074)

- Un consentement GRDF est désormais stocké avec un instantané JSON **gelé** de l'octroi dans
  `consentement_collecte.preuve` : organisme, identité du signataire recopiée de ProConnect,
  bloc titulaire (raison sociale, courriel, téléphone), PCE couverts avec leur code postal,
  période, périmètre de données, version du texte, cases cochées, horodatage, IP et user-agent.
  La preuve copie ces valeurs au lieu de les référencer : elle survit donc à toute modification
  ultérieure de l'utilisateur, de l'OP ou des PDL.
- Le bloc `titulaire` est requis pour un consentement GRDF (422 sans lui), et le périmètre de
  données est partagé entre la preuve et la déclaration ADICT.
- `GET /api/v1/consentements/collecte/{consentement_id}/grdf/preuve` télécharge la preuve en
  PDF, rendue à la demande depuis `preuve` et le texte de consentement versionné (`grdf-v1`,
  annexe 3 du contrat ADICT) ; aucun fichier n'est stocké. La liste des PCE déclarés à GRDF
  après la signature figure à part, avec leur date de déclaration.
- Le service de transmission de la preuve à GRDF (`transmettre_preuve`, qui estampille
  `preuve_transmise_at`) est ajouté mais pas encore appelé par une route ni par une tâche :
  seule la génération et le téléchargement sont branchés dans cette livraison.
- La preuve n'est jamais relue depuis les tables vivantes : un PDL supprimé ou un utilisateur
  renommé après la signature ne change pas le document produit.

### Consommations de gaz GRDF (IS-2053)

- Les flux GRDF publiés et informatifs sont agrégés en **mois calendaires complets**
  (`grdf_conso_mapping`), avec le service de synchronisation et ses tâches worker : rattrapage
  à l'activation d'un droit d'accès, données publiées mensuelles, données informatives
  quotidiennes et données publiées JJ.
- Chaque tentative est tracée dans `pdl_sync_state` (fournisseur `grdf`) : un refus définitif
  de GRDF est enregistré, une erreur transitoire est réessayée.
- Les endpoints `fetch-consommations` orientent les PDL gaz vers GRDF, et deux endpoints
  d'administration sont ajoutés : `POST /admin/grdf/sync-droits` et `POST /admin/grdf/backfill`.
- Les deux familles de données sont synchronisées ensemble pour les compteurs 1M/MM, afin que
  les balayages quotidien et mensuel ne s'écrasent plus mutuellement ; `upsert_from_api` prend
  l'acteur système (`Système (GRDF)`).
- Un consentement actif est désormais requis partout où un droit d'accès actif est lu.

### PDL d'éclairage public rattachés à une armoire (IS-2224)

- Nouvelle colonne `pdl.type_rattachement` (`sites_batiments` par défaut) et nouvelle table
  `armoire_eclairage` (nom et/ou adresse BAN, reliée par `pdl.armoire_id`) : un PDL d'éclairage
  public se rattache à une armoire au lieu d'un site ou d'un bâtiment.
- Création d'un PDL électricité rattaché à l'éclairage public, sans site ni distribution, avec
  une armoire facultative ; `POST /armoires` et `PATCH /armoires/{armoire_id}` créent et
  modifient une armoire, et `PUT /pdls/{pdl_id}/rattachement` bascule entre sites/bâtiments et
  éclairage public dans une seule transaction (distribution ou armoire perdue, consommations
  conservées).
- `GET /pdls/{pdl_id}/rattachement-summary` donne un aperçu en lecture seule de ce basculement
  (422 pour un PDL non électricité) ; la liste des PDL se filtre par `typeRattachement` et
  `estOrphelin` est toujours faux pour un PDL d'éclairage public.
- Le cycle de vie des armoires et les changements de rattachement sont audités, et les adresses
  d'armoire sont conservées par la synchronisation d'adresses, jamais élaguées.
- Outils MCP : `recapitulatif_rattachement_pdl`, `modifier_rattachement_pdl` (renommé depuis
  `replace_pdl_rattachement`), `creer_armoire` et `modifier_armoire`. Trois outils qui
  fuyaient sous leur nom de route anglais sont renommés (`notifier_admins_declaration_op`,
  `droit_acces_grdf_pdl`, `redeclarer_droit_acces_grdf_pdl`), et un test de garde impose que
  tout outil engendré depuis une route incluse soit renommé ou exclu.
- Un `409` sur un rattachement inchangé renvoie désormais un message français lisible.
- **API partenaire 1.1.0** (mise à jour compatible, annoncée dans le journal des versions du
  Swagger partenaire) : les champs `typeRattachement` et `armoire` (nom et adresse BAN)
  apparaissent sur les PDL, `GET /partner/v1/pdl` accepte un filtre `typeRattachement`, et
  `estOrphelin` vaut toujours `false` pour un compteur d'éclairage public.

### Équipe d'un organisme exposée à ses membres (IS-2200)

- `GET /organismes-publics/{op_id}/equipe`, lisible par tout utilisateur détenant un rôle sur
  l'organisme, renvoie prénom, nom et indicateur administrateur de chaque utilisateur actif
  détenant un rôle **direct** sur l'organisme, avec `total` et `adminCount`, sans pagination.
  Les rôles hérités d'un OP parent sont exclus, côté membres comme côté indicateur
  administrateur ; un utilisateur sans rôle sur l'organisme reçoit un 404, comme sur les autres
  routes portées par le chemin.
- Correction : `POST /users/propose-admin` répondait `409` pour un OP dont le seul
  administrateur était hérité, ce qui faisait échouer le bouton « Proposer un administrateur ».
  Trois routes ne comptent plus que les administrateurs **directs** (proposition, statut et
  notification des déclarations d'OP enfants) : `get_active_admins_by_op_id` prend un drapeau
  `direct_only`, laissé à faux par défaut, donc la bannière de consentement Enedis et le rappel
  d'expiration des clés partenaires sont inchangés. `isAdmin` du statut suit toujours les
  droits de l'utilisateur, héritage compris.

### Préférences d'affichage persistées sur le compte (IS-2156)

- `users.preferences` (`JSONB NOT NULL DEFAULT '{}'`) : un sac plat `{clé: booléen}` possédé par
  le front et jamais lu par le backend. Les comptes existants sont repris avec
  `tutoBienvenueVu=true`, de sorte que seuls les nouveaux utilisateurs voient le tutoriel de
  bienvenue.
- `PATCH /api/v1/auth/me/preferences` fait une fusion superficielle, en `lowerCamelCase`, avec
  des booléens stricts et 50 clés au maximum (422 au-delà, rien n'est écrit) ; les préférences
  sont exposées dans `UserResponse` (`GET /auth/me`, connexion et rafraîchissement, qui
  partagent désormais `build_user_response`). Le drapeau « tutoriel vu » n'est plus dans le
  `localStorage` : il suit l'utilisateur d'un navigateur à l'autre.

### Audit : connexions et traçabilité élargie (IS-2225, IS-2223, IS-2218)

- Chaque connexion réussie (ProConnect ou lien magique) écrit un événement `LOGIN` dans
  `audit_activity`, porté par l'utilisateur, avec la méthode, s'il s'agit de la première
  connexion du compte, les détails du client et l'OP principal. Un rafraîchissement de jeton
  n'écrit rien. Les connexions ne sont pas des actions : elles sont exclues de tous les
  compteurs des statistiques d'activité et des comptes dormants, et la liste des activités les
  masque sauf si `include_logins` ou `action=LOGIN` est demandé. Une migration de données
  reconstitue l'historique depuis les sessions encore en base, de façon idempotente.
- Les livraisons sont tracées (`CREATE` à la saisie, unitaire et en masse ; `UPDATE` au
  remplacement et au correctif), sous le PDL comme le `DELETE` existant, et rien n'est écrit
  quand aucune valeur ne change. Les droits d'équipe produisent un événement par rôle direct
  créé, promu, corrigé, supprimé ou appliqué par la synchronisation déclarative (les lignes
  héritées d'une cascade sont ignorées), et chaque import CSV produit un événement `IMPORT` par
  OP traité, groupé par l'identifiant de requête du téléversement.
- Les ressources liées à l'utilisateur restent dans l'audit HTTP : seul `/users` est exclu, de
  sorte que `/user-roles`, `/user-favorites` et `/user-view-filters` retrouvent un `request_id`
  corrélable.

### Erreurs 422 localisées par champ sur les sites et les bâtiments (IS-2073)

- Chaque erreur de validation des routes d'écriture nomme le champ fautif et la règle qui l'a
  refusé, pour qu'un client pointe la cellule éditée sans lire le message. Les deux formes
  portent un tableau `detail[]` d'entrées `{type, loc, msg, input}` : une erreur de schéma
  (énumération, `null` explicite, les deux types d'adresse) garde le corps Pydantic
  `{"detail": [...]}` et rapporte désormais le champ concerné ; une règle métier (SIREN ou
  adresse inconnue, surfaces, identifiant de bâtiment, référence de parcelle) garde l'enveloppe
  `{message, name, status_code}` lue par le front et gagne ce même `detail`, avec un code
  stable `value_error.<règle>`.

### Organisme exclu : email ProConnect dans l'erreur (IS-2155)

- La page « Votre organisme n'a pas encore accès à IPPER » affiche l'email de la personne qui
  vient de se connecter. Aucune session n'étant ouverte pour un organisme exclu, le front ne
  peut pas le lire depuis `/auth/me` : l'email est ajouté aux détails de l'erreur 403
  `OrganismeExcluError`, à côté de `siren`, `nom` et `logoutUrl`.

### MCP : consommations, livraisons et véhicules (IS-2086, IS-2087)

- `corriger_consommation_pdl` corrige un mois en un seul appel quel que soit l'état de la
  ligne (création, mise à jour, ou arbitrage avec un motif quand un `PATCH` laisserait un
  conflit).
- `saisir_consommations_pdl` et `saisir_livraisons` simulent puis confirment, avec un statut
  par élément et une écriture tout-ou-rien dans une transaction ; les doublons probables de
  livraison (même date et même quantité) sont ignorés sauf `creerDoublons=true`.
- La saisie de véhicules n'écrase plus les valeurs existantes, et la suppression en masse des
  données d'un PDL est protégée par une garde.

### Documentation API restreinte au VPN (IS-1808)

- `/api/docs` et `/api/openapi.json` passent derrière un routeur Traefik dédié, avec une
  priorité explicite (la règle `/api` est plus longue et l'emporterait sinon) et une
  `ipAllowlist` alimentée par `DOCS_IP_ALLOWLIST`, qui refuse tout le monde quand la variable
  n'est pas définie. Pas d'`ipStrategy` : Traefik est en bordure, un `X-Forwarded-For` forgé est
  ignoré. La documentation partenaire reste publique sur le routeur `/api`.

### Référentiels : jeu de données e2e versionné (IS-2040)

- Les tests e2e chargent désormais leur jeu de données de référence depuis un artefact
  versionné (`app/fixtures/referentiel/dataset.json`, `make referentiel-dataset-dev`), et non
  plus depuis l'API référentiels simulée : le backend `db` refuse de démarrer sur des tables
  vides, et les tests du front dépendent de clés précises.
- Les tests e2e tournent avec `REFERENTIEL_BACKEND=db` (`RNB_MOCK_ENABLED` est déprécié côté
  backend et sera retiré une fois la bascule terminée). Les environnements principaux, eux, sont
  sur `db` depuis le 2026-11-27 (voir la livraison intermédiaire ci-dessous).

### Dépendances

- `sentry-sdk` migre en 3.x, `fastapi[standard]` passe en 0.165.0, `sqlalchemy` en 2.1.9,
  `lxml` en 6.2.0, `pydantic-settings` en 2.16.3.
- `xhtml2pdf` et `jinja2` sont ajoutés pour la preuve de consentement GRDF ; `pypdf` est
  déclaré pour les tests.

### Outillage

- `chore(dump)` : les sauvegardes de dump ne conservent que les trois plus récentes.
- `worktree-remove` supprime aussi les images de la pile.
- `data_diff` est désactivé sur l'environnement `data-dev`.

### Base de données

- `users.preferences` (`JSONB NOT NULL DEFAULT '{}'`, reprise à `tutoBienvenueVu=true`).
- `consentement_collecte.preuve` (`JSONB`), instantané de l'octroi gelé à la signature.
- `pdl.type_rattachement` et `pdl.armoire_id`, nouvelle table `armoire_eclairage`.
- Migration de données des événements `LOGIN` (`2026_12_03_1200_is_2225_seed_login_audit`,
  idempotente).

## Sprint 31 — livraison intermédiaire (2026-11-27, `rel/sprint-31-0`)

Première livraison du sprint, déjà en production depuis le 2026-11-27. Les entrées
détaillées ci-dessous la documentent ; les changements qui n'ont pas leur propre section sont
listés à la fin.

### API partenaire : politique de versioning et garde-fou CI (IS-2183)

- Le Swagger partenaire (`/api/partner/docs`) affiche la version du contrat `1.0.0`
  (`PARTNER_API_VERSION`, indépendante de la version de l'API interne) et un paragraphe
  « Versionnement » : en v1, on ajoute (route, champ, paramètre optionnel, droit, valeur
  d'énumération), on ne supprime, ne renomme ni ne change un type ; toute rupture ouvre
  `/api/partner/v2/`, la v1 restant servie pendant une transition annoncée avec la v2. Un
  journal des versions clôt la description : c'est le canal d'annonce des partenaires.
- Les `operationId` de l'API partenaire dérivent désormais de la méthode et du chemin
  (`get_v1_sites_site_id`) et non du nom de la fonction Python.
- Le contrat OpenAPI de la v1 est versionné dans `docs/api/partner-openapi-v1.json`
  (`make partner-openapi`). Le hook prek `ipper-check-partner-openapi-sync` échoue quand il
  diverge du code ; le job CI `partner-api-contract` exige un bump de version dès que le
  contrat change et refuse toute rupture avec oasdiff (niveaux dans `.github/oasdiff/`).

### Référentiels géographiques : écriture SQL et rattrapage de bascule (IS-2040)

- `REFERENTIEL_BACKEND` pilote désormais aussi l'**écriture** : l'applicateur des `data_diff`
  externes (`adresse`, `rnb`, `parcelle`) écrit les tables `referentiel_*` de la base
  principale en SQL quand le backend vaut `db` (lecture d'état, `INSERT … ON CONFLICT DO
  UPDATE`, `DELETE … RETURNING`), et l'API référentiels quand il vaut `api` (le défaut). Le
  drapeau ne se divise pas : une seule valeur pour les deux chemins.
- En `db`, les lignes d'un lot et ses marques de statut sont validées dans **une seule
  transaction** : un échec rend tout le lot à `pending` et rien n'est appliqué à moitié. Le jeton
  d'écriture `DATA_DIFF_EXTERNAL_TOKEN` n'est plus requis sur ce backend (SQL ne s'authentifie
  pas).
- Les erreurs d'écriture sont désormais mappées sur les **SQLSTATE** en `db` : `23502`, `22001`,
  `22023`, `22P02`, `XX000` (et toute la classe « data exception » `22xxx`) isolent la ligne
  fautive (`skipped`), `42P01`/`42703`/`42501` arrêtent la table (configuration),
  `40001`/`40P01`/`57014`/`08xxx` sont réessayés, tout le reste est permanent. Deux effets
  visibles aussi en `api`, où le jeu de codes est unifié : `22P02` isole désormais la ligne
  au lieu d'arrêter la table, et une erreur permanente **non liée à une ligne** (bug de
  requête, réponse illisible) pendant l'isolation ligne à ligne arrête désormais la table au
  lieu de marquer les données de l'équipe data en `skipped`.
- Nouvel outil de bascule, en deux temps : `python -m app.cli.referentiel_cutover --watermark`,
  lancé juste avant le `pg_dump`, enregistre la borne de la future copie ; `--catch-up-from <id
  data_diff> [--dry-run]` remet ensuite en `pending` les diffs externes appliqués après elle, pour
  les rejouer sur l'autre copie — dans le sens du basculement comme dans le sens retour. La borne
  est la plus basse des diff encore en file, et non le plus grand id inséré : un diff réservé mais
  pas encore appliqué au moment du dump n'y figure pas. La commande refuse de tourner tant que
  l'applicateur est actif (`DATA_DIFF_EXTERNAL_ENABLED`) ou qu'un diff externe est encore
  `processing` (`--force` passe outre ; un `--dry-run`, qui n'écrit rien, n'est jamais refusé).
  La borne doit être relevée **une seule fois, juste avant le dump** : relancer `--watermark`
  plus tard la place au-dessus des diffs à rejouer, et le rattrapage ne rejoue alors rien.
  Le déroulé complet d'un basculement et d'un retour, gardes et `--force` compris, est dans
  `docs/referentiel-backend-cutover.md`.
- Robustesse de l'applicateur en `db` : les codes « pas maintenant » que l'entrée ci-dessus
  laissait permanents sont désormais réessayés — `57P01`/`57P02`/`57P03`/`57P05` (serveur qui
  s'arrête, crashe, redémarre ou ferme une connexion inactive), `25P03` (transaction inactive),
  `55P03` (verrou détenu ailleurs) et toute la classe `53xxx` (ressources épuisées) — de même
  que l'absence de connexion dans le pool. Un échec de la libération d'un lot ne remplace plus
  l'erreur d'écriture qui l'a provoqué (le worker réessaie, la reprise des baux expirés rend
  les lignes à la file), et une suppression dont la ligne a disparu entre-temps est un succès,
  comme le `204` de PostgREST. Un `INSERT` qui dépasserait la limite de 65535 paramètres liés
  est découpé au lieu d'être refusé côté client.
- Aucun changement de comportement par défaut dans le code : le backend `api` reste la valeur
  par défaut. Sur un environnement en `db` en revanche, l'applicateur écrit les tables
  fusionnées : `DATA_DIFF_EXTERNAL_ENABLED` peut y être activé. Les environnements principaux
  (production, préproduction, recette, intégration ADEME et staging) ont été basculés sur `db`
  le 2026-11-27, juste après cette livraison (#632) : les tables `referentiel_*` de la
  production sont donc écrites depuis ce jour-là.

### Référentiels géographiques : lecture SQL derrière `REFERENTIEL_BACKEND` (IS-2040)

- Nouveau réglage `REFERENTIEL_BACKEND` (`api` par défaut, `db`) : il choisit d'où viennent les
  données de référence (RNB, adresses BAN, cadastre) — l'API référentiels, ou les tables
  `referentiel_*` de la base principale. Il pilote la **lecture** et, dans la même version,
  l'écriture (voir l'entrée ci-dessus) : un environnement doit basculer de façon homogène,
  même valeur dans l'API et dans le worker.
- Le backend `db` répond aux mêmes contrats avec trois différences assumées, visibles seulement
  quand un environnement bascule : plus de troncature silencieuse à 100 lignes (la limite
  `RNBS_FOR_EMPRISE_LIMIT` de 1000 s'applique seule), `503` au lieu de `502`/`504` quand les
  données sont indisponibles, et un refus de démarrer si l'une des trois tables est illisible
  ou vide (une table `referentiel_parcelle` vide répondrait `422` à chaque création de site).
  Le basculement se fait donc en deux temps : charger le jeu de données, puis passer le
  drapeau — un conteneur démarré avant le chargement refuse de servir.
- Les lectures SQL sont isolées dans un `SAVEPOINT` : un échec référentiel (timeout, droits
  manquants) n'abandonne plus la transaction de l'appelant, qui reste utilisable pour les
  flux qui dégradent volontairement (avertissement d'import, suggestions à proximité).
- Les géométries sont sérialisées avec 15 décimales, comme PostgREST (`CAST(geom AS json)`) :
  la précision par défaut de `ST_AsGeoJSON` (9 décimales depuis PostGIS 3.0) ferait apparaître
  chaque position et chaque emprise comme modifiée lors d'un basculement.
- `/api/v1/health` expose le backend actif (`backend`) et, en `db`, interroge les tables
  (`vital=false` inchangé) : un basculement se vérifie conteneur par conteneur.
- L'import d'un OP supprime désormais ses PDL, bâtiments et sites **après** les lectures
  référentielles, et non avant : une lecture lente (timeout derrière un échange de jeu de
  données) ne tient plus les verrous d'écriture des lignes que l'import remplace. Le
  résultat de l'import est inchangé ; seuls l'ordre des instructions et l'ordre de prise
  des verrous dans sa transaction changent.
- `REFERENTIEL_QUERY_TIMEOUT_MS` (10 s) borne chaque requête référentielle SQL — le pendant de
  `RNB_API_TIMEOUT`, qui borne toujours les appels de l'API — et le budget de la session est
  restauré après chaque lecture. Une valeur négative est refusée.
- Aucun changement de comportement par défaut : le backend `api` reste la source tant que
  `REFERENTIEL_BACKEND` n'est pas basculé sur un environnement.

### Demandes d'accès : contact en prénom et nom (IS-2147)

- `demande_acces` stocke le prénom et le nom du contact référent dans deux colonnes
  (`contact_prenom`, `contact_nom`) ; les lignes existantes sont scindées au passage de la
  migration.
- `POST /api/v1/demandes-acces` accepte un `contactPrenom` facultatif (omis ou `null`) : un
  client qui envoie le nom complet dans `contactNom` (« Marie Dupont ») le voit scindé côté
  serveur, et un client qui envoie les deux champs garde la main sur le découpage. Un nom
  complet d'un seul mot laisse le prénom vide, comme la reprise des lignes existantes. Un
  `contactNom` vide et un `contactPrenom` envoyé vide restent refusés en 422, de même qu'un
  prénom ou un nom commençant par un déclencheur de formule (`=`, `+`, `-`, `@`), comme
  partout ailleurs dans l'API.

### Également publié dans cette livraison

- **API partenaire** : clés d'API pour les collectivités et clés internes gérées par les
  super-administrateurs, avec les routes de données partenaires (IS-2123).
- **Audit** : purge quotidienne des journaux HTTP et SQL et des fenêtres de limitation de débit
  depuis le worker (IS-2115).
- **PDL gaz** : données techniques et contractuelles GRDF dans `verify-distributor` et la
  synchronisation mensuelle (IS-2052).
- **Authentification** : blocage à la connexion des organismes de la liste d'exclusion
  (IS-2154) ; vérification de SIREN en lot pour les organismes publics (IS-2142).
- **Droits** : purge des favoris après la perte des lignes de rôle lors d'un changement de
  périmètre (IS-2158) ; refus des déclarations d'OP enfants qui créent un cycle dans la
  hiérarchie (IS-2159) ; déclaration réservée aux administrateurs d'OP et IPPER (IS-2168), et
  collectivités adhérentes ouvertes aux rôles directs à la confirmation du périmètre.
- **Bâtiments** : usage « commerce » et libellé de l'usage sanitaire précisé (IS-2101).
- **Maintenance** : sortie de toutes les exceptions de `app/models/error.py` vers
  `app/exceptions` (IS-1217) ; revue de code Claude automatique sur les pull requests.

## Publié avant le sprint 31

Ces entrées documentent du contenu déjà en production avant le sprint 31 ; elles sont
conservées ici pour mémoire.

### Dépendances : python-jose → PyJWT (IS-1228)

- `python-jose` (plus maintenue, entraînait `ecdsa` — CVE-2024-23342 non corrigée —, `rsa` et
  `pyasn1`) est remplacée par `pyjwt[crypto]` pour les jetons d'accès, les liens magiques et la
  vérification ProConnect (`id_token`, `userinfo`). `authlib` (déjà présente via FastMCP) est
  déclarée pour le calcul du demi-hash OIDC : le claim `at_hash` de l'`id_token` est désormais
  vérifié explicitement (`_verify_at_hash`), seulement s'il est présent, comme avant.
- La signature du JWT `userinfo` est vérifiée avec la clé désignée par son propre en-tête `kid`,
  et non plus par celui de l'`id_token`. Un `id_token` ou `userinfo` mal formé renvoie l'erreur
  métier 401 / 500 correspondante au lieu d'une 500 brute.
- Secret JWT de l'environnement e2e régénéré (64 octets) : PyJWT avertit sur les clés HMAC de
  moins de 32 octets.

### Serveur MCP interne (IS-2039)

- Nouveau serveur MCP sur `/api/mcp` (FastMCP), réservé à l'équipe IPPER, activé par `MCP_ENABLED`.
  Il agit au nom de l'utilisateur : une **clé MCP personnelle** (`POST /api/v1/mcp-keys`, rôle
  global requis ; liste et révocation) identifie un compte, et chaque outil applique ses rôles
  via les `authorize()` existants. Documentation : `docs/mcp.md`.
- Outils de lecture (compte, organismes, comptes utilisateurs, sites, statistiques, déclarations et
  demandes) et d'écriture (création de site comme le formulaire — géocodage IGN, RNB et
  regroupement des bâtiments —, modification partielle d'un site ou d'un bâtiment, suppression
  d'un site avec son nom exact en garde-fou, activation de compte, traitement des demandes et
  déclarations),
  ressources de référence (`ipper://…`) et prompts guidés.
- `MCP_WRITE_MODE` (`disabled` par défaut, `confirm` = confirmation de l'utilisateur par élicitation
  MCP avant chaque écriture, `enabled`).
- Journal `audit_mcp_call` (qui, quel outil, quels arguments, issue, durée) ; `audit_activity.source`
  (`ui`, `mcp`, `partner`, `system`) et `user_name` suffixé « (via MCP) » pour les actions passées
  par le modèle.
- `GET /api/v1/users` : filtres `search` (nom, prénom, email, chaque mot doit correspondre) et
  `apiEntrepriseStatut` ; `GET /api/v1/audits/activities*` renvoie `source`.
- Outils PDL et consommations : consentement Enedis d'un OP et état de la collecte d'un PDL
  (`consentement_organisme`, `statut_collecte_pdl`, avec le drapeau « collecte simulée » des
  environnements mockés), recherche, détail, vérification, création, modification et suppression de
  PDL avec leur répartition, relance et suivi de la récupération Enedis, consommations d'un site
  proratisées.
- `lastDataUpdate` des PDL (`GET /pdls`, `GET /pdls/{id}`, `PATCH`) est désormais un instant UTC
  (`2026-08-01T00:00:00Z` au lieu de `2026-08-01T00:00:00`) : un horodatage sans fuseau n'est pas un
  `date-time` RFC 3339 valide et les clients MCP stricts rejetaient la réponse.

### Breaking changes (IS-870, cleanup des violations des hooks)

- **Enums en snake_case** (`StrEnum`, membre = valeur) : `typeOp` (`commune`, `epci_sfp`, …), `usagePrincipal` (`administratif`, `ecole`, …), `mandatStatus` (`not_applicable`, `pending`, `terminated`, `not_requested`), `unit` / `unite` (`kwh`, `litre`, `m3`, `kg`, `stere`). Les stats partenaires exposent les nouvelles valeurs `type_op`.
- **Routeur PDL** : `/api/v1/pdl` devient `/api/v1/pdls` (liste, création, détail, `verify-distributor`, `check-identifier`). L'API partenaire `/partner/pdl` ne change pas.
- **Booléens préfixés** : `verifie` → `estVerifie` (sites, stats, propriété des tuiles carto, clés `oldValues`/`newValues` de l'historique), `active` / `pending` → `isActive` / `isPending` (utilisateurs, `/auth/me`, filtre `?isPending=`), `occupationTotale` / `chauffeRefroidi` → `estOccupationTotale` / `estChauffeRefroidi` (bâtiments), `communicant` → `estCommunicant` (PDL). Claims JWT `is_active` / `is_pending`.
- **Export Excel des sites** : la colonne Typologie émet le libellé (« Administratif et bureaux ») et non plus le code.
- **Contrat `data_diff`** (équipe data) : `est_verifie`, `est_occupation_totale`, `est_chauffe_refroidi`, `est_communicant`, valeurs `mandat_status` et `usage_principal` en snake_case.

### Base de données

- `pdl_sync_state.last_window_debut_date` / `last_window_fin_date`.
- Un seul index GiST canonique `idx_{table}_{colonne}` par colonne géométrique (`adresse.position` et `pdl.position` indexés sur toutes les bases).
- Labels PostgreSQL `typeopenum` et `mandate_type_enum` en snake_case ; valeurs `usage_principal` et `unit` normalisées ; colonnes booléennes `est_` / `is_`.

### Outillage

- Les hooks de conventions IPPER bloquent désormais la CI (`CUSTOM_HOOKS_WARN_ONLY` reste une échappatoire locale).
- GUIDELINES.md aligné sur les hooks (PUT/PATCH, sous-collections, verbes métier, suffixes de schémas, politique enums, fichiers services, index spatiaux).
