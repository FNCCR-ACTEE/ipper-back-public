# Droits d'accès GRDF : fin de validité et renouvellement

Ce guide décrit ce que deviennent les droits d'accès GRDF (API ADICT) quand le consentement de
l'organisme arrive à échéance, et comment les PCE sont déclarés sous le consentement suivant.
Code : `app/services/grdf_droit_acces.py`, constantes dans `app/constants/grdf.py`. Tickets :
IS-2078 (échéance), IS-2257 (droits obsolètes).

## 1. En trente secondes

- Un PDL a au plus un droit vivant (`a_valider`, `active`, `a_reverifier`). Tant que l'ancien droit
  est vivant en base, rien n'est déclaré sous le nouveau consentement (`skipped_other_consent`).
- À l'échéance, IPPER n'envoie rien à GRDF : le droit passe `Obsolète` chez GRDF à sa date de fin.
- Le passage quotidien `grdf_sync_droits_daily` (2 h) recopie l'état de GRDF, ferme lui-même les
  droits échus que GRDF ne ferme pas, puis déclare les PCE qui n'ont pas de droit sous le
  consentement actif.
- La collecte, elle, s'arrête dès l'expiration du consentement, quel que soit l'état du droit.

## 2. Ce que GRDF renvoie

| Point | Constat | Source |
| --- | --- | --- |
| `GET /droits_acces` renvoie les droits fermés | Oui, sans filtre, pour `Obsolète` et `Révoquée`. `Refusée` n'a pas été observé. | Bac à sable, appels du 02/11/2026 |
| Un droit échu passe `Obsolète` seul | Oui, avec `source_passage_a_obsolete` = « La date de fin d'autorisation de l'accréditation est dépassée. » | Définition des données B2B PROD v1.9, onglet GDA |
| Moment exact du passage | Non documenté | Question ouverte |
| Durée pendant laquelle un droit fermé reste listé | Non documentée | Question ouverte |
| Nouvelle déclaration juste après l'échéance | Non documentée ; un 409 `1000000003` (« Un droit d'accès existe déjà. ») est possible | Question ouverte |

Le bac à sable est un jeu de données figé : il liste encore `Active` des droits finis en octobre
2024. Il prouve le contenu de la liste, pas le moment où un droit change d'état.

## 3. Fermeture d'un droit échu

Un droit vivant dont la `date_fin` est dépassée est fermé par la sync dans l'un de ces cas :

| GRDF | Fermeture | `source_obsolescence` |
| --- | --- | --- |
| le liste `Obsolète` | au passage suivant | le motif de GRDF |
| ne le liste plus | au passage suivant | « Échu, absent de la liste GRDF » |
| le liste encore vivant | plus de 7 jours après `date_fin` (`GRDF_DROIT_ECHU_GRACE_DAYS`) | « Échu, encore listé actif par GRDF » |

Un droit encore valide n'est jamais fermé sur une simple absence dans la liste. Une ligne fermée
n'est jamais rouverte ni supprimée (conservation de 5 ans, IS-2081).

## 4. Déclaration sous le nouveau consentement

`rattraper_declarations` tourne à la fin de chaque sync. Elle ne dépend pas de l'ordre entre la
fermeture de l'ancien droit et l'octroi du nouveau consentement. Un PCE est redéclaré s'il est
collectable (gaz naturel, PCE GRDF, kWh), sans droit vivant, et si, sous le consentement actif :

- rien n'a encore été tenté ;
- ou GRDF n'a répondu que des 409 `1000000003` alors qu'IPPER a fermé un droit d'un consentement
  précédent, dans la limite de 7 tentatives (`GRDF_DECLARATION_CONFLIT_MAX_TENTATIVES`).

Tout autre résultat attend une action d'un utilisateur : refus ou révocation par le titulaire, code
postal introuvable, PCE inconnu. La relance manuelle est `POST /api/v1/pdls/{id}/grdf/droit-acces`.

## 5. Vérifier

```bash
make grdf-smoke ARGS="DA-R1"     # liste des droits chez GRDF, comptés par état
make flogs-worker                # « GRDF access rights sync: {...} »
```

Dans le résultat de la sync : `echus_absents` et `echus_encore_listes` comptent les droits fermés par
IPPER, `redeclared` les déclarations mises en file. Un `echus_encore_listes` non nul signale que GRDF
n'a pas terminé un droit échu depuis plus de 7 jours : à remonter à GRDF.

Droits encore vivants sous un consentement expiré (attendu : aucun au-delà du délai) :

```sql
SELECT d.pdl_id, d.etat, d.date_fin, d.synced_at
FROM grdf_droit_acces d
JOIN consentement_collecte c ON c.id = d.consentement_id
WHERE c.status = 'expired' AND d.etat IN ('a_valider', 'active', 'a_reverifier');
```

`POST /api/v1/admin/grdf/sync-droits` lance la sync sans attendre 2 h. Si
`GRDF_ADICT_SYNC_ENABLED` est faux, rien n'est fermé ni déclaré ; le premier passage après la
réactivation rattrape le retard.

## 6. Questions ouvertes pour GRDF

1. À quel moment un droit passe-t-il `Obsolète` par rapport à `date_fin_droit_acces` ?
2. Combien de temps les droits `Obsolète`, `Révoquée` et `Refusée` restent-ils listés ?
3. Une déclaration est-elle acceptée dès le lendemain de l'échéance, ou refusée en 409 pendant un
   délai ?
4. Un droit de plus d'un an reste-t-il actif jusqu'à sa date de fin, malgré la limite d'un an du
   contrat (art. 5.1.1) ?

Selon les réponses, ajuster les deux constantes de `app/constants/grdf.py`.
