# Fournisseur d'identité

IPPER délègue l'authentification à **un** fournisseur OpenID Connect par environnement, décrit
par les réglages `OIDC_*` :

| Où | Fournisseur | `OIDC_PROVIDER_NAME` |
|----|-------------|----------------------|
| environnements déployés (develop, staging, review, e2e, ADEME) | ProConnect, la fédération d'identité de l'administration | `ProConnect` |
| local, worktrees | le Keycloak du compose | `Keycloak` |
| déploiement par une autre organisation | le fournisseur de son choix | libre |

ProConnect n'a pas de code à lui : c'est un fournisseur OIDC comme un autre, configuré par les
mêmes clés. Changer de fournisseur ne demande que de changer ces valeurs.

Le fournisseur sert à la connexion de l'application **et** à l'OAuth du serveur MCP. Le lien
magique (`MAGIC_LINK_ENABLED`) reste un second chemin, indépendant du fournisseur.

## Le port

`app/services/identity_provider/` :

- `base.py` : `IdentityProvider` (le port), `Identite` (`sub`, `email`, `prenom`, `nom`, `siret`
  éventuel) et `ConnexionIdp` (l'identité et les jetons gardés en session pour la déconnexion) ;
- `oidc.py` : l'adaptateur OpenID Connect, le seul ;
- `__init__.py` : `get_identity_provider()`, une instance par processus.

Aucun autre code n'appelle le fournisseur : la connexion et la déconnexion
(`app/services/authentication.py`), `GET /config` et l'OAuth MCP (`app/mcp/oauth.py`,
`IpperOAuthProxy`) passent par le port.

`GET /config` sert au front `authProviderName`, `authorizationUrl`, `clientId` et `scope`, jamais
le secret. Le front affiche le bouton officiel ProConnect quand `authProviderName` vaut
`ProConnect` (casse ignorée), un bouton « Se connecter avec {nom} » sinon, et demande les scopes
reçus.

## Réglages

Tout vient du document de découverte (`OIDC_DISCOVERY_URL`) : endpoints, émetteur, clés,
algorithmes acceptés. Le document et les clés sont gardés une heure, et rechargés aussitôt si un
jeton est signé par une clé inconnue.

| Réglage | Défaut | Rôle |
|---------|--------|------|
| `OIDC_PROVIDER_NAME` | requis | nom libre : bouton du front, `fournisseur` de l'audit des connexions |
| `OIDC_DISCOVERY_URL` | requis | URL du document de découverte, **vue du backend** |
| `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` | requis | client confidentiel d'IPPER |
| `OIDC_SCOPES` | `openid email profile` | scopes demandés (front et MCP) |
| `OIDC_CLAIM_PRENOM` | `given_name` | claim du prénom |
| `OIDC_CLAIM_NOM` | `family_name` | claim du nom (`usual_name` chez ProConnect) |
| `OIDC_CLAIM_SIRET` | vide | claim du SIRET ; vide = le fournisseur n'en émet pas |
| `OIDC_TOKEN_AUTH_METHOD` | `client_secret_post` | ou `client_secret_basic` |

Valeurs ProConnect (sandbox `https://fca.integ01.dev-agentconnect.fr`, production
`https://auth.agentconnect.gouv.fr`) :

```dotenv
OIDC_PROVIDER_NAME=ProConnect
OIDC_DISCOVERY_URL=<url ProConnect>/api/v2/.well-known/openid-configuration
OIDC_CLIENT_ID=<client de l'environnement>
OIDC_CLIENT_SECRET=<secret de l'environnement>
OIDC_SCOPES="openid given_name usual_name email uid siret"
OIDC_CLAIM_NOM=usual_name
OIDC_CLAIM_SIRET=siret
```

Vérifications, en plus de celles de la norme (signature, `iss`, `aud`, `exp`, nonce, `at_hash`) :

- **seuls les algorithmes asymétriques sont acceptés** (RS, PS, ES, EdDSA) : un jeton signé en
  HS256 serait vérifié avec le secret client, que le fournisseur n'est pas seul à connaître ;
- **un e-mail marqué non vérifié (`email_verified: false`) est refusé** : la connexion retrouve
  le compte par e-mail, un fournisseur à inscription libre ne doit pas ouvrir le compte d'un
  autre ;
- le `sub` du userinfo doit être celui de l'id_token. Le userinfo peut être du JSON ou un JWT
  signé (`application/jwt`, cas de ProConnect) : signature vérifiée, `sub` exigé, `iss` et `aud`
  vérifiés s'ils sont présents, `exp` et `iat` facultatifs (OIDC Core §5.3.2) ;
- le nonce est exigé, non vide, et doit être celui de la demande d'autorisation ;
- si le fournisseur est injoignable au moment de la déconnexion (ou d'un refus pour la liste
  d'exclusion), la session IPPER est fermée quand même et `logoutUrl` vaut `null` : le front
  revient sur sa page de connexion. Le dernier document de découverte reste servi pendant une
  panne, et les clés ne sont lues que pour vérifier une signature.

Le compte est retrouvé par e-mail ; le `sub` du fournisseur n'est pas enregistré.

### Sans SIRET

Quand le fournisseur n'émet pas de SIRET (`OIDC_CLAIM_SIRET` vide ou claim absente) :

- la liste d'exclusion est consultée avec le SIRET déjà connu du compte, comme au
  renouvellement de jeton et au lien magique ; sans compte ni SIRET connu, elle ne l'est pas ;
- le compte est créé sans SIRET (`users.proconnect_siret` à `NULL`), comme hors organisme connu ;
  le rattachement passe par la demande d'accès ;
- un SIRET déjà connu n'est jamais effacé.

### Colonnes historiques et audit

Les noms restent ceux de ProConnect, sans migration : `users.proconnect_siret` reçoit le SIRET,
`session.proconnect_id_token` et `session.proconnect_refresh_token` les jetons du fournisseur.

L'événement d'audit LOGIN porte `methode = oidc` et `fournisseur = OIDC_PROVIDER_NAME` pour une
connexion par le fournisseur, `methode = magic_link` pour le lien magique. Les anciens événements
`methode = proconnect` ont été migrés en `oidc` + `fournisseur = ProConnect`.

## En local : le Keycloak du compose

`docker-compose.yml` (local seulement : les environnements déployés utilisent
`deployment/docker-compose*.yml`) déclare un service `keycloak`, démarré par `make up`.
`.env.example`, le fichier SOPS local (`deployment/env/local.env.enc.yaml`, lu par
`make setup-env`) et `make worktree` posent tout le bloc :

```dotenv
OIDC_PROVIDER_NAME=Keycloak
IDP_PORT=8180                       # +10 par worktree, comme les autres ports
OIDC_DISCOVERY_URL=http://keycloak:8080/realms/ipper/.well-known/openid-configuration
OIDC_CLIENT_ID=ipper
OIDC_CLIENT_SECRET=ipper-dev-secret
OIDC_SCOPES="openid given_name usual_name email uid siret"
OIDC_CLAIM_NOM=usual_name
OIDC_CLAIM_SIRET=siret
```

- Le realm `ipper` est chargé au démarrage depuis `app/config/keycloak/ipper-realm.json` : les
  comptes `@example.org` de `users.yaml`, mot de passe `ipper`, avec leur SIRET. Un test
  (`tests/unit/fixtures/test_dev_idp_realm.py`) vérifie que les deux fichiers restent alignés :
  un compte ajouté à `users.yaml` va aussi dans le realm.
- Le realm déclare des scopes `given_name`, `usual_name`, `uid` et `siret` : le local demande les
  mêmes scopes que ProConnect.
- Le client `ipper` accepte toute redirection `http://localhost*` : front et callback MCP de
  n'importe quel port de worktree.
- **Deux URL pour un même fournisseur.** Le navigateur joint Keycloak sur `localhost:${IDP_PORT}`,
  le backend sur `keycloak:8080`. `KC_HOSTNAME` fixe l'émetteur et l'endpoint d'autorisation sur
  l'URL du navigateur ; `KC_HOSTNAME_BACKCHANNEL_DYNAMIC` laisse token, clés et userinfo sur
  l'hôte appelé par le backend. Les deux côtés voient donc le même `iss`.
- Console d'administration : `http://localhost:${IDP_PORT}/admin`, `admin` / `admin`.
  `make info` donne l'URL du stack courant.

Passer au sandbox ProConnect sur le stack de base (port 4200 seulement, VPN ACTEE) : remplacer le
bloc `OIDC_*` de `.env` par les valeurs ProConnect ci-dessus (identifiants dans le fichier SOPS de
develop ou dans UpSignOn), puis `docker compose restart backend` (Keycloak continue de tourner,
inutilisé).

## Brancher un autre fournisseur

1. Déclarer chez le fournisseur un client **confidentiel** avec, pour redirect URIs,
   `<front>/authorize` (connexion), `<front>/logout` (après déconnexion) et, si l'OAuth MCP est
   activé, `<origine publique>/api/mcp/auth/callback`.
2. Faire émettre `email` (vérifié) et le nom ; un SIRET si l'organisation en a un.
3. Renseigner le bloc `OIDC_*` ci-dessus avec ses valeurs et un `OIDC_PROVIDER_NAME` (le nom
   affiché sur le bouton de connexion).

## OAuth du serveur MCP

`IpperOAuthProxy` (`app/mcp/oauth.py`) prend du port l'URL de découverte, le client, la méthode
d'authentification au token endpoint et les scopes demandés au fournisseur ; l'identité du compte
vient de `fetch_identity`. Le reste (scopes `lecture` / `ecriture`, consentement, autorisations
révocables) ne dépend pas du fournisseur. Le nonce ajouté à l'URL d'autorisation est exigé par
ProConnect et sans effet ailleurs.

Le proxy de FastMCP vérifie l'id_token en **RS256** seulement, alors que la connexion de
l'application accepte tout algorithme asymétrique annoncé par la découverte. ProConnect et le
Keycloak du compose signent en RS256 ; un fournisseur qui signerait en ES256 ou PS256 ferait
échouer l'OAuth MCP tant que l'algorithme n'est pas passé au proxy.

## Environnements déployés

Chaque fichier SOPS (`deployment/env/*.env.enc.yaml`, local compris) porte le même bloc `OIDC_*`,
vérifié par le hook « Env Sync » ; les environnements déployés y ont les valeurs ProConnect de
l'environnement.

**Changer de fournisseur sur un environnement** (par exemple un Keycloak propre à un hébergeur) :
déclarer le client chez le fournisseur (voir plus haut), remplacer les valeurs `OIDC_*` du fichier
SOPS de l'environnement (`make edit-env-<environnement>`), redéployer.

Les review apps sont sur le sandbox ProConnect et le lien magique.
