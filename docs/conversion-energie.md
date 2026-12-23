# Conversion en kWh d'énergie finale — Guide d'exploitation

Ce guide s'adresse à qui doit faire vivre la conversion des consommations et livraisons en kWh
**sans avoir participé à sa conception** : un nouveau développeur, l'équipe qui reprendra le
projet, ou un assistant IA. Il dit où sont les choses, ce que l'API expose, comment on vérifie,
et quoi faire quand l'arrêté change. La conception (pourquoi ces choix) est dans la page Notion
« [BACK][CONSO] Conception - Conversion des consommations en kWh d'énergie finale » (ticket
IS-2036) ; ce guide ne la répète pas.

## 1. En trente secondes

Chaque PDL a son unité : kWh pour les réseaux (électricité, chaleur, froid), kWh (par défaut) ou
m³ pour le gaz réseau (un PDL gaz en m³ n'est pas collecté par GRDF, qui relève en kWh), litre, kg, m³ ou stère pour les combustibles livrés. Pour additionner les énergies d'un site, l'API expose à côté
de chaque quantité sa valeur en **kWh d'énergie finale (PCI)** : `quantiteKwh = quantite × facteur`.

Les facteurs sont ceux de l'**annexe I de l'arrêté du 10 avril 2020** (version en vigueur depuis
le 1er février 2024), la table qu'applique OPERAT. Ils vivent dans une **constante Python**
(`UNIT_TO_KWH_RATE`), jamais en base : rien n'est stocké, tout est calculé **à la lecture**, au
même endroit que l'ajustement climatique.

Quatre règles, dans cet ordre, pour trouver le facteur d'un PDL (source, énergie, unité) :

0. le PDL vient d'un import OPERAT (`pdl.source = operat`) et est en kWh → 1 : la donnée
   OPERAT est déjà en kWh d'énergie finale, on ne la convertit pas une seconde fois (sinon le
   gaz OPERAT prendrait 0,90, les réseaux 0,77 ou 0,25) ;
1. le couple est dans la table → son facteur (gaz réseau en kWh → 0,90, car les kWh facturés et
   ceux de GRDF sont des kWh PCS ; réseau de chaleur → 0,77 ; réseau de froid → 0,25 ;
   électricité → 1) ;
2. sinon, la quantité est déjà en kWh → 1 (combustible saisi en kWh par l'utilisateur, « autres
   combustibles fossiles », charbon tant qu'il est forcé en kWh) ;
3. sinon → pas de facteur, `quantiteKwh` et `facteurKwh` sont `null` (cas connus : GNL en m³ et
   gaz réseau en m³, que l'arrêté ne donne pas).

**Un changement de taux est rétroactif** : quand un nouvel arrêté sort, on remplace les valeurs de
la constante et tout l'historique est recalculé à la lecture. Pas de versioning, pas de période de
validité, pas de migration (décision produit, IS-2036).

## 2. Où sont les choses

| Quoi | Où | Note |
| --- | --- | --- |
| Table des facteurs et sa version | `app/constants/energie.py` : `UNIT_TO_KWH_RATE`, `UNIT_TO_KWH_RATE_VERSION` | 14 couples (énergie, unité). `LITERS_TO_KWH_RATE`, dans le même fichier, concerne les **véhicules** et n'a rien à voir. |
| Résolution du facteur | `kwh_rate(type_energie, unit, source=)` et `to_kwh(type_energie, unit, quantite, source=)` | Fonctions pures, tolèrent une énergie ou une unité inconnue (→ `None`) ; `source` est celle du PDL (`SourceDonneeEnum`). |
| Consommations réseau | `app/services/consommation_pdl.py` : `proratiser_mois`, `agreger_par_annee`, `to_response`, `build_response(s)` | Un seul facteur par PDL (source, énergie et unité du PDL : kWh, ou m³ pour un gaz réseau saisi en volume, alors sans facteur), appliqué avant le taux d'affectation et l'arrondi unique. `quantiteKwhAjustee` au même endroit. |
| Livraisons hors réseau | `app/services/livraison_pdl.py` : `agreger_par_mois`, `agreger_par_annee`, `to_response`, `build_response(s)`, `_sommes_ajustees` | Chaque livraison est convertie **sur sa propre unité** (un PDL peut avoir des livraisons en kg et en kWh) et ajustée par le facteur DJU **de son mois de livraison**, puis sommée ; `quantite` continue d'additionner les quantités brutes. |
| Vue groupée du site | `app/services/site_consommation.py` | Compose les quatre agrégations ci-dessus, chaque PDL avec son énergie et son unité. |
| Total du site | `app/services/site_consommation.py` : `totaux_annuels`, `get_totaux_annuels_by_site` | Somme pure des `annuelles` de la vue groupée, par année et par énergie. `quantiteKwh` additionne les PDL convertibles et `complet` dit s'ils y sont tous ; `quantiteKwhAjustee` est `null` dès qu'un PDL n'a pas sa valeur ajustée sur l'année. |
| Référentiel exposé | `GET /pdls/facteurs-conversion-energie` (`app/controllers/v1/routes/pdl.py`, `app/services/pdl.py`, `app/schemas/energie.py`) | La table complète avec `version` et `source`. Outil MCP `facteurs_conversion_energie`. |
| Schémas | `app/schemas/pdl_agregation.py` (`quantiteKwh` sur les années), `consommation_pdl.py` et `livraison_pdl.py` (`quantiteKwh` sur les mois, `quantiteKwh` + `facteurKwh` sur les lignes) | Tous optionnels, `null` sans facteur. |
| Tests | `tests/unit/constants/test_energie.py` (chaque ligne de l'annexe, les quatre règles), `tests/unit/services/test_livraison_service.py::TestConversionKwh` et `::TestAjustementClimatique`, `test_consommation_pdl_service.py::TestConversionKwh`, `test_site_consommation_service.py::TestQuantiteKwhBySite`, `tests/integration/controllers/pdl/test_facteurs_conversion_energie.py`, et les tests d'intégration des vues site | Les valeurs attendues (1 000 kWh PCS de gaz → 900 ; 2 000 kg de plaquettes + 3 000 kWh → 8 400) servent de garde-fous. |

## 3. Ce que l'API expose

| Niveau | Champs | Où |
| --- | --- | --- |
| Ligne de consommation | `quantiteKwh`, `facteurKwh`, `quantiteKwhAjustee` | `GET /consommations-pdl`, `/consommations-pdl/{id}` et les réponses des écritures |
| Ligne de livraison | `quantiteKwh`, `facteurKwh`, `quantiteKwhAjustee` (+ `quantiteAjustee`, `ajustement`) | `GET /livraisons-pdl`, `/livraisons-pdl/{id}` et les réponses des écritures |
| Mois et années agrégés | `quantiteKwh`, `quantiteKwhAjustee` | `/consommations-pdl/annuelles`, `/livraisons-pdl/annuelles`, `/sites/{id}/consommations-pdl/*`, `/sites/{id}/livraisons-pdl/*`, `/sites/{id}/consommations`, outil MCP `consommations_site` |
| Total du site toutes énergies | `annee`, `quantiteKwh`, `quantiteKwhAjustee`, `complet`, `parEnergie[]{typeEnergie, nombrePdl, quantiteKwh, quantiteKwhAjustee}` | `GET /sites/{id}/consommations/totaux-annuels`, outil MCP `totaux_annuels_site` |
| Référentiel | `items[]{typeEnergie, unit, facteur}`, `version`, `source` | `GET /pdls/facteurs-conversion-energie` |

Le facteur n'est renvoyé **que sur les lignes** : sur un agrégat, il n'aurait pas de sens dès
qu'un mois mélange des livraisons en kg et en kWh. `quantite` et `unit` existants ne changent pas.

**Ajustement climatique.** `consommationAjustee` / `quantiteAjustee` restent sur la valeur brute ;
`quantiteKwhAjustee` est la valeur convertie puis ajustée (`quantiteKwh × facteur DJU`, les deux
facteurs se multiplient et commutent). C'est le champ à additionner entre énergies. Les
**livraisons sont ajustées comme les consommations** : chaque livraison reçoit le facteur du mois
de sa date de livraison, puis les livraisons sont sommées (décision du 2026-11-13, IS-2112). Une
livraison est un achat daté : 3 000 litres livrés en décembre portent le facteur de décembre, pas
celui des mois qu'ils chaufferont, et le pic est amplifié par la rigueur de ce seul mois. C'est
assumé et à expliquer côté front. Les facteurs d'un site existent pour toute année où un PDL
réparti sur lui a une consommation **ou une livraison**, et toute écriture de livraison déclenche
leur recalcul comme une écriture de consommation (voir
[`dju-exploitation.md`](dju-exploitation.md)).

Ordre des opérations : conversion de chaque ligne, somme, × taux d'affectation / 100, **un seul
arrondi** à deux décimales. Une ligne sans facteur rend l'agrégat `null` pour la période ; une
ligne dont le mois n'a pas de facteur DJU rend l'agrégat **ajusté** `null`. Une **année sans
livraison est un vrai zéro** : sur un site ajustable (station et catégorie d'usage connues),
`quantiteAjustee` et `quantiteKwhAjustee` valent `0.0` comme `quantite` et `quantiteKwh`, et le
total ajusté du site reste renseigné ; une cuve remplie un an sur deux ne l'efface pas. Sans
station ou sans catégorie, tout reste `null` comme le reste de la vue.

## 4. Vérifier que ça marche

```bash
# La table et sa version
curl -s -H "Authorization: Bearer $TOKEN" "$API/api/v1/pdls/facteurs-conversion-energie" | jq '.version, .total'

# Un PDL gaz : quantiteKwh = 0,90 × consommation
curl -s -H "Authorization: Bearer $TOKEN" "$API/api/v1/consommations-pdl?pdlId=$PDL_GAZ" | jq '.items[0] | {consommation, facteurKwh, quantiteKwh}'

# Une livraison de fioul en litres : facteurKwh = 9.97
curl -s -H "Authorization: Bearer $TOKEN" "$API/api/v1/livraisons-pdl?pdlId=$PDL_FIOUL" | jq '.items[0] | {quantiteLivree, unit, facteurKwh, quantiteKwh}'
```

Côté tests : `uv run pytest tests/unit/constants/test_energie.py` doit couvrir chaque ligne de
l'annexe ; un test qui casse après une modification de la table est le signal attendu.

## 5. Que faire quand…

**Un nouvel arrêté modifie ou ajoute des facteurs.** Modifier `UNIT_TO_KWH_RATE`, mettre à jour
`UNIT_TO_KWH_RATE_VERSION` (identifiant de l'annexe et date d'entrée en vigueur) et la constante
`UNIT_TO_KWH_RATE_SOURCE` du service PDL, puis les tests `ANNEXE_I` de
`tests/unit/constants/test_energie.py` et ce guide. C'est tout : le changement s'applique à toutes
les années à la prochaine lecture, aucune migration ni reprise de données. Ne jamais modifier la
table sans la référence Légifrance dans le commit.

**Une énergie ou une unité apparaît dans IPPER.** Ajouter la ligne à la table si l'arrêté la donne
(charbon en kg : 8,889, prévu par IS-2070). Sans ligne, une saisie en kWh compte pour 1 et toute
autre unité donne `null` : c'est voulu, pas une erreur.

**Un utilisateur voit `quantiteKwh` à `null`.** Le couple (énergie, unité) n'a pas de facteur
(GNL en m³, gaz réseau en m³) ou, sur un agrégat, une des lignes n'en a pas. Vérifier l'unité des livraisons du PDL.

**Le kWh affiché ne vaut pas le kWh saisi.** Normal pour le gaz réseau (× 0,90), les réseaux de
chaleur (× 0,77) et de froid (× 0,25) : la saisie est en kWh PCS ou en kWh livrés, l'affichage en
kWh PCI d'énergie finale. Exception : un PDL importé d'OPERAT garde sa valeur (facteur 1).

**Le kWh affiché vaut le kWh saisi sur un PDL gaz.** Vérifier `pdl.source` : `operat` est attendu
(donnée déjà finale) ; `utilisateur` ou `distributeur` serait une anomalie.

## 6. Hors périmètre

- **Énergie primaire** (annexe VII) et distinction **PCI/PCS** au-delà du facteur gaz réseau.
- **Lissage des livraisons** : une livraison reste un achat daté, pas une consommation étalée sur
  les mois qu'elle couvre ; l'estimation par variation de stock est un sujet ultérieur.

## 7. Sources

- Arrêté du 10 avril 2020, annexe I, version en vigueur :
  [Légifrance LEGIARTI000048547886](https://www.legifrance.gouv.fr/loda/article_lc/LEGIARTI000048547886)
- Version d'origine 2020 :
  [Légifrance JORFARTI000041842402](https://www.legifrance.gouv.fr/jorf/article_jo/JORFARTI000041842402)
- Tickets : IS-2036 (conception), IS-2071 (implémentation), IS-2070 (charbon en kg), IS-2112
  (ajustement climatique des livraisons)
