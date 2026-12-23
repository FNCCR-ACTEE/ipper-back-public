# Politique de sécurité

## Signaler une faille

**N'ouvrez pas d'issue publique** pour signaler une faille de sécurité : elle serait
visible de tous avant d'être corrigée.

Signalez-la en privé, par l'un de ces deux moyens :

- le signalement privé de GitHub : onglet **Security** du dépôt, puis **Report a
  vulnerability** ;
- un courriel à ipper@fnccr.asso.fr.

Décrivez si possible :

- la partie du code concernée (fichier, module, endpoint) et la version ou le commit ;
- les étapes pour reproduire le problème ;
- l'impact que vous en attendez.

## Ce qui se passe ensuite

- Nous accusons réception de votre signalement sous **5 jours ouvrés**.
- Nous vous tenons informé de l'analyse et de la correction.
- Nous publions la correction puis un avis de sécurité. Si vous le souhaitez, nous vous y
  remercions nommément.

Merci de ne pas divulguer la faille avant la publication de la correction.

## Périmètre

Sont concernés :

- le code de ce dépôt (`ipper-back`) ;
- le code du dépôt front associé, [ipper-front](https://github.com/FNCCR-ACTEE/ipper-front-public).

Ne sont pas concernés :

- l'instance de production d'IPPER et les autres environnements hébergés : ne les testez
  pas, n'y lancez aucun scan ni aucune attaque ;
- les failles des dépendances tierces, à signaler à leurs mainteneurs (prévenez-nous si
  IPPER est exposé).

## Versions prises en charge

Seule la dernière version publiée reçoit des correctifs de sécurité.
