# Configuration IPPER Backend

Ce dossier contient tous les fichiers de configuration pour le backend IPPER.

## 📁 Structure

```
app/config/
├── README.md           # Ce fichier
├── logging.conf        # Configuration des logs
└── postgis/
    └── extra.conf      # Configuration PostGIS
```

## 📄 Fichiers de configuration

### users.yaml

**Fichier de configuration des utilisateurs et de leurs rôles** dans le système IPPER.

- **Emplacement** : `app/fixtures/data/users.yaml`, comptes **fictifs `@example.org`** uniquement
  (un par rôle, plus les parcours d'arrivée : agent en attente, utilisateur privé, prestataire)
- **Comptes réels** : `app/fixtures/data/users.local.yaml`, non suivi par git, même format
  (voir `users.local.yaml.example`), chargé après `users.yaml`
- **Format** : YAML structuré avec utilisateurs, permissions et rôles
- **Chargement** : `app/fixtures/load_users.py`, via `make init-users`
  (destructif) ou `make update-users` (upsert, recommandé)

Aucune adresse réelle dans `users.yaml` : le fichier est public avec le code.

#### Structure du fichier

```yaml
version: "4.0"
users:
  - email: "admin@example.org"              # Identifiant unique (la connexion retrouve le compte par e-mail)
    personal_info:
      prenom: "Prénom"                  # Prénom de l'utilisateur
      nom: "Nom"                        # Nom de famille
      siret: "21940080100010"           # SIRET : son SIREN (9 premiers chiffres) doit
                                        # être celui d'un organisme public, sinon l'utilisateur
                                        # est « privé »
    permissions:
      is_active: true                   # Compte actif (défaut : true)
      is_pending: false                 # Compte en attente (défaut : false)
    roles:
      - role: "ipper_admin"             # Rôle global, sans op_name
      - op_name: "NOM_ORGANISME"        # Nom de l'organisme depuis la base
        role: "admin"                   # Rôle sur cet organisme
```

#### Types de rôles disponibles

Définis dans `app/enums/role.py`.

Rôles sur un organisme (avec `op_name`) :

- **reader** : lecture seule
- **editor** : écriture sur tous les modules
- **editor_sites_pdl**, **editor_eclairage_pdl**, **editor_vehicules**,
  **editor_sites_pdl_eclairage**, **editor_sites_pdl_vehicules** : écriture
  restreinte aux modules nommés
- **admin** : administration complète de l'organisme

Rôles globaux (sans `op_name`, réservés à l'équipe IPPER) :

- **ipper_editor** : lecture sur toute la plateforme, gestion des équipes
- **ipper_admin** : en plus, création et modification des données

#### Gestion des utilisateurs

```bash
# Modifier les comptes fictifs (ou vos comptes réels dans users.local.yaml)
vim app/fixtures/data/users.yaml

# Chercher les noms d'organismes disponibles
docker compose exec -u postgres db psql -d gis -c "SELECT nom FROM organisme_public WHERE nom ILIKE '%recherche%' LIMIT 10;"

# Appliquer les changements
make update-users
```

En local, la connexion d'un compte `@example.org` passe par le lien magique, affiché dans les
logs du worker (`make flogs-worker`) au lieu d'être envoyé par e-mail.

### postgis/extra.conf

**Configuration des performances PostgreSQL/PostGIS** optimisée pour les données géospatiales.

- **Usage** : Chargé automatiquement par le conteneur PostGIS
- **Optimisation** : Configuration haute performance (64GB RAM, 24 CPU)
- **Source** : Généré avec [PGTune](https://pgtune.leopard.in.ua/)

#### Principales optimisations

```conf
# Mémoire
shared_buffers = 16GB
effective_cache_size = 48GB
work_mem = 17476kB

# CPU et parallélisme
max_worker_processes = 24
max_parallel_workers = 24
max_parallel_workers_per_gather = 12

# Stockage SSD
random_page_cost = 1.1
effective_io_concurrency = 200
```

## 🔄 Intégration Docker

### docker-compose.yml

Les fichiers de configuration sont montés automatiquement :

```yaml
# Service PostGIS
postgis:
  volumes:
    # Configuration PostGIS
    - ./app/config/postgis/extra.conf:/settings/extra.conf
```

### Processus d'initialisation

1. **Démarrage PostGIS** : le conteneur démarre avec la config `extra.conf`
2. **Données** : `make setup-db` restaure le dump anonymisé, applique les migrations
   puis charge les comptes (`make update-users`)

## 🛡️ Sécurité

### Bonnes pratiques

- ⚠️ **Pas de mots de passe** dans les fichiers de configuration
- 🔐 **ProConnect uniquement** pour l'authentification
- 📧 **Email unique** comme identifiant principal
- 🔑 **UUIDs auto-générés** pour les clés primaires

### Validation des données

Le chargement (`app/fixtures/load_users.py`) vérifie :

- ✅ **Unicité des emails** (pas de doublons)
- ✅ **Existence des organismes** (op_id valides)
- ✅ **Rôles valides** (voir `app/enums/role.py`)
- ✅ **Format des données** (SIRET)

## 🔧 Maintenance

### Mise à jour des utilisateurs

1. **Modifier** `app/fixtures/data/users.yaml` (comptes fictifs) ou
   `app/fixtures/data/users.local.yaml` (vos comptes réels, non suivi)
2. **Recharger** : `make update-users` (upsert, préserve les utilisateurs absents
   du YAML) ou `make init-users` (⚠️ supprime tous les utilisateurs avant import)

### Mise à jour de la configuration PostgreSQL

1. **Modifier** `postgis/extra.conf` selon les besoins
2. **Redémarrer** la base : `make restart-db`
3. **Vérifier** la config : Se connecter à la base et vérifier les paramètres

### Sauvegarde

```bash
# Dump anonymisé de la base (copie temporaire anonymisée, base locale intacte)
make backup-db
```

`make backup-db` joue `app/db/anonymize_dump.sql` sur une copie de la base et refuse le
dump s'il reste une adresse e-mail hors `@example.org`.

## 🐛 Dépannage

### Problèmes d'import

```bash
# Vérifier le format YAML
yamllint app/fixtures/data/users.yaml

# Relancer le chargement et lire ses messages
make update-users
```

### Problèmes de performance PostGIS

```bash
# Vérifier la configuration active
docker exec -it ipper-db psql -U docker -d gis -c "SHOW ALL;"

# Vérifier l'utilisation mémoire
docker stats ipper-db

# Ajuster postgis/extra.conf selon les ressources disponibles
```
