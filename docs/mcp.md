# Serveur MCP interne (`/api/mcp`)

Le backend expose un serveur [MCP](https://modelcontextprotocol.io) réservé à l'équipe IPPER
(produit, CSM, data). Branché dans un assistant IA (Claude Code, Claude Desktop), il permet
d'interroger et d'alimenter IPPER en langage naturel : statistiques, recherche d'organismes,
de sites et de comptes, traitement des demandes, création de sites.

Le serveur agit **au nom de l'utilisateur** : une clé personnelle identifie un compte IPPER, et
chaque outil passe par les mêmes services, les mêmes permissions (`authorize()`) et le même
historique que l'interface. Dans l'historique d'un site, une action faite par le modèle apparaît
sous « Prénom Nom (via MCP) » (`audit_activity.source = mcp`).

## Prérequis et accès

- `MCP_ENABLED=true` sur l'environnement (variable SOPS ; `false` par défaut).
- Un compte IPPER **actif** détenant un rôle global (`ipper_admin` ou `ipper_editor`). Sans rôle
  global, la clé est refusée (401) : le serveur est réservé aux comptes internes.
- Une **clé MCP personnelle**, créée par l'utilisateur lui-même :

```bash
# JWT IPPER de l'utilisateur (ex. depuis l'onglet réseau du front)
curl -X POST https://<backend>/api/v1/mcp-keys \
  -H "Authorization: Bearer <jwt>" -H "Content-Type: application/json" \
  -d '{"name": "Claude Code — MacBook"}'
# → la clé complète est renvoyée UNE SEULE FOIS : ipper_mcp_<env>_<id>_<secret>
```

| Route | Rôle |
| --- | --- |
| `POST /api/v1/mcp-keys` | créer une clé pour soi (rôle global requis) ; `expiresAt` optionnel |
| `GET /api/v1/mcp-keys` | lister ses clés ; `?allUsers=true` liste toutes les clés (`ipper_admin`) |
| `POST /api/v1/mcp-keys/{id}/revoke` | révoquer sa clé ; `ipper_admin` peut révoquer n'importe quelle clé |

Le préfixe `ipper_mcp_<environnement>` (ex. `ipper_mcp_ademe-recette_a1b2c3d4_…`) identifie
l'environnement émetteur d'un coup d'œil. Une clé cesse de fonctionner si elle est révoquée ou
expirée, mais aussi dès que son compte est désactivé, repassé en attente ou perd son rôle global.

## Branchement

Le serveur répond sous `/api/mcp` : sur les environnements déployés, seul le préfixe `/api` est
routé vers le backend (Traefik pour develop, staging et les review apps, ingress Kubernetes côté
ADEME), le reste du domaine sert le front.

**Claude Code** :

```bash
claude mcp add --transport http ipper https://<backend>/api/mcp \
  --header "Authorization: Bearer ipper_mcp_<env>_…"
```

**Claude Desktop** : Réglages → Connecteurs → ajouter un connecteur distant avec l'URL
`https://<backend>/api/mcp` et l'en-tête `Authorization: Bearer <clé>`. Les connecteurs sont appelés
depuis l'infrastructure d'Anthropic : l'URL doit être publique (pas de `localhost`).

Premier appel conseillé : l'outil `mon_compte`, qui renvoie le compte et les rôles au nom desquels
le serveur agit.

## Outils

Chaque outil est une route de la « boîte à outils » (`app/mcp/toolbox.py`), une application
FastAPI interne jamais montée sur le réseau, convertie en outils MCP par
`FastMCP.from_fastapi`. La liste à jour, avec les descriptions, est servie par la ressource
`ipper://outils`.

| Outil | Nature | Description |
| --- | --- | --- |
| `ping`, `mon_compte` | lecture | connexion, compte et rôles de la clé |
| `rechercher_organisme`, `detail_organisme` | lecture | organismes publics (nom, SIREN) |
| `rechercher_utilisateur`, `detail_utilisateur` | lecture | comptes (nom, email, `isPending`, `apiEntrepriseStatut`, organisme) |
| `activer_utilisateur` | écriture | activation d'un compte en attente |
| `rechercher_site`, `detail_site` | lecture | sites d'un organisme : liste complète triée par nom sans `q`, recherche par nom, adresse ou numéro de PDL avec `q` |
| `localiser_parcelles`, `preparer_site` | lecture | étapes 1 et 2 de la création d'un site (voir ci-dessous) |
| `creer_site` | écriture | étape 3 : création du site et de ses bâtiments |
| `modifier_site`, `modifier_batiment` | écriture | modification partielle d'un site (nom, usage, adresse, parcelles) ou d'un bâtiment (nom, usage, année, surfaces, SIREN, adresse) ; pas de reconfiguration des bâtiments depuis le MCP |
| `supprimer_site` | écriture | suppression définitive d'un site et de ses bâtiments ; les PDL sont dissociés sauf ceux listés dans `supprimerPdlIds` ; le nom exact du site est exigé en garde-fou |
| `consentement_organisme`, `statut_collecte_pdl` | lecture | consentement Enedis d'un OP et état de la collecte des consommations (voir ci-dessous) |
| `rechercher_pdl`, `detail_pdl`, `verifier_identifiant_pdl`, `verifier_pdl_distributeur` | lecture | points de livraison d'un OP ou d'un site ; validation locale d'un identifiant ; données techniques du distributeur (Enedis) |
| `facteurs_conversion_energie` | lecture | référentiel des facteurs de conversion en kWh d'énergie finale (annexe I de l'arrêté du 10 avril 2020), la table qui produit les `quantiteKwh` des consommations et livraisons |
| `recapitulatif_suppression_pdl` | lecture | aperçu de ce qu'une suppression détacherait et supprimerait, à présenter avant de demander l'accord |
| `creer_pdl`, `modifier_pdl`, `supprimer_pdl` | écriture | création d'un PDL avec sa répartition entre sites ou bâtiments ; modification (contrat, répartition…) ; suppression avec l'identifiant exact du PDL en garde-fou |
| `recuperer_consommations_pdl`, `statut_recuperation_consommations_pdl` | écriture / lecture | relance de la récupération Enedis sur une période (tâche asynchrone, `jobId`) et suivi du job |
| `totaux_annuels_site` | lecture | total annuel d'un site toutes énergies en kWh d'énergie finale et ajusté au climat, détail par énergie, indicateur `complet` |
| `consommations_site` | lecture | consommations et livraisons mensuelles et annuelles des PDL d'un site, proratisées par taux d'affectation, avec leur équivalent `quantiteKwh` en énergie finale et sa version ajustée au climat `quantiteKwhAjustee` |
| `consommations_pdl`, `consommations_pdl_annuelles`, `detail_consommation_pdl` | lecture | consommations mensuelles brutes d'un PDL réseau avec leur `statut` (`api`, `manuelle`, `conflit`, `correction_manuelle`), totaux annuels avec mois manquants et en conflit, une ligne par identifiant |
| `saisir_consommation_pdl`, `modifier_consommation_pdl`, `arbitrer_consommation_pdl`, `supprimer_consommation_pdl` | écriture | saisie manuelle d'un mois (409 si déjà couvert), modification d'une ligne, arbitrage d'un conflit manuel / télérelevé (voie de correction d'un mois télérelevé), suppression d'une ligne manuelle |
| `livraisons_pdl`, `livraisons_pdl_annuelles`, `detail_livraison` | lecture | livraisons d'un PDL hors réseau, totaux annuels, une livraison par identifiant |
| `saisir_livraison`, `modifier_livraison`, `supprimer_livraison` | écriture | enregistrement d'une livraison (unité par défaut : celle du PDL), modification, suppression |
| `consommations_eau`, `consommations_eau_site` | lecture | historique annuel d'un compteur d'eau (une entrée par année, de la première saisie à l'année en cours, `volume` null quand l'année n'a pas de valeur, ce qui n'est pas une consommation nulle) et part d'eau d'un site, proratisée par taux d'affectation |
| `saisir_consommations_eau` | écriture | saisie de plusieurs années d'un compteur d'eau en deux temps (simulation puis confirmation) : les années à créer sont enregistrées en une transaction, une année déjà saisie est ignorée (la corriger avec `modifier_consommation_eau`) et une année en double ou postérieure à l'année en cours refuse l'ensemble |
| `modifier_consommation_eau`, `supprimer_consommations_eau` | écriture | correction du volume d'une année par identifiant, enregistrée immédiatement ; suppression de plusieurs années en une action |
| `recapitulatif_suppression_consommations_pdl` | lecture | aperçu de la suppression des données d'un PDL : consommations saisies à la main (mois télérelevés conservés), livraisons ou années d'un compteur d'eau, période et total |
| `supprimer_consommations_pdl` | écriture | suppression de toutes les consommations saisies à la main d'un PDL réseau, de toutes les livraisons d'un PDL hors réseau ou de toutes les années d'un compteur d'eau, le PDL étant conservé ; identifiant exact du PDL en garde-fou, renvoie le récapitulatif |
| `consommations_eclairage_public`, `detail_consommation_eclairage_public` | lecture | consommations annuelles d'éclairage public d'un OP |
| `saisir_consommation_eclairage_public`, `modifier_consommation_eclairage_public`, `supprimer_consommation_eclairage_public` | écriture | saisie d'une année (remplace la ligne existante de la même année : annotée destructrice), modification, suppression |
| `consommations_vehicules`, `detail_consommation_vehicules` | lecture | consommations annuelles de la flotte de véhicules d'un OP, par énergie |
| `saisir_consommation_vehicules` | écriture | saisie d'une ou plusieurs énergies d'une année : crée l'année si elle n'existe pas (énergies non fournies à 0), sinon n'écrit que les énergies fournies ; jamais de remise à zéro d'une énergie non citée (outil dédié, `app/mcp/routes/consommation_vehicule.py`) |
| `modifier_consommation_vehicules`, `supprimer_consommation_vehicules` | écriture | modification des énergies fournies d'une année existante par identifiant, suppression |
| `statistiques_globales`, `statistiques_activite`, `statistiques_par_organisme`, `statistiques_organisme`, `indicateurs_organisme` | lecture | mêmes services que l'API partenaire `/stats/*` et que les KPI de l'accueil |
| `statut_declaration_op`, `lister_verifications_perimetre`, `detail_verification_perimetre` | lecture | déclarations d'OP enfant |
| `declarer_op_enfant`, `verifier_perimetre` | écriture | déclarations d'OP enfant |
| `lister_demandes_acces`, `lister_demandes_creation_op` | lecture | demandes en attente |
| `accepter_demande_acces`, `refuser_demande_acces`, `accepter_demande_creation_op`, `refuser_demande_creation_op` | écriture | traitement des demandes |

Les outils de déclarations, de demandes, de PDL, de consommations (par site, par PDL, véhicules,
éclairage public) et de livraisons sont les routeurs existants de l'API, inclus tels quels (mêmes
permissions et comportements) ; leurs noms d'outils
sont définis dans `MCP_TOOL_NAMES` et leur description vue par le modèle dans
`MCP_TOOL_DESCRIPTIONS` (`app/mcp/server.py`) : la description OpenAPI de l'API s'adresse aux
développeurs du front, celle du MCP dit au modèle quand appeler l'outil et quoi vérifier avant.
Les routes de ces routeurs qui n'ont pas de sens pour le modèle sont écartées dans
`MCP_EXCLUDED_ROUTES` : remplacements complets (PUT) d'une consommation ou d'une livraison,
suppressions en masse par PDL (remplacées par `supprimer_consommations_pdl`), POST véhicules
(remise à zéro des énergies absentes, remplacé par `saisir_consommation_vehicules`), saisie
groupée des années d'un compteur d'eau (remplacée par `saisir_consommations_eau`), vues par site
déjà couvertes par `consommations_site` (`consommations_eau_site` reste exposée : les vues
d'énergie n'incluent jamais l'eau).

### PDL et consommations, comme l'interface

Le rattachement d'un PDL et la lecture des consommations suivent le cycle de l'application, sans
outil de collecte :

1. `consentement_organisme(opId)` : l'OP a-t-il un consentement Enedis actif (qui, quand), combien
   de PDL électricité éligibles, combien dont l'historique n'est pas encore récupéré. La réponse
   porte deux drapeaux d'environnement : `collecteEnedisActive` (interrupteur global
   `ENEDIS_SGE_SYNC_ENABLED`) et `collecteSimulee` (`ENEDIS_SGE_MOCK_ENABLED` : les consommations
   et les données du distributeur sont fictives, le modèle doit le dire).
2. `verifier_identifiant_pdl` (format, unicité) puis `verifier_pdl_distributeur` (données
   techniques Enedis, partielles sans consentement), puis `creer_pdl` avec sa `distribution`
   (sites ou bâtiments, pourcentages, total 100 %). Sur un OP consenti, la création déclenche la
   vérification du distributeur puis le rapatriement complet de l'historique par le worker.
3. `statut_collecte_pdl(pdlId)` : synthèse `etat` (`non_applicable`, `sans_consentement`,
   `verification_distributeur_en_attente`, `en_echec`, `historique_en_attente`, `a_jour`,
   `jamais_tentee`) et détail de la ligne `pdl_sync_state` (dernière tentative, dernier succès,
   erreur et code SGE, fenêtre, date de la dernière consommation).
4. `consommations_site(siteId, annee?)` : vues mensuelles et annuelles de chaque PDL du site,
   proratisées par le taux d'affectation.

L'octroi ou la révocation du consentement restent dans l'interface. La récupération manuelle
(`recuperer_consommations_pdl`) sert quand `statut_collecte_pdl` signale un échec ou un historique
incomplet : juste après `creer_pdl`, la collecte démarre seule.

### Création d'un site, comme le formulaire

Le modèle ne manipule jamais de géométrie, ni en entrée ni en sortie : il ne passe que des
références de parcelles et des identifiants RNB, et les réponses des outils de sites et de bâtiments
omettent les emprises (`SiteSimpleWithBatimentsResponse`, `BatimentSimpleResponse`).

1. `localiser_parcelles(q, citycode)` : géocodage IGN Géoplateforme (adresse ou lieu) puis
   parcelles cadastrales autour de chaque candidat (IDU + distance). Une adresse à numéro de voie
   fournit aussi sa clé BAN.
2. `preparer_site(opId, parcelles)` : emprise du site (union des parcelles, données référentielles),
   bâtiments RNB dont au moins 25 % de l'emprise est sur les parcelles (règle de la carte),
   adresses BAN, et **regroupement des RNB contigus** en bâtiments (arête commune ≥ 4 m, port en
   shapely/Lambert 93 de `regroup-buildings.service.ts` du front, `app/services/site_preparation.py`).
3. `creer_site(opId, nom, usagePrincipal, adressePrincipale, parcelles, batiments[rnbIds…])` :
   l'emprise de chaque bâtiment est l'union de ses RNB, puis `site_service.create_site_with_batiments`
   applique les validations, les champs calculés et l'historique habituels.

## Mode d'écriture (`MCP_WRITE_MODE`)

| Valeur | Effet |
| --- | --- |
| `disabled` (défaut) | les outils d'écriture ne sont pas exposés et sont refusés |
| `confirm` | chaque appel d'écriture demande une confirmation à l'utilisateur, via une élicitation MCP (formulaire affiché par le client) avant d'être appliqué |
| `enabled` | les écritures s'appliquent directement |

La confirmation repose sur le protocole MCP **2026-07-28** (élicitation sans session, compatible
multi-workers). Un client plus ancien garde tous les outils de lecture ; en mode `confirm`, ses
écritures sont refusées avec un message l'invitant à se mettre à jour. L'état de la confirmation
entre deux tours est scellé avec une clé dérivée de `SECRET_KEY`, partagée par tous les workers.

Valeurs conseillées : `enabled` en local / develop / recette, `confirm` en préproduction et
production.

## Connexion OAuth des assistants (`MCP_OAUTH_ENABLED`)

Les clients MCP interactifs (Claude Code, Claude, Le Chat…) peuvent se connecter sans clé : le
serveur MCP est aussi un serveur d'autorisation OAuth 2.1 (`/api/mcp/authorize`, `/token`,
`/register`, métadonnées `/.well-known/oauth-authorization-server/api/mcp`) adossé au fournisseur
d'identité de l'environnement (`OIDC_*`, [fournisseur-identite.md](fournisseur-identite.md)) :
ProConnect sur les environnements déployés, le Keycloak du compose en local.
L'utilisateur déclare l'URL du connecteur (`<origine>/api/mcp`, renvoyée par `GET /api/v1/config`
dans `mcpUrl`) dans son assistant, accepte la page de consentement IPPER, se connecte chez
le fournisseur d'identité, et les outils agissent au nom du compte IPPER portant cet email. Un email sans compte
IPPER ou un compte inactif est refusé et renvoyé sur la page de connexion du front.

La config renvoie aussi `mcpConnectorName`, le nom proposé dans la commande Claude Code de l'onglet
« Assistants IA » : `ipper-<environnement>-oauth` (`ipper-review-oauth`…), `ipper-oauth` en
production. Le suffixe évite la collision avec les connecteurs à clé déclarés par l'équipe.

Le fournisseur réutilise la session de son navigateur sans rien demander (12 h chez ProConnect) :
pour connecter un assistant avec un autre compte, se déconnecter d'IPPER d'abord.

- **Scopes** : le serveur offre `lecture` et, quand `MCP_WRITE_MODE` n'est pas `disabled`,
  `ecriture`. Ils décrivent ce que l'assistant peut *tenter* au nom du compte, jamais les droits du
  compte (les rôles s'appliquent par organisme à chaque appel). Un client qui ne demande rien reçoit
  tout ce qui est offert ; un outil d'écriture est refusé à un token sans `ecriture`.
- **Autorisations** (`user_mcp_authorization`) : une ligne par utilisateur et client OAuth, écrite à
  l'émission des tokens, vérifiée à chaque appel et à chaque rafraîchissement. `GET
  /api/v1/mcp-oauth/authorizations` liste les siennes (`allUsers=true` pour `ipper_admin`), `POST
  /api/v1/mcp-oauth/authorizations/{id}/revoke` coupe l'accès de l'assistant immédiatement et
  s'inscrit dans `audit_activity`. Une nouvelle autorisation du même client lève la révocation sans
  réhabiliter les tokens émis avant elle (`reauthorized_at`).
- **Clients** : l'inscription dynamique n'accepte que les URI de retour des assistants connus
  (`localhost`/`127.0.0.1` pour Claude Code, `claude.ai`, `chatgpt.com`, `callback.mistral.ai`),
  liste `ALLOWED_CLIENT_REDIRECT_URIS` dans `app/mcp/oauth.py`.
- **Stockage** (`mcp_oauth_kv`) : l'état du serveur d'autorisation (clients enregistrés
  dynamiquement, transactions en cours, codes, correspondance entre les tokens émis et les tokens
  du fournisseur, refresh tokens, CSRF du consentement) est en base, chiffré Fernet avec une clé dérivée
  de `SECRET_KEY` (`app/mcp/oauth_store.py`). Les assistants restent connectés à travers les
  redéploiements et plusieurs réplicas de l'API partagent le même état. Les entrées expirées sont
  ignorées puis purgées au premier usage du store par un processus. Une rotation de `SECRET_KEY`
  rend les entrées illisibles : les assistants se reconnectent, rien ne casse. La table est hors
  `audit_sql_log` (ses clés sont des codes et des identifiants de tokens) : la trace de ce que
  font les assistants reste `user_mcp_authorization` et `audit_mcp_call`. Pour vérifier le
  stockage sur un environnement : `POST /api/mcp/register` (URI de retour
  `http://localhost:<port>/callback`), puis `GET /api/mcp/authorize?client_id=…` après un
  redémarrage de l'API doit rediriger vers `/consent`, pas répondre `invalid_client`.
- **Déploiement** : `<origine>/api/mcp/auth/callback` doit être déclarée comme URL de retour du
  client IPPER chez le fournisseur de l'environnement ; le `/.well-known/oauth-*` doit être routé vers l'API.
- **Environnements** : activé sur develop, staging, les review apps et les quatre
  environnements ADEME ; désactivé par défaut en local et en e2e (la découverte du fournisseur est lue au démarrage).
  Côté ADEME, le connecteur ne fonctionne qu'une fois l'ingress routant `/.well-known/oauth-*` vers le
  back.

## Ressources et prompts

- Ressources (à attacher à la conversation, `@` dans Claude Code) : `ipper://glossaire`
  (vocabulaire et définition des indicateurs), `ipper://referentiels/usages`,
  `ipper://referentiels/types-op`, `ipper://roles` (matrice des permissions), `ipper://outils`.
- Prompts (scénarios guidés) : `creer-site` (organisme, lieu), `bilan-op` (organisme),
  `comptes-en-attente` (type_compte : tous / public / prive), `activite-semaine`.

## Journal et audit

- `audit_mcp_call` : une ligne par appel d'outil (utilisateur, clé ou client OAuth, outil,
  arguments tronqués à 10 Ko, statut `success` / `error` / `confirmation_requested`, durée, version
  de protocole, `request_id`).
- `audit_activity` : les actions métier faites pendant l'appel portent `source = mcp`,
  `user_name = "Prénom Nom (via MCP)"` et le même `request_id` que la ligne d'`audit_mcp_call`.
- `user_mcp_key.last_used_at`, `user_mcp_authorization.last_used_at` : dernière utilisation de la
  clé ou de l'autorisation OAuth (rafraîchi au plus une fois par minute).
- Pas de journal HTTP pour `/api/mcp` : le chemin est exclu d'`audit_http_log` (`AUDIT_EXCLUDED_PATHS`), car les requêtes de protocole (`initialize`, `tools/list`…) n'ont pas d'intérêt métier et le journal HTTP ne connaît pas l'utilisateur de la clé ; `audit_mcp_call` tient ce rôle pour les appels d'outils.

## Variables d'environnement

| Variable | Défaut | Rôle |
| --- | --- | --- |
| `MCP_ENABLED` | `false` | monte le serveur sur `/api/mcp` |
| `MCP_WRITE_MODE` | `disabled` | `disabled`, `confirm`, `enabled` |
| `MCP_OAUTH_ENABLED` | `false` | serveur OAuth 2.1 sur `/api/mcp` pour les assistants (fournisseur `OIDC_*`) |
| `MCP_OAUTH_PUBLIC_URL` | `FRONT_URL` | origine publique de l'API vue des assistants (stack locale uniquement) |
| `GEOPLATEFORME_GEOCODAGE_URL` | `https://data.geopf.fr/geocodage` | API de géocodage IGN (publique, sans clé) |
| `GEOPLATEFORME_TIMEOUT` | `10` | délai (s) des appels de géocodage |

## Ajouter un outil

1. Ajouter une route dans `app/mcp/routes/` (ou inclure un routeur existant dans
   `app/mcp/toolbox.py`) : couche fine sur un service existant, `authorize()` comme dans l'API.
2. `operation_id` = nom de l'outil (français, snake_case) ; `summary` et `description` sont la
   description vue par le modèle : écrire ce qu'il doit savoir pour bien s'en servir (quand
   l'appeler, prérequis, codes d'erreur).
3. Une route non-GET est automatiquement un outil d'écriture (tag `ecriture`, mode d'écriture et
   confirmation). Les annotations MCP suivent la méthode : GET `readOnlyHint` ; POST ni destructeur
   ni idempotent (création, activation, acceptation) ; PATCH `destructiveHint` (écrase des champs) et
   `idempotentHint` ; DELETE destructeur et idempotent. Un POST qui remplace l'enregistrement de la
   même clé (« create or replace ») s'ajoute à `MCP_REPLACING_POST_OPERATIONS` pour être annoté
   comme un PUT. Les clients s'en servent pour décider quand demander une approbation.
4. Vérifier en local avec `MCP_ENABLED=true` dans son `.env`, puis depuis Claude Code :
   `claude mcp add --transport http ipper http://localhost:<API_PORT>/api/mcp --header "Authorization: Bearer <clé>"`.
