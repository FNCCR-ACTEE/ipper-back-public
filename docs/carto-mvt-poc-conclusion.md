# Spike IS-1265 — Tuiles vectorielles (MVT) via PostGIS vs GeoJSON

> **Statut** : terminé. PoC technique validé end-to-end et **benchmarké sur le
> dump dev** (volumétrie nationale : 26,3 M adresses, 636 k bâtiments, 287 k
> sites). Les mesures chiffrées des sections [Baseline GeoJSON](#5-baseline-geojson),
> [Mesures MVT](#6-mesures-mvt) et [Comparatif](#7-comparatif-mvt-vs-geojson) sont
> renseignées.

|                   |                                                                                      |
| ----------------- | ------------------------------------------------------------------------------------ |
| **Ticket**        | [IS-1265](https://jira/browse/IS-1265) — Étude de faisabilité tuiles MVT via PostGIS |
| **Ticket parent** | [IS-1264](https://jira/browse/IS-1264) — Endpoint carto                              |
| **Branche PoC**   | `feat/is-1265-tuiles-vectorielles-mvt` (conservée vivante, non mergée)               |
| **Type**          | Spike timeboxé (5 points)                                                            |
| **Date**          | 2026-06                                                                              |

---

## 1. Contexte et problème

La vue cartographique du front (Angular + MapLibre) charge aujourd'hui
l'inventaire géographique sous forme de **GeoJSON**. La géométrie (`emprise` des
sites/bâtiments, `position` des PDL/adresses) est embarquée directement dans les
réponses `SiteResponse` / `BatimentResponse`, **sans pagination ni découpage
spatial**. Sur de grands inventaires, cela se traduit par une latence ressentie
au chargement initial et lors du panning/zoom : le front récupère et garde en
mémoire l'ensemble des features, même celles hors de la vue courante.

Lors de la réunion technique du 21/05/2026, l'équipe a évoqué de servir des
**tuiles vectorielles MVT** (Mapbox Vector Tiles) depuis PostGIS comme
alternative. L'idée : ne transmettre que les features visibles, tuile par tuile,
et laisser MapLibre décider quoi charger selon la vue.

**Avantage cité côté front** : MapLibre gère nativement les sources de type
`vector` — cache HTTP par tuile, requêtes pilotées par la librairie, rendu
incrémental. Pas besoin de logique de pagination custom côté client.

**Objectif du spike** : statuer sur (a) la faisabilité technique sur la stack
actuelle, (b) une estimation d'effort comparée MVT vs GeoJSON, (c) une
recommandation argumentée, et (d) l'alignement du ticket parent IS-1264.

---

## 2. Stack actuelle constatée

Vérifié sur le **dump dev** restauré en local via `make setup-db` :

| Élément                      | Constat                                                                     |
| ---------------------------- | --------------------------------------------------------------------------- |
| **PostGIS**                  | `3.6` (≥ 2.4 requis pour `ST_AsMVT` ✅)                                     |
| **Modèles géo**              | 4 tables en WGS84 (SRID 4326)                                               |
| **Index spatiaux**           | **GiST présents sur les 4 tables** ✅ — pas de migration d'index nécessaire |
| **Endpoint carto dédié**     | Aucun avant ce PoC — géométrie embarquée dans les `*Response`               |
| **Pagination géo**           | Aucune                                                                      |
| **Cache HTTP**               | Aucun (pas d'`ETag` / `Cache-Control` sur les routes géo)                   |
| **Redis / cache applicatif** | Aucun                                                                       |

### Volumétrie dev (mesurée après restauration)

| layer      | lignes totales | avec géométrie |
| ---------- | -------------- | -------------- |
| `adresse`  | 26 348 056     | 26 348 056     |
| `batiment` | 636 344        | 636 344        |
| `site`     | 287 092        | 273 958        |
| `pdl`      | 83 496         | **0**          |

> ⚠️ **`pdl.position` est intégralement NULL dans le dump dev** : le layer `pdls`
> renvoie donc `204 No Content` sur toutes les tuiles. Pour rendre les PDL sur la
> carte, le front (ou un futur endpoint) devra dériver leur position via une
> jointure (ex. adresse du bâtiment rattaché). À acter dans IS-1264.

### Détail par layer (impacte le SQL généré)

| layer     | table      | colonne géom | type géom    | clé (property `id`)                         | index GiST             |
| --------- | ---------- | ------------ | ------------ | ------------------------------------------- | ---------------------- |
| sites     | `site`     | `emprise`    | MULTIPOLYGON | `id` (UUID)                                 | `idx_site_emprise`     |
| batiments | `batiment` | `emprise`    | MULTIPOLYGON | `id` (UUID)                                 | `idx_batiment_emprise` |
| pdls      | `pdl`      | `position`   | POINT        | `id` (UUID)                                 | `idx_pdl_position`     |
| adresses  | `adresse`  | `position`   | POINT        | **`cle_interop_ban`** (pas de colonne `id`) | `idx_adresse_position` |

> ⚠️ Particularité : la table `adresse` n'a **pas** de colonne `id` — sa clé
> primaire est `cle_interop_ban`. Le mapping par layer (constante `LAYER_CONFIGS`)
> gère ce cas explicitement.

---

## 3. Faisabilité technique — PoC

### 3.1 Principe

Les tuiles sont produites **entièrement en PostgreSQL** via `ST_AsMVT` /
`ST_AsMVTGeom`. Le backend ne fait que :

1. valider les paramètres (`layer`, `z`, `x`, `y`),
2. exécuter une requête SQL paramétrée,
3. renvoyer les octets binaires de la tuile avec les bons headers HTTP.

Aucun traitement géométrique côté Python : la charge est déportée en base, qui
exploite les index GiST existants.

### 3.2 Requête SQL canonique

```sql
WITH bounds AS (
    SELECT
        ST_TileEnvelope(:z, :x, :y) AS geom_3857,
        ST_Transform(ST_TileEnvelope(:z, :x, :y), 4326) AS geom_4326
),
mvtgeom AS (
    SELECT
        ST_AsMVTGeom(
            ST_Transform(t.<geom>, 3857),  -- WGS84 (stockage) -> Web Mercator (tuiles)
            bounds.geom_3857,
            4096,                          -- extent MVT standard
            64,                            -- buffer (px) anti-clipping en bordure
            true
        ) AS geom,
        <id_expr> AS id, <props>           -- mapping constant par layer
    FROM <table> t, bounds
    WHERE t.<geom> IS NOT NULL
      AND t.<geom> && bounds.geom_4326     -- filtre bbox sur la colonne native -> index GiST
)
SELECT ST_AsMVT(mvtgeom.*, :layer_name, 4096, 'geom')
FROM mvtgeom;
```

> **Forme validée** : le `SELECT ST_AsMVT(...)` final doit lire directement
> `FROM mvtgeom`. Toute tentative d'envelopper `ST_AsMVT` dans une sous-requête
> (ex. pour un `count()` / `length()`) provoque l'erreur
> `missing FROM-clause entry for table "mvtgeom"`.

> 🔑 **Point de performance clé (découvert au benchmark)** : le filtre spatial
> doit comparer la **colonne géométrique native** (WGS84/4326) à l'enveloppe de
> tuile reprojetée en 4326, via l'opérateur de bounding-box `&&`. C'est ce qui
> permet à l'index GiST d'être utilisé.
>
> La forme « naïve » — `ST_Intersects(ST_Transform(t.<geom>, 3857), bounds.geom)`
> — enveloppe la colonne dans un `ST_Transform(...)` à l'intérieur du `WHERE`, ce
> qui **rend l'index inutilisable** et force un _Seq Scan_ complet. Mesuré sur le
> dump dev : **1,6× à 213× plus lent** selon le layer et le zoom (voir
> [§6.1](#61-impact-de-la-forme-de-requête-index-gist)). Seules les lignes
> retenues par le `&&` sont ensuite reprojetées en 3857 pour la sortie.

**Sécurité** : `:z`, `:x`, `:y` et le nom de layer sont bindés en paramètres.
Le nom de table et les colonnes proviennent d'un **whitelist constant**
(`LAYER_CONFIGS`), jamais de l'input utilisateur — l'enum `CartoLayer` rejette
toute valeur hors liste avec un `422` avant d'atteindre la base. Pas de surface
d'injection SQL.

### 3.3 Endpoint

```
GET /api/v1/carto/tiles/{layer}/{z}/{x}/{y}.mvt
    layer ∈ {sites, batiments, pdls, adresses}
```

- **Router protégé** : `current_user_dependency` (auth identique aux autres routes).
- **Validation typée** :
    - `layer` → `enum CartoLayer` (→ `422` si inconnu, + empêche l'injection de nom de table) ;
    - `z` → `Path(ge=0, le=22)` ; `x`/`y` → `Path(ge=0)`, borne haute `< 2^z` vérifiée dans le handler (→ `422` hors grille).
- **Réponses** :
    - `200` + `Content-Type: application/vnd.mapbox-vector-tile` quand la tuile contient des features ;
    - `204 No Content` quand la tuile est vide **ou** quand un layer dense
      (`adresses`, `pdls`) est demandé en dessous de son `minzoom` (z < 12) —
      dans ce cas la base n'est **pas** interrogée (voir [§6.2](#62-mesures-http-end-to-end-endpoint-complet-dump-dev)) ;
    - `422` paramètres invalides ; `401` non authentifié.
- **Seuil `minzoom` par layer** : `adresses` et `pdls` (layers ponctuels denses)
  ne sont servis qu'à partir de `z=12` (constante `DENSE_LAYER_MIN_ZOOM`). En
  dessous, l'endpoint répond `204` immédiatement, sans requête SQL — évite
  l'explosion de features mesurée à bas zoom (397 Mo / 24 s à z6). `sites` et
  `batiments` (peu denses) sont servis à tous les zooms.
- **Cache** : `Cache-Control: public, max-age=86400` + `ETag` (hash SHA-1 du
  payload, usage non-cryptographique).
- **Exécution** : SQLAlchemy async `text()` brut, pas d'ORM (la tuile est
  générée en base).

Fichier : `app/controllers/v1/routes/carto_tiles.py` (enregistré dans
`app/controllers/v1/controller.py`, tag `carto`).

### 3.4 Validation end-to-end (donnée locale)

Tuile `z=10 / x=518 / y=352` (zone Vincennes, couverte par les fixtures) :

| layer     | HTTP | taille (bytes) | features décodées | type géom | properties                      |
| --------- | ---- | -------------- | ----------------- | --------- | ------------------------------- |
| sites     | 200  | 139            | 1                 | Polygon   | `id`, `nom`                     |
| batiments | 200  | 635            | _(n/a décodé)_    | Polygon   | `id`, `nom`                     |
| pdls      | 200  | 1 152          | 14                | Point     | `id`, `pdl_identifier`          |
| adresses  | 200  | 159 700        | 3 776             | Point     | `id`, `nom_voie`, `code_postal` |

Cas limites vérifiés : layer inconnu → `422` ; `z=99` → `422` ; `x` hors grille
(`z=2 / x=99`) → `422` ; tuile vide (`sites/10/0/0`) → `204` ; sans token → `401`.

Décodage confirmé avec `mapbox-vector-tile` : noms de layers, types de
géométrie et properties conformes au mapping `LAYER_CONFIGS`.

**Conclusion de faisabilité** : ✅ `ST_AsMVT` produit des tuiles valides
end-to-end sur les 4 layers, sur la stack actuelle, sans migration d'index. La
faisabilité technique ne dépend pas du volume de données. Re-validé sur le dump
dev (cf. [§6.2](#62-mesures-http-end-to-end-endpoint-complet-dump-dev)) : HTTP
`200` + `Content-Type` MVT sur les 3 layers géométriques, `204` sur `pdls`
(positions NULL).

---

## 4. Méthodologie de benchmark

> Cette section décrit le protocole. Les chiffres sont à produire sur le **dump
> dev** (donnée réaliste), la donnée locale (fixtures) étant suffisante pour
> valider la faisabilité mais pas pour benchmarker.

### 4.1 Dataset

- Source : dump dev fourni par l'équipe data, déposé dans `app/db/backups/` puis
  restauré via `make setup-db`.
- Volumétrie à cartographier après restauration :
    ```sql
    SELECT 'site'     AS layer, count(*), ST_Extent(emprise)  FROM site     WHERE emprise  IS NOT NULL
    UNION ALL SELECT 'batiment', count(*), ST_Extent(emprise)  FROM batiment WHERE emprise  IS NOT NULL
    UNION ALL SELECT 'pdl',      count(*), ST_Extent(position) FROM pdl      WHERE position IS NOT NULL
    UNION ALL SELECT 'adresse',  count(*), ST_Extent(position) FROM adresse  WHERE position IS NOT NULL;
    ```

### 4.2 Scénarios

- **Zooms représentatifs** : `z=6` (France), `z=10` (département), `z=14` (ville/site).
- **Écran initial** : payload cumulé des ~4-9 tuiles d'un écran vs le payload
  GeoJSON équivalent pour la même emprise.

### 4.3 Métriques

Pour chaque scénario : taille payload (gzip + non-gzip), latence p50/p95 sur
~20 requêtes, `EXPLAIN ANALYZE` (vérifier l'usage de l'index GiST), répartition
temps DB vs temps backend.

---

## 5. Baseline GeoJSON

Scénario actuel du front : « load all sites d'un OP → render ». Mesuré sur
`GET /api/v1/sites?op_id=217500016` (**Paris, 994 sites avec géométrie**), 20
requêtes à chaud.

| Métrique                               | Valeur                    |
| -------------------------------------- | ------------------------- |
| Nombre de sites                        | 994                       |
| Payload `GET /api/v1/sites` (non-gzip) | **2,29 Mo** (2 285 193 o) |
| Payload `GET /api/v1/sites` (gzip)     | **545 Ko** (558 098 o)    |
| Latence p50                            | **446 ms**                |
| Latence p95                            | **462 ms**                |
| Latence min / max                      | 348 ms / 468 ms           |

> Le payload `GET /api/v1/sites` embarque toute l'`emprise` GeoJSON de chaque
> site **sans découpage spatial** : le front télécharge les 994 sites même si la
> vue n'en montre qu'une poignée. La latence (~450 ms) est dominée par la
> sérialisation JSON Python + le transfert, pas par la requête SQL.

---

## 6. Mesures MVT

### 6.1 Impact de la forme de requête (index GiST)

`EXPLAIN (ANALYZE)` du `ST_AsMVT`, tuiles Paris, forme **naïve**
(`ST_Intersects(ST_Transform(...))`) vs forme **corrigée** (`&&` sur colonne
native). Temps = _Execution Time_ PostgreSQL.

| layer    | zoom | naïf (ms) | corrigé (ms) | plan naïf | plan corrigé | gain   |
| -------- | ---- | --------- | ------------ | --------- | ------------ | ------ |
| adresse  | 6    | 6069      | 3771         | Seq Scan  | Seq Scan     | 1,6×   |
| adresse  | 10   | 2460      | 850          | Seq Scan  | **GiST**     | 2,9×   |
| adresse  | 14   | 1480      | 26           | Seq Scan  | **GiST**     | 56,6×  |
| batiment | 6    | 386       | 115          | Seq Scan  | Seq Scan     | 3,3×   |
| batiment | 10   | 232       | 59           | Seq Scan  | **GiST**     | 3,9×   |
| batiment | 14   | 204       | 3,1          | Seq Scan  | **GiST**     | 65,7×  |
| site     | 6    | 736       | 191          | GiST      | Seq Scan     | 3,9×   |
| site     | 10   | 468       | 78           | GiST      | **GiST**     | 6,0×   |
| site     | 14   | 411       | 1,9          | GiST      | **GiST**     | 213,4× |

Aux zooms d'interaction réels (z10–z14), la forme corrigée engage l'index GiST
(`Index Scan` / `Bitmap Index Scan`) et l'écart est d'un à deux ordres de
grandeur. À z6 (échelle nationale), la tuile couvre une telle proportion de la
table que le planificateur bascule en _Seq Scan_ dans les deux cas → le vrai
remède à bas zoom est de **limiter les features** (seuils `minzoom`, clustering,
agrégation), pas l'index.

> Le PoC (`carto_tiles.py`) utilise la **forme corrigée**.

### 6.2 Mesures HTTP end-to-end (endpoint complet, dump dev)

`curl` sur l'endpoint `/api/v1/carto/tiles/...` (réseau + auth + génération en
base + sérialisation). Tuiles Paris (z6 = 32/22, z10 = 518/352, z14 = 8299/5636).
Les lignes z6/z10 des layers denses ont été mesurées **en désactivant le seuil**,
pour quantifier ce que le `minzoom` évite (la valeur entre parenthèses est la
réponse réelle de l'endpoint, qui court-circuite la base).

| layer     | zoom | HTTP                     | temps (ms)      | payload          | index GiST                               |
| --------- | ---- | ------------------------ | --------------- | ---------------- | ---------------------------------------- |
| adresses  | 6    | _204_ (sans seuil : 200) | _< 10_ (23 890) | _0_ (**397 Mo**) | court-circuité (sinon Seq Scan)          |
| adresses  | 10   | _204_ (sans seuil : 200) | _< 10_ (2 737)  | _0_ (29,5 Mo)    | court-circuité (sinon Bitmap Index Scan) |
| adresses  | 14   | 200                      | **104**         | 282 Ko           | Bitmap Index Scan                        |
| batiments | 6    | 200                      | 252             | 353 Ko           | Seq Scan                                 |
| batiments | 10   | 200                      | 99              | 1,64 Mo          | Index Scan                               |
| batiments | 14   | 200                      | **24**          | 11,7 Ko          | Index Scan                               |
| sites     | 6    | 200                      | 323             | 3,56 Mo          | Seq Scan                                 |
| sites     | 10   | 200                      | 108             | 1,01 Mo          | Index Scan                               |
| sites     | 14   | 200                      | **18**          | 8,3 Ko           | Index Scan                               |
| pdls      | 12   | **204**                  | < 12            | 0                | court-circuité (minzoom) + position NULL |

Headers vérifiés : `Content-Type: application/vnd.mapbox-vector-tile`,
`Cache-Control: public, max-age=86400`, `ETag` présent.

> ⚠️ **Explosion à bas zoom — désormais bornée par le `minzoom`** : sans seuil, à
> z6 une tuile `adresses` renvoie ~plusieurs millions de features → **397 Mo /
> 24 s**, inutilisable. L'endpoint **applique maintenant `DENSE_LAYER_MIN_ZOOM =
12`** : `adresses` et `pdls` répondent `204` en < 12 ms sous z12, **sans
> toucher la base**. Aux zooms d'interaction (z12-14), les tuiles redeviennent
> petites (8–282 Ko) et rapides (18–104 ms).

### 6.3 Écran initial (viewport ville, z12)

Couverture du **cœur de Paris** (12 tuiles z12, layer `sites`) :

| Métrique                    | MVT (12 tuiles z12)           | GeoJSON (`/api/v1/sites?op_id=Paris`) |
| --------------------------- | ----------------------------- | ------------------------------------- |
| Payload total               | **1,09 Mo** (≈ 91 Ko/tuile)   | 2,29 Mo (545 Ko gzip)                 |
| Latence par tuile p50 / p95 | 39 ms / 46 ms                 | —                                     |
| Latence requête unique      | —                             | 446 ms / 462 ms                       |
| Features transmises         | uniquement celles du viewport | **les 994 sites de l'OP**             |

> À z12 les tuiles `sites` restent volumineuses (60–140 Ko) car le buffer (64) et
> la densité des polygones parisiens pèsent ; à z14 (zoom de consultation d'un
> site) elles tombent à ~8 Ko. MVT ne transmet que le viewport et chaque tuile est
> cachable individuellement, là où le GeoJSON renvoie tout l'OP en un bloc peu
> cachable.

---

## 7. Comparatif MVT vs GeoJSON

| Critère                             | MVT (PostGIS)                                             | GeoJSON (actuel)                         |
| ----------------------------------- | --------------------------------------------------------- | ---------------------------------------- |
| Payload écran initial (Paris, z12)  | **1,09 Mo** (viewport seul)                               | 2,29 Mo / 545 Ko gzip (tout l'OP)        |
| Payload tuile de consultation (z14) | 8–282 Ko selon layer                                      | n/a (pas de découpage)                   |
| Latence (zoom interaction)          | 18–104 ms / tuile                                         | 446 ms p50 (requête unique)              |
| Comportement bas zoom (z6)          | borné : `204` sous z12 pour les layers denses (`minzoom`) | n/a (chargé par OP, pas par zoom)        |
| Charge serveur                      | Génération en base (`ST_AsMVT`), CPU PostgreSQL           | Sérialisation JSON Python                |
| Cache HTTP                          | Naturel (1 tuile = 1 URL, `ETag` + `max-age=86400`)       | Difficile (réponse unique par OP)        |
| Effort backend                      | Endpoint fait (PoC, `minzoom` inclus) ; reste à durcir    | Pagination spatiale + cache à construire |
| Effort front                        | Refonte du binding MapLibre (source `vector`)             | Conserve le binding GeoJSON existant     |
| Complexité ops                      | Aucune dépendance nouvelle                                | Aucune                                   |
| Scalabilité volumétrie              | Bonne (découpage spatial + index GiST)                    | Se dégrade avec le nombre de features    |

---

## 8. Recommandation

**Faisabilité : confirmée.** `ST_AsMVT` produit des tuiles valides end-to-end sur
les 4 layers, sur la stack actuelle, sans dépendance ni migration nouvelle.

**Recommandation : adopter MVT pour IS-1264**, en priorité pour les layers
volumineux (`adresses`, `batiments`). Les deux conditions critiques sont **déjà
implémentées dans le PoC** :

1. **Seuils `minzoom`** ✅ : `adresses` et `pdls` ne sont servis qu'à partir de
   z12 (`DENSE_LAYER_MIN_ZOOM`) ; en dessous l'endpoint répond `204` sans toucher
   la base. À z6 une tuile `adresses` ferait 397 Mo / 24 s ; aux zooms
   d'interaction (z12-14) elle fait 8–282 Ko en < 110 ms. Avec le seuil, MVT bat
   nettement le chargement GeoJSON par OP (viewport seul, cache par tuile).
2. **Forme de requête index-aware** ✅ (filtre `&&` sur colonne native) — la forme
   naïve annule tout le bénéfice (jusqu'à 213× plus lent).

Reste à arbitrer côté produit : la **valeur exacte du seuil** par layer (z12 est
un point de départ raisonnable, à affiner selon le rendu front attendu).

**Pourquoi pas « rester en GeoJSON »** : le GeoJSON actuel charge tout l'OP d'un
bloc (2,29 Mo pour Paris, peu cachable, ~450 ms) et se dégrade avec la
volumétrie. Un GeoJSON paginé + cache resterait à construire entièrement, pour un
résultat structurellement inférieur au découpage spatial natif de MapLibre.

**Réserve** : le coût de refonte du binding front (source `vector` + injection du
Bearer) n'est pas chiffré ici et doit entrer dans la décision finale. Si ce coût
est jugé bloquant à court terme, un repli acceptable est GeoJSON + `ETag` +
filtrage par bbox côté requête, en gardant MVT comme cible.

### Risques / inconnues

- **Coût front non chiffré** : le front consomme du GeoJSON aujourd'hui ; passer
  à une source `vector` MapLibre est faisable nativement mais demande une refonte
  du binding actuel. Ce coût total est à intégrer à la décision.
- **Auth sur les tuiles** : le router est protégé → le client doit injecter le
  Bearer sur chaque requête de tuile (cf. `transformRequest` MapLibre dans la
  preview). À valider côté front.
- **PII du dump dev** : emails (`users.email`) et noms d'organismes
  (`organisme_public.nom`) réels. Usage **local uniquement** ; pas de reshare
  (Teams/front) sans anonymisation préalable.
- **`pdl.position` NULL** dans le dump dev : le layer `pdls` ne renvoie rien.
  Rendre les PDL demandera de dériver leur position (jointure adresse/bâtiment) —
  travail à part entière, à cadrer dans IS-1264.
- **Bas zoom** : borné par `DENSE_LAYER_MIN_ZOOM = 12` (`adresses`, `pdls` →
  `204` sous z12). La **valeur exacte du seuil** par layer reste un paramètre
  produit/perf à figer selon le rendu front attendu.
- **Qualité géométrique** : certains sites « Paris » ont une `emprise` hors
  Île-de-France (bbox OP s'étendant de la lon 0,97 à 6,12). Sans impact sur MVT
  mais à signaler à l'équipe data (donnée à nettoyer).

---

## 9. Estimation d'effort backend (IS-1264)

Le PoC couvre déjà le cœur de l'endpoint MVT. Reste à durcir pour la prod :

| Lot                        | Contenu                                                            | Estimation       |
| -------------------------- | ------------------------------------------------------------------ | ---------------- |
| Durcissement endpoint      | tests (unitaires + intégration), gestion `204`, validation grille  | ~1 j             |
| Seuils `minzoom` par layer | refus sous z12 fait (PoC) ; reste calibrage produit + tests        | ~0,25 j          |
| Layer `pdls`               | dériver `position` (jointure adresse/bâtiment) ou retirer le layer | ~1–2 j           |
| Observabilité / cache      | métriques (temps DB), validation `ETag`/`max-age` en aval          | ~0,5 j           |
| Alignement contrat front   | doc d'API, exemple de consommation, support du Bearer              | ~0,5 j           |
| **Total backend MVT**      |                                                                    | **~3,25–4,75 j** |

> À comparer au coût front (refonte binding MapLibre `vector`), non chiffré dans
> ce spike — à évaluer côté front avant l'arbitrage final d'IS-1264.

---

## 10. Référence PoC

La branche `feat/is-1265-tuiles-vectorielles-mvt` reste vivante après le merge de
ce doc et sert de base à IS-1264. Fichiers concernés :

- `app/controllers/v1/routes/carto_tiles.py` — endpoint MVT typé + protégé, plus
  la route de preview `GET /api/v1/carto/preview`.
- `app/controllers/v1/routes/carto_tiles_preview.html` — page MapLibre standalone
  (exemple de consommation front), servie par le backend pour rester en
  same-origin (pas de CORS).
- `app/controllers/v1/controller.py` — enregistrement des routers (`tags=["carto"]`).

### Setup local du dataset

```bash
# 1. Récupérer le dump (S3 OVH, bucket protégé — credentials requis)
aws s3 cp "s3://ipper-inventaire/ipper-data/dump/<fichier>.sql.gz" \
  app/db/backups/ --profile ipper-ovh \
  --endpoint-url https://s3.gra.io.cloud.ovh.net

# 2. Restaurer
make setup-db
```

### Tester les tuiles visuellement

```bash
make up-back
# Générer un token :
docker exec -e ENVIRONMENT=e2e ipper-backend \
  uv run python -m app.cli.generate_token --email <email>
# Ouvrir http://localhost:8000/api/v1/carto/preview, coller le token,
# choisir un layer. La page est servie par le backend (same-origin), donc
# aucune config CORS n'est nécessaire.
```

---

## 11. Utilitaires réutilisés

- `app/utils/geometry.py` — conversion WKB → GeoJSON (référence du format actuel).
- `app/schemas/geojson.py` — baseline de comparaison.
- `app/constants/geo.py:SRID_WGS_84` (= 4326) — source du `ST_Transform(…, 3857)`.
- `scripts/restore-db.sh` — restauration du dump (via `make setup-db`).

---

## 12. Bench de production (IS-1264)

> Mesures sur l'endpoint **de production** (implémentation IS-1264), qui diffère
> du PoC : layers réduits à `sites` + `batiments`, **filtrage organisation
> obligatoire** (`opId` en query param + `authorize()`), property `site_id` sur
> les bâtiments, `Cache-Control: private`, preview HTML supprimée. Dataset :
> dump dev (273 958 sites / 636 344 bâtiments avec géométrie),
> `op_id=217500016` (Paris, 994 sites / 2 619 bâtiments).

### 12.1 Latence HTTP end-to-end (20 requêtes/tuile, à chaud)

| layer     | zoom | tuile     | HTTP | payload   | p50 (ms) | p95 (ms) |
| --------- | ---- | --------- | ---- | --------- | -------- | -------- |
| sites     | 6    | 32/22     | 200  | 39,3 Ko   | 26,3     | 42,6     |
| sites     | 10   | 518/352   | 200  | 137,2 Ko  | 37,6     | 40,0     |
| sites     | 14   | 8299/5636 | 200  | 9,1 Ko    | 16,6     | 19,0     |
| batiments | 6    | 32/22     | 200  | 17,2 Ko   | 25,6     | 28,8     |
| batiments | 10   | 518/352   | 200  | 325,7 Ko  | 44,6     | 48,5     |
| batiments | 14   | 8299/5636 | 200  | 15,0 Ko   | 16,7     | 18,0     |

Headers vérifiés : `Content-Type: application/vnd.mapbox-vector-tile`,
`Cache-Control: private, max-age=86400` (org-scoped → pas de cache partagé),
`ETag` présent.

> 🔑 **Le filtre organisation améliore le bas zoom** : dans le PoC (sans filtre),
> une tuile `sites` z6 pesait **3,56 Mo en 323 ms** (Seq Scan sur toute la
> table). Avec `op_id`, le planner attaque par `ix_site_op_id` (994 lignes) :
> **39 Ko en 26 ms**. Le problème d'explosion à bas zoom disparaît pour les
> layers filtrés par organisation — plus besoin de `minzoom` sur `sites` /
> `batiments`.

### 12.2 Plans d'exécution (`EXPLAIN ANALYZE`, temps PostgreSQL)

| layer     | zoom | plan                                                                  | exec (ms) |
| --------- | ---- | --------------------------------------------------------------------- | --------- |
| sites     | 6    | Bitmap Index Scan `ix_site_op_id` seul (994 lignes)                   | 28,1      |
| sites     | 10   | BitmapAnd `ix_site_op_id` + `idx_site_emprise` (GiST)                 | 23,2      |
| sites     | 14   | BitmapAnd `idx_site_emprise` (GiST, 50 lignes) + `ix_site_op_id`      | 6,1       |
| batiments | 6    | sites de l'OP (`ix_site_op_id`) → `ix_batiment_site_id`               | 15,4      |
| batiments | 10   | sites de l'OP (`ix_site_op_id`) → `ix_batiment_site_id`               | 41,3      |
| batiments | 14   | Index Scan `idx_batiment_emprise` (GiST) → `site_pkey` (EXISTS)       | 19,3      |

Le planner combine systématiquement l'index GiST sur `emprise` et les index
B-tree (`ix_site_op_id`, `ix_batiment_site_id`) selon la sélectivité : GiST
d'abord aux zooms élevés (peu de features dans la tuile), filtre OP d'abord aux
zooms bas (peu de features dans l'organisation). Aucun Seq Scan sur l'ensemble
des scénarios.

> Les index GiST `idx_site_emprise` / `idx_batiment_emprise` sont désormais créés
> par la migration `2026_06_11_0900_add_gist_indexes_on_emprise.py`
> (`IF NOT EXISTS` — ils existaient manuellement sur certains environnements
> depuis le spike).

### 12.3 Conclusion

Aux zooms d'interaction (z10–z14), chaque tuile org-scopée est servie en
**17–45 ms p50** pour **9–326 Ko**, plans 100 % indexés. À comparer à la
baseline GeoJSON (§5) : 446 ms et 2,29 Mo pour le même OP. ✅ Prêt pour
l'intégration front.
