# DJU — Ajustement climatique des consommations (méthode OPERAT)

> **Pour qui** : équipe IPPER (back, data), PO. Document de conception, aucun code écrit.
> **Pourquoi** : relativiser les consommations d'énergie des bâtiments par rapport à la rigueur
> du climat, avec la méthode réglementaire du dispositif Éco Énergie Tertiaire (OPERAT), pour
> justifier une hausse ou une baisse d'une année sur l'autre.
> **Statut** : sources vérifiées et données Météo-France mesurées le 2026-10-14 ; le fichier des
> stations est produit avec les normales et les réels mensuels ; décisions du 2026-10-14 : repli
> des deux postes manquants, flags front, tout côté IPPER en trois temps (§ 9).

|                        |                                                                                              |
| ---------------------- | -------------------------------------------------------------------------------------------- |
| **Branche**            | `doc/is-1988-dju-ajustement-climatique`                                                      |
| **Fichiers produits**  | [`app/db/data/dju/stations_meteo_annexe3.xlsx`](../app/db/data/dju/stations_meteo_annexe3.xlsx) (feuilles `stations`, `dju_normale`, `dju_mensuel`, `colonnes`), [`scripts/dju/rapprochement_station.py`](../scripts/dju/rapprochement_station.py) |
| **Base réglementaire** | arrêté du 10 avril 2020, article 5 et annexe III, dans leur rédaction en vigueur (VA VI)      |
| **Source météo**       | Météo-France, « Données climatologiques de base — quotidiennes », Licence Ouverte 2.0        |
| **Documents liés**     | `docs/mcd_cible_v1.md` (modèle IPPER), `docs/data-diff-external-applier.md` (applicateur des data_diff externes) |

---

## 1. En bref

> Exploitation, vérification et reprise à froid : [`dju-exploitation.md`](dju-exploitation.md).

- OPERAT ajuste une consommation de chauffage par le rapport entre les degrés-jours d'une
  **normale** (moyenne 2001-2020) et les degrés-jours **réels** de l'année, mesurés à **une
  station Météo-France par zone de département** (annexe III). Même logique pour le
  refroidissement.
- Tout ce qu'il faut est public : la liste des stations de l'annexe III donne directement le
  **numéro de poste Météo-France**, et les températures quotidiennes de ces postes sont dans les
  fichiers ouverts de Météo-France. Le rapprochement est fait (§ 4) : 166 stations sur 168 sont
  actives, 2 sont à traiter à la main.
- Le travail se découpe en un **chargement initial** (stations, normale figée, années passées),
  un **job mensuel** (degrés-jours des derniers mois, contrôle de vivacité des stations) et un
  **job annuel** (réconciliation au changement de fichiers Météo-France). § 8.
  **Décision du 2026-10-14** : tout est de la responsabilité de l'équipe IPPER (l'équipe data a
  décliné). **Décisions des 2026-10-15 et 16** : cette PR livre tout le côté IPPER (calcul,
  tables, chargement, affectation des sites, facteurs d'ajustement, exposition dans l'API) et la
  tâche Procrastinate mensuelle `refresh_dju` qui rafraîchit les réels, réconcilie l'année passée
  et s'amorce seule au premier démarrage du worker. § 8, § 9.
- Trois cas d'évolution d'une station sont à prévoir dès le départ : **fermeture**,
  **remplacement sous un nouveau numéro**, **nouvel arrêté**. § 6.
- Deux prérequis traités dans la même PR : marquer la périodicité des lignes de
  `consommation_pdl` (les totaux annuels importés sont stockés en `mois = 1` sur les PDL
  fictifs de l'équipe data, reconnus par `pdl.source = operat` : la migration pose cette source
  sur les PDL à identifiant UUID, et marque `annuelle` leurs lignes de janvier sans auteur de
  saisie ni fournisseur API ; une ligne
  `annuelle` compte pour ses douze mois dans le statut de l'agrégation annuelle, et la vue
  mensuelle l'expose avec sa `periodicite` pour que le front ne la trace pas comme un mois de
  janvier) et convertir les livraisons hors réseau en kWh. § 7.3.

## 2. Les notions, en bref

**Degré-jour (DJ).** Pour un jour et un lieu, l'écart entre une température de référence
S = 18 °C et la température du jour. Sommés sur un mois ou une année, les DJ mesurent la rigueur
de la période : plus il a fait froid, plus les DJ de chauffage sont élevés.

**Méthode « des professionnels de l'énergie »** (annexe III), à partir de la minimale Tmin et de
la maximale Tmax du jour, Tmoy = (Tmin + Tmax) / 2 :

```
Chauffage (DJch)                          Refroidissement (DJfr)
  si S > Tmax        : DJ = S − Tmoy        si S > Tmax        : DJ = 0
  si S ≤ Tmin        : DJ = 0               si S ≤ Tmin        : DJ = Tmoy − S
  si Tmin < S ≤ Tmax : DJ = (S − Tmin) ×    si Tmin < S ≤ Tmax : DJ = (Tmax − S) ×
                       [0,08 + 0,42 × (S − Tmin) / (Tmax − Tmin)]   [0,08 + 0,42 × (Tmax − S) / (Tmax − Tmin)]
```

Elle diffère de la méthode simplifiée Météo-France (Tmoy − S) uniquement en intersaison, quand
18 °C tombe entre Tmin et Tmax. Elle diffère aussi des DJU du SDES (base 17 °C, pondération par
commune) : les deux ne sont pas comparables, on suit OPERAT.

**Normale.** Moyenne, mois par mois, des DJ d'une station sur 2001-2020. Elle est **figée** : c'est
la référence par rapport à laquelle chaque année est jugée. Si la moyenne vaut 0 (refroidissement
en montagne, chauffage outre-mer), l'arrêté la remplace par 1.

**Ajustement** (article 5). Pour la part chauffage d'une consommation annuelle :

```
Cajust = Cchauffage × max(−0,5 ; min( (DJmoy − DJn) / DJn ; 1 ))
```

DJmoy = normale annuelle, DJn = DJ réels de l'année. Si la part chauffage est inconnue, l'arrêté
l'estime à partir d'un coefficient par catégorie d'activité (`Coeffch × DJch_n`, plafonné à 1).
Le mapping usages IPPER → catégories OPERAT est traité à part (artefact PO).

## 3. Les données Météo-France

Jeu de données data.gouv `donnees-climatologiques-de-base-quotidiennes` (628 ressources),
fichiers hébergés sur `https://meteofrance.s3.sbg.io.cloud.ovh.net/data/synchro_ftp/BASE/QUOT/`.
Par département, trois fichiers `RR-T-Vent` (on ignore `autres-parametres` et `avant-1949`) :

| Fichier (2026)                              | Période réelle mesurée      | Mise à jour                  | Rôle pour nous                                   |
| ------------------------------------------- | --------------------------- | ---------------------------- | ------------------------------------------------ |
| `Q_<dep>_previous-1950-2024_RR-T-Vent.csv.gz` | 1950-01-01 → 2024-12-31     | mensuelle (vu : 2026-10-02)  | normale 2001-2020 (figée) + DJ réels 2021-2024    |
| `Q_<dep>_latest-2025-2026_RR-T-Vent.csv.gz`   | 2025-01-01 → J-1 (2026-10-12) | quotidienne (vu : 2026-10-13) | DJ réels de la période en cours                   |

Mesures du 2026-10-14 sur l'Ain : `previous` 967 817 lignes, 100 postes, 9,3 Mo ; `latest` 10 361
lignes, 16 postes actifs, 275 Ko ; le poste d'Ambérieu (01089001) a une série continue de 1950 au
12 octobre 2026 avec Tmin et Tmax renseignées chaque jour.

Points de vigilance, tous vérifiés :

- **La fenêtre glisse chaque année.** En 2025 les fichiers s'appelaient `previous-1950-2023` et
  `latest-2024-2025`. Les scripts découvrent les fichiers par l'API data.gouv et le motif
  `previous-` / `latest-`, jamais par une année en dur ; au basculement, une année passe d'un
  fichier à l'autre.
- **Les valeurs récentes sont provisoires.** Le contrôle climatologique de Météo-France valide ou
  corrige a posteriori ; `latest` est régénéré chaque jour (nouveau jour + corrections) et
  `previous` chaque mois (corrections résiduelles). Les mois récents sont donc à recalculer, la
  normale 2001-2020 ne bouge plus de façon significative.
- **Colonnes utiles** : `NUM_POSTE`, `NOM_USUEL`, `LAT`, `LON`, `ALTI`, `AAAAMMJJ`, `TN`, `TX`.
  `TM` (moyenne) est vide sur 6 % des lignes récentes de l'Ain : on n'en a pas besoin, OPERAT
  part de TN et TX.
- **Toutes les stations du département sont dans le fichier** (2 397 postes actifs dans les
  105 fichiers `latest`). On ne lit que les lignes des postes de l'annexe III.
- Licence Ouverte 2.0 : réutilisation libre avec mention de la source.

## 4. Les stations de l'annexe III et leur rapprochement

L'annexe III (version en vigueur depuis le 7 septembre 2025, tableau remplacé par l'arrêté du
1er août 2025) liste **168 lignes** pour 101 départements, avec huit colonnes :

| Colonne annexe            | Contenu                                                       | Exemple (Ain)        |
| ------------------------- | ------------------------------------------------------------- | -------------------- |
| `Com Part Géomorphologie` | partie du département couverte (vide = station par défaut)    | vide / `Altitude`    |
| `Numéro`                  | **numéro de poste Météo-France**, sans le zéro de tête        | `1089001`            |
| `Stat_Meteo_Dep`          | nom de la station                                             | `Ambérieu-en-Bugey`  |
| `Départ`                  | département                                                   | `01`                 |
| `Alt_Stat_Meteo`          | altitude (m)                                                  | `251`                |
| `Lat`, `Long`             | coordonnées (virgule décimale)                                | `45,976` / `5,329`   |
| `Zclim`                   | zone climatique réglementaire (H1a…H3) ou nom du DROM         | `H1c`                |

Le `Numéro` est le `NUM_POSTE` Météo-France complété à 8 chiffres : code INSEE de la commune du
poste (5 chiffres, `01089` = Château-Gaillard, commune de la base aérienne d'Ambérieu) suivi d'un
ordre sur 3 chiffres. Une station ne peut donc pas « changer de département » : le département
est dans son identifiant.

Valeurs de `Com Part` : 99 lignes vides (station par défaut du département), 31 `Altitude`,
14 `Littoral`, 4 `Intérieur`, et quelques libellés isolés (`Référence`, `Vallée`,
`Moyenne altitude`, `Altitude (800-1200)`, `Altitude (>1200)`, `Arrière Pays`…). Plusieurs
départements partagent une station : 92 utilise Paris-Montsouris (75), 94 utilise Orly (91),
93 utilise Roissy (95).

### 4.1 Résultat du rapprochement (2026-10-14)

Chaque numéro a été cherché dans les 105 fichiers `latest` puis dans les fichiers `previous` :

- **166 postes actifs** (mesures jusqu'au 12 octobre 2026, Tmin/Tmax présentes) ;
- **2 postes remplacés** (décision du 2026-10-14), premiers cas du § 6. Les postes de repli sont
  des lignes à part entière du fichier (`origine = repli`) et la ligne de l'annexe reste, avec
  `station_remplacee = VRAI` et `remplacee_par` renseigné, pour que le front puisse afficher
  qu'une station de substitution a servi :
  - `65075001` Bazus-Aure (65, `Altitude (800-1200)`) : poste fermé, dernière mesure le
    5 avril 2023. Remplacé par Arreau-Bordères `65031005` (720 m, même vallée, ouvert en 2022,
    mesures jusqu'au 30 septembre 2026). Cas 2 du § 6 : la **normale reste celle de Bazus-Aure**
    (17 années complètes, `partielle`), les **DJ réels viennent d'Arreau** à partir de 2023 ;
    Arreau n'a donc pas de normale propre (`insuffisante` par construction) ;
  - `81192005` Murat-sur-Vèbre (81, `Altitude`) : numéro inconnu de l'open data. Le poste
    `81192002` du même nom (975 m) a fermé en juillet 2002. Remplacé par Lacaune `81124001`
    (811 m, série continue de 1950 à aujourd'hui) ;
- **couverture de la normale 2001-2020** : 134 postes ont 20 années complètes (≥ 360 jours avec
  Tmin et Tmax). 34 ont au moins une année incomplète, presque toujours parce que le poste a
  ouvert après 2001 (Sutrieu 2003, Chamrousse 2003, Loudervielle 2004, Château-d'Olonne 2004…).
  Quatre sont sous 10 années complètes : Larrau-Iraty (8), Capesterre (5), Saint-Claude Matouba
  (6) et Murat-sur-Vèbre (0). Le fichier porte le résultat dans `statut_normale`
  (`complete` / `partielle` / `insuffisante`), flag à remonter jusqu'au front (§ 8.1) ;
- **écarts entre l'annexe et Météo-France** : noms abrégés côté Météo-France (`ST QUENTIN`,
  `VATRY-AERO`, `GONNEVILLE` pour Cherbourg-Maupertus), altitudes différentes de quelques mètres
  à 200 m (Capesterre : 28 m dans l'annexe, 253 m chez Météo-France), coordonnées fausses dans
  l'annexe pour une dizaine de lignes (Saint-Nicolas (03) porte les coordonnées de Sutrieu (01),
  Château-d'Olonne a une longitude de signe inversé). **Le numéro fait foi**, les coordonnées et
  l'altitude retenues sont celles de Météo-France.

Le classeur [`app/db/data/dju/stations_meteo_annexe3.xlsx`](../app/db/data/dju/stations_meteo_annexe3.xlsx) est le
résultat, en quatre feuilles :

| Feuille       | Contenu                                                                    | Lignes |
| ------------- | -------------------------------------------------------------------------- | -----: |
| `stations`    | une ligne par ligne de l'annexe plus une par poste de repli, statut et flags | 170 |
| `dju_normale` | normale mensuelle de chaque station (`numero_poste`, `mois`, `djch`, `djfr`, `nb_annees`), sur les années complètes 2001-2020, absente pour les postes `insuffisante` | 1 956 |
| `dju_mensuel` | DJ réels de chaque mois depuis janvier 2021 jusqu'au dernier jour publié (`djch`, `djfr`, `nb_jours`, `jours_du_mois`, `complet`, `source_fichier`) | 11 623 (au 2026-10-14) |
| `colonnes`    | signification de chaque colonne des trois feuilles                         |        |

`dju_normale` et `dju_mensuel` sont les deux tables du § 7, prêtes à charger, avec une ligne par
station : Paris-Montsouris (75 et 92) et Orly (91 et 94) ont deux lignes dans `stations`, qui
suit l'annexe, mais une seule série de degrés-jours. Le chargement de `station_meteo` dédoublonne
sur `numero_poste` ; le lien département → station relève de la règle d'affectation (§ 5). Les
colonnes de `stations` qui comptent pour la suite :

| Colonne                        | Origine                                                       |
| ------------------------------ | ------------------------------------------------------------- |
| `numero_poste`                 | annexe III, complété à 8 chiffres                             |
| `origine`                      | `annexe_iii` ou `repli` (poste ajouté à la main)              |
| `departement`, `nom_annexe`, `zone_climatique`, `com_part`, `altitude_annexe` | annexe III, tels quels |
| `nom_meteo_france`, `altitude_meteo_france`, `lat_meteo_france`, `lon_meteo_france` | fichiers Météo-France |
| `statut_poste`                 | `active` / `ferme` / `introuvable`                            |
| `derniere_mesure`              | dernier jour présent                                          |
| `station_remplacee`, `remplacee_par` | **flag** : ce poste renvoie vers un poste de repli (§ 6) |
| `annees_completes_2001_2020`, `annees_incompletes` | années de la normale ayant ≥ 360 jours avec Tmin et Tmax, et détail des autres |
| `statut_normale`               | **flag** : `complete` (20 ans) / `partielle` (10 à 19) / `insuffisante` (< 10, pas de normale) |
| `djch_normale_annuelle`, `djfr_normale_annuelle` | somme des 12 normales mensuelles de `dju_normale`, chiffre de contrôle |
| `djch_2021` … `djch_2024`      | DJ chauffage réels, pour contrôle                             |
| `version_arrete`               | version de l'annexe III dont la ligne découle                 |
| `commentaire`                  | anomalies relevées et décisions                               |

C'est un fichier de référence versionné : il porte la version d'arrêté dont il découle et il n'est
modifié qu'à la main, après vérification (§ 6). Le chargement en base part de ce fichier.
Les colonnes calculées (`statut_*`, `derniere_mesure`, `annees_*`, `dj*`) sont là pour la revue
et sont recalculées par le chargement ; elles ne sont pas la vérité en base. Les deux flags
(`station_remplacee`, `statut_normale`) sont eux reportés en base et exposés par l'API, pour
que le front explique à l'utilisateur pourquoi un ajustement est marqué approximatif ou absent.

## 5. Affecter une station à un bâtiment

L'arrêté ne dit pas comment choisir quand un département a plusieurs stations ; la colonne
`Com Part` donne l'intention : une station par défaut, et des stations pour le littoral, l'intérieur
ou l'altitude (avec des bandes 800-1200 m et > 1200 m en Isère et dans les Hautes-Pyrénées).
Proposition, à valider avec les PO :

1. le site doit avoir un point représentatif : un point de son emprise, sinon la position de
   son adresse BAN principale. Sans l'un ni l'autre (parcelles seules, adresse manuelle), pas de
   station et pas de facteur, même dans un département à station unique : le bloc `ajustement`
   dit `site_non_localise` pour inciter l'utilisateur à localiser le site plutôt que de lui
   donner une station qui pourrait ne pas le représenter ;
2. département = celui de la commune du site (code INSEE de l'adresse BAN, sinon préfixe de la
   première référence cadastrale) ; les codes d'arrondissement de Paris, Lyon et Marseille
   sont ramenés à la commune (`13201`-`13216` → `13055`, etc.), c'est le code que porte la
   liste loi littoral ;
3. si le département n'a qu'une station : celle-là ;
4. commune maritime (classée `Mer` ou `Estuaire` dans la liste loi littoral) et station
   `Littoral` existante : la station `Littoral` ;
5. une seule station non littorale : celle-là ;
6. altitude connue : parmi les stations non littorales du département, celle dont l'altitude
   est la plus proche de celle du bâtiment. Les libellés `Altitude`, `Moyenne altitude`,
   `Vallée`, `Intérieur` de l'annexe n'interviennent pas : l'altitude de la station porte la
   même information, sans seuil à choisir ;
7. altitude inconnue (l'IGN n'a pas de donnée pour le point) et plusieurs stations non
   littorales : pas de station (`site_sans_station`) plutôt qu'une station par défaut ;
8. l'altitude du bâtiment vient d'un point de l'emprise via le service altimétrique IGN,
   calculée une fois et stockée ; la liste des communes littorales vient de la liste officielle
   « loi littoral » (§ 5.1).

Le résultat est stocké sur le site (`station_meteo_id`), recalculable, et affiché pour que
l'utilisateur comprenne quelle station a servi.

### 5.1 Les deux sources, vérifiées le 2026-10-14

**Altitude : service altimétrique de la Géoplateforme IGN**, `data.geopf.fr/altimetrie/1.0/calcul/alti/rest/elevation.json`,
paramètres `lon`, `lat` (listes séparées par `|`), `resource=ign_rge_alti_wld`, `zonly=true`.
Ouvert, sans clé, 5 requêtes par seconde par IP ; la documentation annonce 5 000 points par
requête mais les points passent dans l'URL, que le service refuse au-delà d'environ 8 Ko
(mesuré le 2026-10-16 : `414` à 350 points sur 6 décimales, `400` à 500 points en précision
complète), d'où des lots de 200 points arrondis à 6 décimales. Couvre la
métropole et les DROM (vérifié sur Pointe-à-Pitre, Saint-Denis de La Réunion, Mamoudzou).
Mesuré : 13 points en 0,9 s ; Chamrousse rend 1 732 m pour une station Météo-France à 1 730 m,
Montsouris 76 m pour 75 m. Un point hors couverture rend `-99999`. Le point envoyé est
`ST_PointOnSurface(emprise)`, qui est toujours dans l'emprise, et non le centroïde, qui peut
tomber hors d'une emprise en L ou en plusieurs morceaux.

D'où vient l'emprise : `site.emprise` est, dans `ipper-data`, l'union des parcelles cadastrales
sur lesquelles sont posés les bâtiments du site (référentiel `parcelle`, issu du cadastre) ;
`batiment.emprise` est l'emprise RNB du bâtiment (référentiel `rnb`, issu du Répertoire
national des bâtiments, lui-même construit sur la BD TOPO IGN et le cadastre). Pour l'altitude
d'un site, le point représentatif de l'emprise du site suffit : une parcelle et son bâtiment sont
à la même altitude à quelques mètres près.

**Communes littorales : liste officielle « Listes des communes de la loi littoral »** (ministère
de la Transition écologique / Observatoire des territoires, référencée sur data.gouv.fr, jeu
`communes-de-la-loi-littoral-30383009`). L'URL d'origine répond 404 depuis juin 2026 ; la
copie utilisée vient de l'Internet Archive (snapshot du 2017-09-24), 1 212 communes classées
`Mer` (975), `Lac` (150) ou `Estuaire` (87). Elle est versionnée dans
[`app/db/data/dju/communes_loi_littoral.xlsx`](../app/db/data/dju/communes_loi_littoral.xlsx) avec sa
provenance. Seules `Mer` et `Estuaire` comptent pour la station Littoral : les communes `Lac`
(Serre-Ponçon, Annecy, Léman…) sont en montagne. Limite : codes INSEE de 2017, les fusions de
communes postérieures ne sont pas reportées, à rapprocher du COG courant au chargement.

Le script [`scripts/dju/altitude_site.py`](../scripts/dju/altitude_site.py) applique la règle à une
liste de sites (CSV issu des requêtes ci-dessous) et produit un classeur de contrôle : altitude,
commune littorale ou non, station retenue et règle appliquée.

### 5.2 Côté IPPER

Le script est un banc d'essai ; sa logique se transpose en service : altitude d'un point via l'IGN,
choix de la station depuis `station_meteo` et la liste des communes littorales, stockage sur le
site de la station retenue, de l'altitude et de la date de calcul. Le calcul se déclenche à la
création d'un site et à chaque changement d'emprise ou d'adresse principale, en tâche
Procrastinate hors du chemin HTTP (l'appel IGN est un appel externe), et une commande de
rattrapage traite le stock existant par lots de 200 points à 5 requêtes par seconde. Le script
garde un rôle de contrôle : rejouer la règle sur un échantillon après un nouvel arrêté ou une
nouvelle liste littorale, et comparer avec la base.

### 5.3 Test sur 126 sites de production (2026-10-14)

Trois extraits de la base de production : 46 sites de Vincennes, 50 sites tirés dans 33 communes
de montagne, 30 sites de 9 communes côtières. Les 126 ont reçu une altitude IGN (Vincennes de
48 à 64 m ; montagne de 610 à 3 501 m, le refuge des Grands Mulets ; côte de 3 à 105 m).

- Vincennes : les 46 sur Orly, seule station du Val-de-Marne.
- Côte : La Rochelle, Toulon, Les Sables, Brest, Dunkerque et Bastia sur leur station
  littorale ; Nice sur Nice (station par défaut du 06, elle-même côtière) ; Montpellier sur
  Montpellier, la commune n'étant pas dans la liste loi littoral.
- Montagne : Chamonix, Megève, Morzine sur Évian (725 m, `Moyenne altitude`) et les refuges
  au-dessus de 1 500 m sur Le Plenay ; Briançon sur Villar-Saint-Pancrace ; Tignes, Valloire et
  Les Arcs sur le Col des Saisies ; Pontarlier sur Pontarlier ; Bagnères-de-Luchon sur Luchon ;
  Luz-Saint-Sauveur sur Arreau-Bordères, le repli de Bazus-Aure.

Deux versions de la règle ont été essayées. La première déclenchait les stations d'altitude à
partir de 800 m : elle envoyait Bagnères-de-Luchon (626 m) sur Toulouse alors que l'annexe a une
station à Luchon (618 m), et Luz-Saint-Sauveur (728 m) sur Tarbes. La règle retenue, « la plus
proche en altitude hors littoral », corrige ces cas sans seuil. Sa limite connue : un site à
mi-pente entre deux stations (Grasse à 333 m entre Nice à 2 m et Tende à 636 m) tombe d'un
côté ou de l'autre ; l'erreur est inévitable avec deux ou trois stations par département, et
le flag de la station retenue permet de l'expliquer. La règle « Littoral » est conservée : dans
les 18 départements qui en ont une, la station littorale et la station d'intérieur ont des
altitudes voisines mais des normales qui diffèrent de 11 % en médiane (Toulon contre Le Luc :
38 %, Biscarrosse contre Mont-de-Marsan : 24 %), soit l'ordre de grandeur de l'ajustement
lui-même ; l'altitude seule ne peut pas les distinguer.

## 6. Les trois cas d'évolution d'une station

Le rapprochement est un travail **unique**, pas annuel : la liste ne bouge que par arrêté. Ce qui
bouge, c'est la vie des postes Météo-France. Trois cas, et un seul endroit pour les détecter : le
job mensuel, qui passe déjà sur chaque station suivie.

| Cas | Symptôme dans les données | Détection | Action |
| --- | --- | --- | --- |
| **1. Fermeture d'un poste** | le numéro disparaît du fichier `latest`, ou n'a plus aucun jour sur le mois, ou Tmin/Tmax manquent sur plus de 5 % des jours | job mensuel : alerte nommant le département et le poste, aucun DJ partiel écrit pour ce mois | choisir une station de repli dans le même département (par défaut : la station par défaut du département), la dater dans le fichier de référence (`remplace_le`, `remplacee_par`), recharger |
| **2. Remplacement sous un nouveau numéro** (poste déplacé de quelques centaines de mètres, renuméroté) | comme le cas 1, mais un poste de même nom usuel et de coordonnées voisines apparaît dans `latest` | job mensuel : même alerte, enrichie de la liste des postes à moins de 3 km de même nom | rattacher le nouveau numéro à la ligne de l'annexe (`remplacee_par`) ; la normale 2001-2020 reste calculée sur l'ancien numéro (la réglementation ne la recalcule pas), les DJ réels passent sur le nouveau. Exemple : Bazus-Aure → Arreau-Bordères (§ 4.1) |
| **3. Nouvel arrêté** (ligne ajoutée, station désignée changée, altitude corrigée) | rien dans les données : c'est de la veille réglementaire | manuelle (Légifrance, tableau de l'annexe III) | nouvelle version du fichier de référence avec `version_arrete`, rechargement ; les sites concernés sont réaffectés et leurs ajustements recalculés |

Deux cas qui n'existent pas, à ne pas coder : une station qui change de département (impossible,
le département est dans le numéro) et une normale qui dérive (elle est figée ; on ne la recalcule
que sur décision explicite, par exemple si OPERAT change de période de référence).

## 7. Schéma de données

**Décision du 2026-10-15 : dans la base IPPER, schéma `public`, sans préfixe.** Alembic sait
gérer un second schéma (`include_schemas`, `__table_args__ = {"schema": …}`, `CREATE SCHEMA`
dans une migration) mais ce dépôt ne l'a jamais fait : `env.py` ne le configure pas, aucun modèle
ne le déclare, Procrastinate lui-même est dans `public`. Le gain serait nul tant que les tables
vivent dans la base IPPER, et `referentiel` est déjà le nom du schéma de la base référentielle
externe (le schéma des données que l'applier `data_diff` alimente) : un `referentiel.station_meteo`
dans deux bases différentes prêterait à confusion. Une migration future vers la base
référentielle est un déplacement de données, quel que soit le schéma d'origine.

Quatre tables de référentiel (stations, leurs départements, normale, réels mensuels), la liste
des communes littorales, trois colonnes sur `site`, une table de facteurs d'ajustement. Les
**coefficients OPERAT par catégorie** (Coeffch, Coefffr, par arrêté) et le **mapping usages
IPPER → catégories OPERAT** sont dans `app/constants/operat.py`, les **coefficients de conversion
en kWh** dans `app/constants/energie.py` : constantes Python versionnées avec le code, chargées en
mémoire, sans migration à chaque arrêté (même choix que les autres enums du projet, validés en
Python et non en base). Les formules sont dans `app/utils/dju.py`, seule implémentation, importée
aussi par le script `scripts/dju/rapprochement_station.py`.

```mermaid
erDiagram
    station_meteo {
        string numero_poste PK "8 chiffres, NUM_POSTE Meteo-France"
        string nom_annexe
        string nom_meteo_france
        string zone_climatique "H1a..H3 ou DROM"
        string com_part "vide, Altitude, Littoral, Interieur..."
        int altitude_m
        geometry(Point) position
        string version_arrete "ex. VA VI 2025-08-01"
        string origine "annexe_iii ou repli"
        date date_active_depuis
        date date_active_jusqua "null si active"
        bool est_remplacee "flag front : poste remplace"
        string remplacee_par_id FK "numero_poste de repli (cas 1 et 2)"
        string statut_normale "flag front : complete, partielle, insuffisante"
        timestamp verifiee_at "dernier contrôle de vivacité"
    }
    station_meteo_departement {
        string station_meteo_id PK, FK
        string departement PK "01..95, 2A, 2B, 971..976 ; Montsouris et Orly en servent deux"
    }
    dju_normale {
        string station_meteo_id PK, FK
        int mois PK "1..12"
        numeric djch "moyenne 2001-2020"
        numeric djfr
        string periode_reference "2001-2020"
        int nombre_annees "années complètes utilisées"
        timestamp calculee_at
    }
    dju_mensuel {
        string station_meteo_id PK, FK
        int annee PK
        int mois PK
        numeric djch
        numeric djfr
        int nombre_jours "jours avec Tmin et Tmax"
        bool est_complet "nombre_jours = jours du mois"
        string source_fichier "previous-1950-2024 ou latest-2025-2026"
        timestamp calcule_at
    }
    site {
        uuid id PK
        string station_meteo_id FK
        int altitude_m "centroïde emprise, IGN"
        timestamp station_affectee_at
    }
    ajustement_climatique {
        uuid id PK
        uuid site_id FK
        int annee
        int mois "1..12, null = annee entiere (import OPERAT)"
        string station_meteo_id FK "station utilisee au calcul"
        numeric djch_reel
        numeric djch_normale
        numeric djfr_reel
        numeric djfr_normale
        numeric ecart_chauffage "borne [-0.5 ; 1]"
        numeric ecart_refroidissement "borne [-0.5 ; 1]"
        numeric part_chauffage "min(1, Coeffch x DJch normale annuelle)"
        numeric part_refroidissement "min(1, Coefffr x DJfr normale annuelle)"
        numeric part_surface_chauffee "surface chauffee / surface plancher du site"
        numeric part_surface_refroidie "surface refroidie / surface plancher du site"
        numeric facteur "conso ajustee = conso x facteur"
        string methode "calcul_dju ou operat_import"
        bool est_complet "mois clos et DJ complets"
        string version_coefficients "arrete des coefficients"
        timestamp calcule_at
    }
    batiment {
        uuid id PK
        uuid site_id FK
        float surface_plancher
        float surface_chauffee
        float surface_refroidie "nouvelle colonne, <= surface_plancher"
        bool est_chauffe_refroidi
    }
    station_meteo ||--o{ station_meteo_departement : "departements servis"
    station_meteo ||--o{ dju_normale : "normale figee"
    station_meteo ||--o{ dju_mensuel : "DJ reels"
    station_meteo ||--o{ site : "affectation"
    site ||--o{ ajustement_climatique : "facteur par mois"
    site ||--o{ batiment : "surfaces"
```

`ajustement_climatique` porte un **facteur**, pas une consommation : la donnée brute reste dans
`consommation_pdl` et `livraison_pdl`, et la consommation ajustée se lit `brute × facteur`. Unicité
sur `(site_id, annee, mois)` avec `NULLS NOT DISTINCT` (une seule ligne annuelle par site et par
an).

```
facteur = 1 + part_surface_chauffee × part_chauffage × ecart_chauffage
            + part_surface_refroidie × part_refroidissement × ecart_refroidissement
```

- `ecart_*` = max(−0,5 ; min((DJ normale − DJ réel) / DJ réel ; 1)), du mois ou de l'année ;
- `part_chauffage` est la part chauffage estimée par l'arrêté quand elle est inconnue (toujours le
  cas aujourd'hui) : `Coeffch × DJch_n` plafonné à 1, donc propre à la catégorie **et** à la
  station ;
- `part_surface_*` : calculées dès maintenant depuis les bâtiments du site, avec la nouvelle
  colonne `batiment.surface_refroidie` (même contrainte que `surface_chauffee` : ≤
  `surface_plancher`). Par bâtiment, surface chauffée effective = `surface_chauffee` si
  renseignée, sinon `surface_plancher` sauf si `est_chauffe_refroidi` est faux (0). Un flag
  null (« non précisé ») ou oui sans surface chauffée compte donc toute la surface plancher et
  marque le bloc `ajustement` `estApproximatif` (**décision du 2026-12-07, confirmée par Antoine le
  2026-12-08** : oui → surface déclarée, sinon toute la surface plancher en approximatif ; non
  précisé → toute la surface plancher en approximatif ; non → 0 ; elle remplace celle du 2026-10-15
  où null valait non). Un site dont tous les bâtiments sont déclarés non chauffés, avec ou sans
  surface plancher, sort de l'ajustement (`site_sans_surface_chauffee`, Antoine, 2026-12-08) ; surface
  refroidie effective = `surface_refroidie` si renseignée, sinon la surface chauffée effective
  (**décision du 2026-10-15** : refroidie = chauffée par défaut). Part du site = somme des
  surfaces effectives / somme des `surface_plancher` des bâtiments qui en ont une ; un bâtiment
  sans surface plancher ne compte pas et rend les parts approximatives (**décision du 2026-12-10,
  « souple avec signal »** : le site reste ajusté sur ses bâtiments connus, `estApproximatif`
  dit qu'il en manque) ; aucun bâtiment avec surface → 1 (tout le site, et `estApproximatif`). Les deux parts sont stockées sur la ligne pour que le facteur
  reste lisible et rejouable ;
- `methode = operat_import` : ligne annuelle (`mois` null) fournie par l'export de l'équipe data
  pour les sites venus d'OPERAT, `facteur = conso_ajustee_climat / conso` de l'export, colonnes DJ
  nulles ;
- la ligne est **rejouable** : un changement de station, de normale, de coefficients ou une
  révision des DJ réels (Météo-France révise trois mois en arrière) recalcule les lignes
  concernées, `calcule_le` et `version_coefficients` disent avec quoi.

### 7.1 Où la consommation ajustée apparaît

Le facteur est une propriété du **site** (station et catégorie d'usage sont des attributs du
site), la consommation est portée par le **PDL** et répartie sur les sites par `distribution_pdl`.
Les vues actuelles restent, chaque valeur gagne sa jumelle ajustée, jamais à la place de la brute :

| Vue | Aujourd'hui | Avec l'ajustement |
| --- | --- | --- |
| PDL, mensuel et annuel (`/consommations-pdl/mensuelles`, `/annuelles`, KPI) | `consommationFinale` du PDL | `consommationAjustee` = brute × facteur du site de rattachement ; PDL réparti sur plusieurs sites : facteur pondéré par les taux de répartition (parts à 0 % ignorées ; un site sans catégorie OPERAT ou sans surface chauffée pèse 1, sa part n'est pas ajustée ; un site non localisé, sans station ou sans normale exploitable bloque le PDL entier avec son motif) |
| Site (`/sites/{id}/consommations-pdl/…`, `/consommations`) | chaque PDL proraté par son taux, agrégation entre PDL laissée au front | même champ sur chaque PDL proraté ; le facteur étant celui du site, la somme des ajustées est l'ajustée de la somme, le front agrège comme aujourd'hui |
| Livraisons hors réseau (`/livraisons-pdl`, `/annuelles`, `/sites/{id}/livraisons-pdl/…`, `/consommations`) | `quantiteLivree`, `quantite` par mois et par an | `quantiteAjustee` = livraison × facteur **du mois de livraison**, sommées par mois et par an ; `quantiteKwhAjustee` sur la valeur convertie en kWh (ajout du 2026-11-13, IS-2112) ; une année sans livraison vaut `0.0` sur un site ajustable, jamais `null` |
| Organisme public | pas de vue ; stats partenaire (`stats/intensite`) | rien de nouveau dans cette PR ; les stats pourront joindre `ajustement_climatique` |

Chaque valeur ajustée est accompagnée d'un bloc `ajustement` (schéma `AjustementSchema`) :
`facteur`, `motifAbsence`, `estComplet`, `estApproximatif` (part chauffée estimée faute de surface
déclarée : un bâtiment sans surface plancher, ou un bâtiment avec surface plancher sans surface
chauffée déclarée, statut oui ou « non précisé », compté chauffé en entier), `stationMeteoId`,
`stationNom`, `statutNormale`, `estStationRemplacee`, et les degrés-jours de la période dès qu'une ligne de facteur existe :
`djuChauffageReel`, `djuChauffageNormale`, `djuRefroidissementReel`, `djuRefroidissementNormale`
(ceux du site majoritaire pour un PDL réparti), pour que le front explique l'écart d'un mois à
l'autre. Depuis IS-2260 et IS-2261 (2026-12-11), le bloc porte aussi :

- `recalculEnCours` : un job `refresh_site_climat` du site (ou de l'un des sites du PDL) est
  `todo` ou `doing` dans `procrastinate_jobs` ; le facteur ou le motif peuvent être périmés. Sans
  facteur, `motifAbsence` vaut `recalcul_en_cours` à la place du motif périmé (le motif est dérivé
  d'un site qui vient de changer, le job peut produire un facteur) ; avec un facteur, l'ancien
  facteur est servi et seul le booléen avertit. Un job `failed` ne laisse pas l'état à vrai.
  Détection : une requête par réponse sur les verrous des jobs (`app/services/site_climat_job.py`,
  `sites_en_recalcul`), jamais sur leurs arguments.
- `partAjustee` et `sitesNonAjustes`, vues PDL seulement (null dans les vues par site) : part des
  taux de répartition portée par des sites ajustés (0 à 1) et les sites non ajustés avec leur taux
  normalisé et leur motif, qu'ils soient au facteur 1 par construction (usage sans catégorie OPERAT,
  aucune surface chauffée) ou qu'ils bloquent le PDL (non localisé, sans station, normale
  insuffisante). Dès que le PDL n'a pas de facteur, `partAjustee` vaut 0 : PDL bloqué par un site,
  PDL dont tous les sites sont à facteur 1 (motif du site majoritaire, liste complète), site unique
  non ajusté (listé seul avec un taux de 1). Un site unique ajusté donne 1 et une liste vide. La
  formule du facteur pondéré ne change pas.

Le **site** porte son propre état (IS-2262, 2026-12-11), là où l'utilisateur corrige : un bloc
`ajustementClimatique` sur `GET /sites/{id}`, la réponse du `PATCH /sites/{id}` et celle de
`POST /sites/{id}/verifier`, avec `stationMeteoId`, `stationNom`, `statutNormale`,
`estStationRemplacee` (null sans station), `motifAbsence`, `estApproximatif` et `recalculEnCours`.
Le motif est celui du site (`_motif_absence_du_site` : `site_non_localise`, `site_sans_station`,
`usage_non_renseigne`, `usage_sans_categorie`, `normale_insuffisante`,
`site_sans_surface_chauffee`), null quand le site est ajusté ou n'a rien à corriger ; les motifs de
période (`dju_indisponible`, `periode_incomplete`) et de PDL n'y figurent jamais. Le détail le
calcule à la volée sur le site chargé (station, bâtiments, adresse), comme les blocs `ajustement`
des consommations, et recopie ce motif dans son champ `motifAjustement` pour que la réponse n'ait
qu'une valeur (il peut donc y valoir `recalcul_en_cours`, jamais dans la liste). La liste
`GET /sites` lit une copie en cache, `site.motif_ajustement`, que
`compute_site_factors` écrit à chaque recalcul des facteurs, avant même ses sorties précoces : chaque
site porte `motifAjustement` (aussi dans la liste partenaire, contrat 1.5.0) et le filtre
`motifAjustement=<valeur>` restreint les items et `total`, sans requête par site. Le motif stocké et
le motif à la volée sont calculés par la même fonction ; ils ne diffèrent que pour un site modifié
dont le job n'est pas encore passé, et là `recalculEnCours` l'explique (le détail remplace alors le
motif par `recalcul_en_cours`, comme pour un facteur manquant), ou pour un site jamais recalculé, où
le détail est juste et la liste dit null jusqu'au recompute (§ exploitation, « IS-2262 est
déployé »). Un site sans aucune ligne mais sans motif (aucune année de consommation, normale de
moins de douze mois) répond null : rien à corriger côté utilisateur. La `methode` de la ligne (`calcul_dju` ou `operat_import`) reste en base mais n'est pas
exposée tant que l'import OPERAT n'existe pas (lot ultérieur). Mois incomplet, station sans normale ou site sans station →
`consommationAjustee` null et `motifAbsence` explique pourquoi. L'annuel ajusté (`quantiteAjustee`)
est la somme des mois résolus ajustés (« par mois puis par an »), null dès qu'un mois résolu n'a
pas de facteur ; le bloc `ajustement` de l'année porte `estComplet` (douze mois clos et complets),
c'est au front de qualifier de provisoire une année dont il est faux. Les lignes `operat_import`
sont annuelles par nature.

### 7.2 Cycle de vie des sites

Un seul point d'entrée : `recompute_site_computed_fields`, déjà appelé avant commit par toute
mutation de site, de bâtiment ou de RNB (création, modification, import CSV, reconfiguration des
bâtiments). Il y gagne une mise en file d'une tâche Procrastinate `refresh_site_climat(site_id)`
(`queueing_lock` par site, différée de cinq secondes pour passer après le commit de la requête,
hors du chemin HTTP parce que l'altitude est un appel IGN) qui :

1. recalcule l'altitude (un point, un appel IGN) et la station du site ;
2. recalcule toutes les lignes `ajustement_climatique` du site (13 par année, c'est instantané) :
   station, catégorie d'usage, parts de surface sont relues à ce moment-là, et le motif de site
   est mis en cache dans `site.motif_ajustement` (null = ajusté ou rien à corriger).

Une écriture de consommation sur un PDL (saisie, Enedis, chargement en masse) met en file la même
tâche avec `relocate=False` pour chaque site du PDL : l'étape 1 est sautée quand le site a déjà
été localisé (`station_affectee_at` renseigné), seuls les facteurs sont recalculés, l'IGN n'est
pas sollicité. Chaque sorte a sa propre clé de dédoublonnage (`queueing_lock`) pour qu'un job
« facteurs seuls » en attente n'absorbe pas une relocalisation, et un verrou d'exécution
(`lock`) commun par site pour qu'ils ne tournent jamais en même temps.

Tant que le job n'est pas passé, les vues disent `recalculEnCours` (§ 7.1) : les clés de verrou
sont définies dans `app/services/site_climat_job.py`, et `sites_en_recalcul` les cherche dans
`procrastinate_jobs` aux statuts `todo` et `doing`.

Code : `app/services/station_meteo.py` (règle et IGN), `app/services/ajustement_climatique.py`
(facteurs et lecture), `app/services/site_climat_job.py` (clés de verrou, jobs en attente),
`app/worker/tasks/site_climat.py` (tâche), `app/cli/recompute_climat.py`
(`make recompute-climat`, rattrapage du stock par lots de 500 points IGN).

| Événement | Effet |
| --- | --- |
| Création (formulaire, import CSV) | emprise calculée depuis les parcelles, puis tâche : station, altitude, facteurs |
| Modification des parcelles ou de l'adresse principale | tâche : nouvelle station si le point a changé, facteurs recalculés |
| Modification de l'usage, des bâtiments ou de leurs surfaces | tâche : facteurs recalculés avec la station en place |
| Site non localisé (ni emprise ni adresse BAN positionnée) | pas de station, pas de facteur ; le bloc `ajustement` dit `site_non_localise`, `site.motif_ajustement` aussi dès que la tâche est passée |
| Suppression (unitaire ou par lot) | `ajustement_climatique.site_id` en `ON DELETE CASCADE`, comme `batiment` et `distribution_pdl` ; les PDL dissociés gardent leurs données brutes et perdent leur valeur ajustée tant qu'ils ne sont pas rattachés à un site |
| Recréation | nouvel identifiant, donc nouvelle affectation et nouvelles lignes ; les lignes `operat_import` sont perdues avec l'ancien site (voir § 11) |
| Duplication | n'existe pas dans IPPER aujourd'hui ; si elle arrive, les colonnes calculées ne se copient pas, le point d'entrée commun refait le calcul |
| Changement de référentiel (nouvel arrêté, normale, révision des DJ, coefficients) | `make load-dju` puis `make recompute-climat` (`ARGS="--no-stations"` pour garder les affectations), hors cycle de vie des sites |

### 7.3 Les deux prérequis, dans la même PR

- **Périodicité.** Colonne `periodicite` sur `consommation_pdl` (`mensuelle` par défaut,
  `annuelle` pour les totaux OPERAT importés, qui sont aujourd'hui stockés en `mois = 1`). Les
  totaux sont portés par des PDL fictifs créés par l'équipe data, dont l'identifiant est un UUID :
  la migration leur pose `source = 'operat'` (en production, l'équipe data le fait avant le
  déploiement ; la migration ne touche alors à rien) puis marque `annuelle` leurs lignes de
  janvier sans auteur de saisie ni fournisseur API. Un relevé de janvier d'une année en cours
  porte toujours un auteur ou un fournisseur : il reste `mensuelle`. Une ligne annuelle ne
  s'ajuste qu'avec un facteur annuel, jamais avec celui de janvier.
- **kWh.** Les PDL réseau (électricité, gaz naturel, RCU/RFU) sont saisis en kWh ; les
  livraisons hors réseau gardent leur unité (`m3`, `kg`, `L`, `stere`). La conversion en kWh
  d'énergie finale (PCI) applique l'annexe I de l'arrêté du 10 avril 2020 via
  `to_kwh(type_energie, unite, quantite)` (`app/constants/energie.py`, constante
  `UNIT_TO_KWH_RATE`), à la lecture et sans stockage ; voir
  [`conversion-energie.md`](conversion-energie.md). Le facteur d'ajustement est sans unité et
  s'applique à la valeur brute comme à la valeur convertie (`quantiteKwhAjustee`) : les deux
  facteurs se multiplient. **Les livraisons sont ajustées elles aussi** (décision du 2026-11-13,
  IS-2112) : chaque livraison reçoit le facteur du mois de sa date de livraison, les années
  avec une livraison ont leurs lignes de facteurs, et une écriture de livraison déclenche le
  recalcul comme une écriture de consommation. Un pic de livraison reste un pic, et une année
  sans livraison est un vrai zéro ajusté (`0.0`), pas une absence de donnée.

Volumes : 168 stations ; normale 168 × 12 ≈ 2 000 lignes ; mensuel 168 × 12 × 6 ans ≈ 12 000
lignes, +2 000 par an. Tout tient en mémoire, les calculs sont instantanés : le coût est dans le
téléchargement des fichiers `previous` (≈ 1 Go pour un chargement initial, à faire une fois).


## 8. Les jobs

Répartition décidée le 2026-10-14 : les trois jobs sont **à la charge de l'équipe IPPER**.
**Décision du 2026-10-16 : une seule tâche Procrastinate `refresh_dju`**
(`app/worker/tasks/dju_refresh.py`, service `app/services/dju_refresh.py`) les porte tous :

- cron le 5 de chaque mois à 05:00 UTC, verrou `dju-refresh` (un rafraîchissement à la fois) ;
- **amorçage** : au démarrage du worker, si aucun job `refresh_dju` n'a jamais réussi et
  qu'aucun n'attend ni ne tourne (un job tué par un redéploiement est `failed` et ne compte
  pas), un est mis en file immédiatement ; s'il trouve une base sans station, il charge les
  classeurs (8.1) ;
- **affectation** à chaque passage des sites jamais évalués (`station_affectee_at` null) :
  idempotente, elle termine un amorçage interrompu (l'appel IGN peut échouer après le commit
  des classeurs) et rattrape les sites créés pendant un arrêt du worker ;
- **8.2** à chaque passage, **8.3** quand la fenêtre `latest` a basculé, puis recalcul des
  facteurs de tous les sites qui ont une station et une consommation ou une livraison (même
  règle que `years_with_consumption` : un site chauffé au fioul seul n'a que des livraisons),
  pour les seules années consommées ou livrées (une nouvelle année est couverte par le job
  unitaire que déclenche toute écriture de consommation ou de livraison). Avant IS-2256, les
  sites à livraisons seules n'étaient jamais recalculés par ce passage : leurs facteurs manquent
  jusqu'au déploiement de ce correctif et au rattrapage qui le suit,
  `python -m app.cli.recompute_climat --no-stations` sur le pod ;
- `make refresh-dju` met un job en file à la main (un worker doit tourner).

Le script `scripts/dju/rapprochement_station.py` reste l'outil qui produit le classeur de
départ (normales incluses) ; il n'est plus nécessaire pour les réels.

### 8.1 Chargement initial (une fois, puis à chaque nouvel arrêté)

1. `make load-dju` (`app/cli/load_dju.py`) charge la feuille `stations` de
   `app/db/data/dju/stations_meteo_annexe3.xlsx` dans `station_meteo` et
   `station_meteo_departement` (version d'arrêté, origine, flags inclus), puis `dju_normale` et
   `dju_mensuel` dans les tables du même nom, et `communes_loi_littoral.xlsx` dans
   `commune_littorale` ; en upsert, rejouable. Les étapes 2 à 6 décrivent ce que le script fait
   pour produire ces feuilles. Les classeurs vivent sous `app/` pour être dans l'image Docker.
2. Lister les ressources du jeu data.gouv, retenir les fichiers `previous-*` et `latest-*`
   `RR-T-Vent` des seuls départements qui ont au moins une station suivie (le code département
   est dans le numéro de poste).
3. Streamer chaque fichier (sans le stocker, avec reprise sur erreur réseau), ne garder que les
   lignes des stations suivies à partir de 2001, calculer les DJ journaliers puis mensuels.
4. Normale : pour chaque mois, moyenne des DJ du mois sur les années **complètes** de 2001-2020
   (une année incomplète est exclue en entier, pas mois par mois) → `dju_normale` avec
   `nb_annees`, et `statut_normale` sur la station. Moins de 10 années complètes
   (`insuffisante`) : **pas de normale**, station inscrite au rapport, ajustement absent et
   expliqué côté front tant qu'un repli n'est pas décidé (trois postes aujourd'hui, Murat étant
   déjà remplacé, § 4.1). Entre 10 et 19 (`partielle`) : normale calculée, ajustement affiché
   avec la mention.
5. Réels de janvier 2021 au dernier jour publié → `dju_mensuel`, avec `source_fichier`
   (`previous-…` ou `latest-…`), `nb_jours` et `complet` (le mois en cours est incomplet).
6. Rien d'autre : `latest` est lu dans le même passage.

Rapport de fin : stations chargées, stations refusées et pourquoi, écarts nom/altitude avec
l'annexe. Le script [`scripts/dju/rapprochement_station.py`](../scripts/dju/rapprochement_station.py), utilisé pour ce document, fait déjà les étapes 2 à 5 en
quelques minutes, il sert de base.

### 8.2 Job mensuel (le 5 du mois)

1. Lister les ressources du jeu data.gouv, télécharger les fichiers `latest-*_RR-T-Vent` des
   départements suivis (≈ 40 Mo au total, streamés).
2. Recalculer **tous les mois des deux années couvertes par `latest`** pour chaque station et
   les écrire en upsert (`calcule_at`, `nombre_jours`, `est_complet`, `source_fichier`) :
   Météo-France révise a posteriori, et deux années coûtent le même téléchargement que trois
   mois.
3. Contrôle de vivacité par station : présente dans les fichiers et au moins une mesure sur le
   mois écoulé ; sinon `logger.error` (donc Sentry) avec le numéro et le nom, `verifiee_at` non
   mis à jour. Les stations fermées connues (`date_active_jusqua`) sont ignorées : leur repli
   porte les réels (cas 1 et 2 du § 6).
4. Un mois dont `est_complet = false` n'entre pas dans un ajustement ; l'ajustement d'une année
   n'est proposé que si ses douze mois sont complets.

Pourquoi pas quotidien : les consommations sont mensuelles ou annuelles, et un mois n'est
exploitable qu'une fois clos et stabilisé. Un passage mensuel qui reprend trois mois suffit.

### 8.3 Réconciliation annuelle (au passage qui suit le basculement des fichiers)

1. Détecter, station par station, les années antérieures à la fenêtre `latest` dont les lignes
   portent encore un `source_fichier` `latest-…` : elles n'ont jamais été relues depuis la
   version consolidée.
2. Recharger ces années depuis les fichiers `previous` des seuls départements concernés
   (≈ 1 Go streamé la première fois, une fois par an) et remplacer les lignes
   (`source_fichier` mis à jour). Une station absente des fichiers `previous` garde ses lignes
   `latest` et déclenche un avertissement à chaque passage.
3. La normale n'est pas touchée.

## 9. Où faire tourner ces jobs

Trois options, à décider avec l'équipe.

| | A. Worker dédié adossé à la base référentielle | B. Worker IPPER existant, écriture SQL dans les tables fusionnées | C. Pipeline ipper-data |
| --- | --- | --- | --- |
| Code | nouveau module Python + Procrastinate dans `ipper-api-referentiels-data` (qui n'a aujourd'hui que des migrations Alembic et PostgREST) | tâches dans `app/worker/tasks/` d'IPPER, mêmes patterns que `adresse_sync` et l'applier `data_diff` | DAG Spark/Delta mensuel, publication vers `referentiel` |
| Stockage | schéma `referentiel`, migrations Alembic du dépôt référentiels, Procrastinate dans un schéma de la base référentielle | tables `referentiel_*` de la base principale, en SQL, comme l'applicateur des `data_diff` externes | schéma `referentiel` |
| Lecture par IPPER | PostgREST (cache local léger ou lecture à la demande) | idem, ou tables locales | PostgREST |
| Dépendances | un conteneur de plus par environnement (compose OVH, Helm/ArgoCD ADEME), un rôle `LOGIN` dédié sur la base référentielle, Sentry à brancher | aucune nouvelle brique ; droits d'écriture sur les trois tables `referentiel_*` | équipe data, cadence de ses déploiements |
| Avantages | le référentiel vit à son rythme, réutilisable hors IPPER ; calcul et stockage dans la même base, pas de limite PostgREST sur les écritures en masse | le plus rapide à livrer ; périodicité, verrous, retry, reaping, Sentry déjà en place | aucune charge d'exploitation pour l'équipe IPPER |
| Inconvénients | deuxième worker à exploiter, deuxième schéma Procrastinate, patterns à dupliquer (cron UTC, verrous, reaping) | couple le référentiel météo au cycle de release d'IPPER ; chargement initial de 1 Go depuis le worker IPPER | dépendance externe, pas d'alerte temps réel sur les stations |

**Décision du 2026-10-14 : tout côté IPPER.** L'équipe data a décliné l'option C.
**Décision du 2026-10-15 : en une seule PR**, celle-ci : le calcul (script + classeur avec
normales et réels jusqu'au dernier jour publié), les tables du § 7 dans la base IPPER, le
chargement du classeur, l'affectation des sites, les facteurs d'ajustement et leur exposition
dans les vues du § 7.1. **Décision du 2026-10-16 : option B**, le rafraîchissement mensuel et la
réconciliation annuelle tournent sur le worker IPPER existant (tâche `refresh_dju`, § 8), dans
la même PR. Le code de calcul est `app/utils/dju.py`.

Pour mémoire, A reste envisageable : la base référentielle est déjà administrée ici (migrations
004 à 006), Procrastinate n'a besoin que de PostgreSQL ; conditions : un rôle `LOGIN` dédié avec
droits sur `referentiel.station_meteo`, `referentiel.dju_*` et un schéma `procrastinate`, un
conteneur `worker` dans les deux déploiements, les patterns du worker IPPER recopiés (cron en UTC
avec garde locale, `queueing_lock`, reaping au démarrage, Sentry). B est le repli le plus rapide.

## 10. Exemple : Ambérieu (01089001)

Calculé depuis les fichiers Météo-France avec les formules du § 2, station par défaut de l'Ain.

| Mois | DJch normale 2001-2020 | DJch 2024 | DJfr normale | DJfr 2024 |
| ---- | ---------------------: | --------: | -----------: | --------: |
| janv. | 456 | 391 | 0 | 0 |
| févr. | 390 | 271 | 0 | 0 |
| mars | 311 | 235 | 2 | 5 |
| avr. | 200 | 196 | 12 | 19 |
| mai | 122 | 103 | 36 | 29 |
| juin | 48 | 38 | 94 | 91 |
| juil. | 29 | 20 | 133 | 151 |
| août | 34 | 16 | 120 | 185 |
| sept. | 86 | 84 | 51 | 44 |
| oct. | 170 | 107 | 15 | 23 |
| nov. | 317 | 300 | 1 | 1 |
| déc. | 442 | 462 | 0 | 0 |
| **Année** | **2 605** | **2 223** | **464** | **546** |

Années réelles : 2021 → 2 808 DJch (hiver rude), 2022 → 2 229, 2023 → 2 177, 2024 → 2 223.

Ajustement chauffage 2024 : (DJmoy − DJn) / DJn = (2 605 − 2 223) / 2 223 = **+17 %**, dans la
borne [−50 % ; +100 %]. Un bâtiment d'Ambérieu qui a consommé 100 MWh de chauffage en 2024, année
douce, est compté 117 MWh en conditions normales : sa baisse apparente par rapport à 2021 est en
partie due au climat, pas à des travaux. Côté refroidissement, 2024 est au-dessus de la normale
(546 contre 464) : l'ajustement joue dans l'autre sens.

## 11. Points ouverts

- Règle d'affectation (§ 5) : accepter l'approche par altitude et littoral, ou simplifier en
  « station par défaut du département » pour une première version.
- Postes à normale `insuffisante` (Larrau-Iraty, Capesterre, Saint-Claude Matouba ; Arreau n'en a
  pas besoin, il porte seulement les DJ réels de Bazus-Aure) : garder
  l'absence d'ajustement, expliquée par le flag, ou leur choisir un repli comme pour Bazus-Aure
  et Murat-sur-Vèbre.
- Alertes du § 8.2 : elles partent dans Sentry comme toute erreur du worker ; décider qui les
  suit.
- Mapping usages IPPER → catégories OPERAT : constante Python, tranchée avec l'ADEME en deux
  temps. Le 2026-12-09 : les coefficients n'existent que pour les catégories OPERAT, lieux de
  culte exclus par R.174-22, activités industrielles hors tertiaire, commerce non alimentaire aux
  valeurs des bureaux ; l'équipe produit laisse « autres » sans ajustement (2026-12-10). Le
  2026-12-14, lecture plus précise de l'ADEME : le logement prend les coefficients les plus
  élevés, ceux de l'enseignement (portés dans le code par la catégorie `hebergement`, mêmes
  valeurs, activité la plus proche), et les centres de secours sont du tertiaire administratif
  classique, aux valeurs des bureaux. Les forces armées aux valeurs des bureaux sont un **choix
  IPPER**, pas une règle ADEME (l'ADEME a demandé que ce soit écrit ainsi). Sans catégorie, le
  site n'a pas de facteur et le bloc `ajustement` dit `usage_sans_categorie`. Hors périmètre : le
  critère commerce alimentaire (coefficients propres), absent d'IPPER.
- Part chauffage réelle : aujourd'hui toujours estimée par le coefficient de catégorie
  (`part_chauffage`). Quand IPPER saura quelle énergie chauffe (PDL gaz = chauffage), le facteur
  pourra être calculé par PDL plutôt que par site.
- `est_chauffe_refroidi` reste nullable à dessein : null veut dire « non renseigné » et c'est la
  valeur par défaut de tous les points d'entrée depuis IS-2164 (2026-12-10). L'idée d'un
  `NOT NULL DEFAULT FALSE` est abandonnée : c'est elle qui aurait fabriqué des « non » par défaut.
- Le flag est **déclaratif** pour le « non » (décision des PO, 2026-10-20, confirmée le
  2026-12-07) : un bâtiment à `false` compte 0 m² chauffés même si `false` est la valeur par
  défaut de l'import et du formulaire ; un flag null, ou oui sans surface chauffée, compte en
  revanche toute la surface plancher depuis le 2026-12-07 (bloc `estApproximatif`), et un site dont
  tous les bâtiments sont à `false`, surface ou non, sort de l'ajustement (2026-12-08). Mesuré en
  production le 2026-12-07 : 455 872 bâtiments à `false` viennent de l'enrichissement BDNB de
  l'import initial, non d'une saisie ; la migration d'IS-2164 (2026-12-10) les repasse à null (« non
  renseigné »), avec les quelques « non » saisis à la main, puis le recalcul rend leur correction,
  approximative, aux sites concernés.
- Bâtiments issus d'OPERAT : lignes `operat_import` à produire depuis l'export de l'équipe data
  (format, clé de rapprochement avec le site IPPER, et cadence à caler avec elle) ; un site
  recréé perd ces lignes.

## 12. Sources

- Arrêté du 10 avril 2020, article 5 (formules d'ajustement) : Légifrance `LEGIARTI000049960224`.
- Annexe III (méthode DJ18, liste des stations) : Légifrance `LEGIARTI000052221695`, version en
  vigueur depuis le 7 septembre 2025 ; tableau remplacé par l'arrêté du 1er août 2025
  (NOR ATDL2430864A, Bulletin officiel 0034142).
- Extrait ministériel des formules : `rt-re-batiment.developpement-durable.gouv.fr/IMG/pdf/article_5_formules_d_ajustement_climatique.pdf`.
- Météo-France, données climatologiques de base quotidiennes : `data.gouv.fr/fr/datasets/donnees-climatologiques-de-base-quotidiennes/`.
