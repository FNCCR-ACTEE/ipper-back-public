ACCES_UTILISATEUR_PAS_DANS_LA_BASE = (
    "Accès interdit : ce membre n'existe pas dans la base IPPER"
)
ACCESS_TOKEN_MISSING_OR_INVALID = "Access token manquant ou invalide"  # nosec B105
ADRESSE_NON_TROUVEE = "Aucune adresse ne correspond à la clé {cle_interop_ban}"
API_RNB = "https://rnb-api.beta.gouv.fr/api/alpha/buildings/{rnb_id}/"
API_RNB_BASE = "https://rnb-api.beta.gouv.fr/api/alpha/buildings/"
AUCUN_SITE_TROUVE = "Aucun site trouvé avec l'op_id {op_id}"
AUCUN_BATIMENT_TROUVE_PAR_SITE = (
    "Aucun bâtiment trouvé pour le site ayant l’identifiant {site_id}"
)
AUCUN_BATIMENT_TROUVE = "Aucun bâtiment trouvé pour l'identifiant bat_id: {bat_id}."
AUCUN_OBJET_TROUVE = "Aucun {object_class} trouvé pour l'identifiant: {object_id}."
AUCUN_OP_TROUVE_AVEC_CET_IDENTIFIANT = "Aucun organisme trouvé avec cet identifiant."
COOKIE_ID_TOKEN_MANQUANT = "Cookie id_token manquant"  # nosec B105
FORMAT_ADRESSE_INVALID = "Le format de l'adresse email est invalide."
FORMAT_NUMERO_INVALID = "Format de numéro de téléphone invalide."
ID_USER_MANQUANT = "Champ 'sub' manquant dans le token"
INVALID_JWT_TOKEN_DECODE = "Token JWT invalide lors de sa décodification"  # nosec B105
REFRESH_TOKEN_INVALID = "Refresh token invalide ou non trouvé"  # nosec B105
REFRESH_TOKEN_EXPIRED = "Refresh token expiré. Veuillez vous reconnecter."  # nosec B105
SESSION_REVOKED = "Session révoquée. Veuillez vous reconnecter."  # nosec B105
ORGANISME_EXCLU = "Votre organisme n'a pas accès à IPPER."
MAGIC_LINK_INVALIDE = (  # nosec B105
    "Lien de connexion invalide ou expiré. Veuillez demander un nouveau lien."
)
NO_TOKEN_IN_HEADER = "Token d'authentification manquant du header"  # nosec B105
ORGANISMES_PUBLICS_SIREN_PRINCIPAL_KEY = "Un organisme avec ce SIREN existe déjà."
INVALID_JSON_RESPONSE = "Réponse JSON invalide."
SIREN_NON_VALIDE = "Le SIREN doit contenir exactement 9 chiffres."
SIREN_INTROUVABLE = (
    "Le SIREN {siren} est introuvable dans la base et auprès de l'API externe."
)
SIREN_EXTERNAL_LOOKUP_UNAVAILABLE = (
    "Impossible de vérifier le SIREN {siren} : l'API externe est indisponible."
)
PARCELLES_INTROUVABLES = (
    "Parcelles inconnues du référentiel cadastral : {references}. "
    "Corrigez les références cadastrales avant de réessayer."
)
RNBS_NON_NULL = (
    "Les identifiants RNB ne peuvent pas être null. Omettez le champ (avec "
    "l'emprise) pour ne rien modifier, ou renseignez au moins un identifiant."
)
EMPRISE_NON_NULL = (
    "L'emprise ne peut pas être null. Omettez le champ (avec les identifiants "
    "RNB) pour ne rien modifier, ou envoyez une géométrie."
)
EMPRISE_ET_RNB_INSEPARABLES = (
    "L'emprise et les identifiants RNB doivent être tous deux présents (pour "
    "mise à jour) ou tous deux absents."
)
NOM_NON_NULL = "Le nom ne peut pas être null. Omettez le champ pour ne pas le modifier."
IS_HIDDEN_NON_NULL = (
    "Le masquage de la vue ne peut pas être null. Omettez le champ pour ne pas le "
    "modifier."
)
PARCELLES_NON_NULL = (
    "Les parcelles ne peuvent pas être null. Omettez le champ pour ne pas les "
    "modifier ; un site doit toujours avoir au moins une parcelle."
)
BATIMENTS_NON_NULL = (
    "Les bâtiments ne peuvent pas être null. Omettez le champ pour ne pas les "
    "modifier, ou envoyez une liste vide pour retirer tous les bâtiments."
)
BATIMENT_ID_EN_DOUBLE = "Identifiants de bâtiment en double dans `batiments`."
ADRESSE_PRINCIPALE_ET_MANUELLE_EXCLUSIVES = (
    "adressePrincipale et adresseManuelle ne peuvent pas être renseignées "
    "ensemble : un seul type d'adresse est actif à la fois."
)
SURFACE_SUPERIEURE_AU_PLANCHER = (
    "Ne peut pas être supérieure à la surface plancher. Vérifiez votre saisie"
)
SURFACE_PLANCHER_INFERIEURE_A_LA_CHAUFFEE = (
    "Ne peut pas être inférieure à la surface chauffée. Vérifiez votre saisie"
)
SURFACE_PLANCHER_INFERIEURE_A_LA_REFROIDIE = (
    "Ne peut pas être inférieure à la surface refroidie. Vérifiez votre saisie"
)
TOKEN_EXCHANGE_FAILED_MSG = "Échec de l'échange du jeton"  # nosec
ALLOWED_CRS_ALBERT2MERCATOR_MESSAGE = "Seule la conversion de ALBERT ({ALBERT}) vers WEB_MERCATOR ({WEB_MERCATOR}) est autorisée."
ALLOWED_CRS_MERCATOR2ALBERT_MESSAGE = "Seule la conversion de WEB_MERCATOR ({WEB_MERCATOR}) vers ALBERT ({ALBERT}) est autorisée."
ALLOWED_CRS_MESSAGE = "Seule la conversion de ALBERT ({ALBERT}) vers WEB_MERCATOR ({WEB_MERCATOR}) est autorisée."
ACCES_REFUSE = "Accès refusé : vous n'avez pas accès à cette ressource"
CGU_NON_ACCEPTEES = "L'acceptation des CGU est requise pour activer le compte"
ACCES_REFUSE_OP_WRITE = (
    "Accès refusé : le membre avec l'email {email} n'a pas le rôle d'écriture sur un OP"
)
ACCES_ACCORDE_ADMIN = "Accès administrateur accordé pour le membre {email}"
ACCES_ACCORDE_OP_WRITE = "Accès d'écriture accordé pour le membre {email}"
UTILISATEUR_SUPPRIMER = "Membre supprimé : {email}"
UTILISATEUR_NON_TROUVE = "Membre non trouvé"
UTILISATEUR_NON_TROUVE_DETAIL = "Aucun membre trouvé avec l'ID : {user_id}"
UTILISATEUR_NON_TROUVE_ID = "Membre avec l'id {user_id} non trouvé"
UTILISATEUR_NON_EN_ATTENTE = "Le membre n'est pas en attente de validation"
UTILISATEUR_PREFERENCES_TROP_NOMBREUSES = (
    "Trop de préférences : {max_keys} clés au maximum"
)
ORGANISME_PUBIC_NON_TROUVE = "Organisme public avec l'id {op_id} introuvable"
ROLE_DEJA_EXISTANT = "Aucun changement : le membre {user_id} a déjà le rôle '{user_role}' pour l’OP {op_id}."
ROLE_A_MODIFIER = "Le rôle du membre {user_id} pour l’OP {op_id} va être modifié."
SESSION_FACTORY_NOT_INITIALIZED = "La session_factory n'a pas été initialisée."
DJU_FICHIERS_METEO_FRANCE_EN_ECHEC = (
    "Fichiers Météo-France en échec, le passage est à rejouer : {fichiers}"
)
SITE_CLIMAT_SITE_INTROUVABLE = (
    "Site {site_id} introuvable pour le rafraîchissement climatique "
    "(transaction non encore commitée ?)"
)
IDP_UNAVAILABLE_MSG = (
    "Le fournisseur d'identité est injoignable. Veuillez réessayer dans quelques "
    "instants."
)
IDP_TOKEN_REQUEST_FAILED_MSG = (  # nosec B105
    "L'échange du code d'autorisation auprès du fournisseur d'identité a échoué."
)
IDP_ID_TOKEN_INVALID_MSG = (  # nosec B105
    "Le id_token retourné par le fournisseur d'identité est invalide : {error}"
)
IDP_USERINFO_INVALID_MSG = (
    "L'identité retournée par le fournisseur d'identité est invalide : {error}"
)
UNSUPPORTED_WKB_TYPE_MESSAGE = "Type WKB non supporté : {type}"
USER_ROLE_NOT_FOUND_MESSAGE = (
    "Aucun rôle trouvé pour le membre '{user_id}' et l'OP '{op_id}'."
)
DATABASE_ERROR = "Erreur de base de données : {e}"
UNEXPECTED_ERROR = "Une erreur inattendue est survenue : {e}"
AUCUN_SITE_TROUVE_PAR_SITE_ID = "Aucun site trouvé avec l'id {site_id}"
SITE_NOM_NE_CORRESPOND_PAS = (
    "Le nom « {nom} » ne correspond pas au site {site_id} (« {nom_site} ») : "
    "vérifiez l'identifiant avant de supprimer"
)
PDL_IDENTIFIANT_NE_CORRESPOND_PAS = (
    "L'identifiant « {pdl_identifier} » ne correspond pas au PDL {pdl_id} "
    "(« {pdl_identifier_reel} ») : vérifiez l'identifiant avant de supprimer"
)
BATIMENT_NON_TROUVE_PAR_SITE_ID = "Bâtiment {bat_id} n'existe pas sur le site {site_id}"
PDL_NOT_FOUND = "Aucun PDL trouvé avec l'id {pdl_id}"
PDL_RATTACHEMENT_INCHANGE = (
    "Le PDL {pdl_id} est déjà rattaché en « {type_rattachement} »"
)
PDL_RATTACHEMENT_ECLAIRAGE_NON_ELECTRICITE = (
    "Le rattachement à l'éclairage public est réservé aux PDL électricité "
    "(PDL {pdl_id} : {type_energie})"
)
PDL_ECLAIRAGE_SANS_REPARTITION = (
    "Le PDL {pdl_id} est un compteur d'éclairage public : il n'a ni site ni "
    "répartition. Changer d'abord son rattachement"
)
ARMOIRE_NOT_FOUND = "Aucune armoire d'éclairage trouvée avec l'id {armoire_id}"
ARMOIRE_PDL_NON_ECLAIRAGE = (
    "Le PDL {pdl_id} n'est pas un compteur d'éclairage public : il ne peut pas "
    "avoir d'armoire"
)
ARMOIRE_DEJA_PRESENTE = "Le PDL {pdl_id} a déjà une armoire ({armoire_id})"
ARMOIRE_VIDE = "Une armoire doit garder un nom ou une adresse"
PDL_ENERGY_TYPE_MISMATCH = "Le typeEnergie {type_energie} ne correspond pas à celui du PDL ({existing_type_energie})"
PDL_UNIT_NON_MODIFIABLE = (
    "L'unité d'un PDL ne peut pas être modifiée après sa création "
    "(unité actuelle : {existing_unit}, unité demandée : {unit}). "
    "Pour utiliser une autre unité, créez un nouveau PDL."
)
PDL_IDENTIFIER_ALREADY_EXISTS = "Un PDL avec l'identifiant '{pdl_identifier}' existe déjà pour le type d'énergie '{energy_class}' dans cet organisme"
CONSOMMATION_VEHICULE_PAR_ID_NON_TROUVE = (
    "Aucune consommation de véhicule trouvée avec l'id {consommation_vehicule_id}"
)
CONSOMMATION_ECLAIRAGE_PUBLIC_PAR_ID_NON_TROUVE = "Aucune consommation d'éclairage public trouvée avec l'id {consommation_eclairage_public_id}"
CONSOMMATION_PDL_DEJA_SAISIE = (
    "Ajout impossible. Une consommation est déjà saisie sur la période déclarée."
)
CONSOMMATION_PDL_API_NON_SUPPRIMABLE = (
    "Suppression impossible : une consommation télérelevée existe pour ce mois. "
    "Modifiez la correction manuelle ou rétablissez la valeur télérelevée."
)
CONSOMMATION_PDL_MOIS_INVALIDE = (
    "Mois invalide : la saisie est limitée au mois précédent ({mois_precedent})."
)
CONSOMMATION_PDL_SOURCE_INVALIDE = "Source invalide : aucune valeur {source_label} n'est renseignée sur cette consommation."
CONSOMMATION_PDL_MOTIF_REQUIS = "Motif requis : la sélection d'une source doit être justifiée par un motif de remplacement."
CONSOMMATION_PDL_CORRECTION_MANUELLE_AUTO = (
    "Correction manuelle d'une valeur télérelevée retenue"
)
SAISIE_MASSE_INVALIDE = (
    "Saisie refusée, rien n'a été enregistré : {nombre} ligne(s) invalide(s). "
    "Relancer la simulation (confirmer=false) pour les voir, les corriger ou les "
    "retirer, puis confirmer à nouveau."
)
SAISIE_MASSE_MOIS_EN_DOUBLE = "Mois présent plusieurs fois dans la saisie."
SAISIE_MASSE_MOIS_DEJA_SAISI = (
    "Mois déjà saisi : utiliser corriger_consommation_pdl pour le modifier."
)
SAISIE_MASSE_MOIS_TELERELEVE = (
    "Mois déjà télérelevé : utiliser corriger_consommation_pdl pour retenir la "
    "valeur saisie (motif requis)."
)
SAISIE_MASSE_LIVRAISON_DOUBLON = (
    "Même date et même quantité qu'une livraison existante ou qu'une autre ligne "
    "de la saisie : ignorée sauf avec creerDoublons."
)
DEMANDE_ACCES_NON_TROUVEE = "Aucune demande d'accès trouvée avec l'id {demande_id}"
DEMANDE_ACCES_DEJA_EN_ATTENTE = (
    "Une demande d'accès est déjà en attente pour le membre {user_id} et l'OP {op_id}"
)
DEMANDE_ACCES_DEJA_TRAITEE = (
    "La demande d'accès {demande_id} a déjà été traitée (statut: {status})"
)
DEMANDE_ACCES_ROLE_EXISTANT = (
    "Le membre {user_id} possède déjà un rôle pour l'OP {op_id}"
)
DECLARATION_OP_ENFANT_FICHIER_TROP_VOLUMINEUX = (
    "Fichier trop volumineux ({taille} octets). "
    "Taille maximale autorisée : {max_taille} octets (1 Mo)."
)
DECLARATION_OP_ENFANT_FICHIER_DECOMPRESSE_TROP_VOLUMINEUX = (
    "Fichier .xlsx trop volumineux une fois décompressé ({taille} octets). "
    "Taille décompressée maximale autorisée : {max_taille} octets (20 Mo)."
)
DECLARATION_OP_ENFANT_FICHIER_FORMAT_NON_SUPPORTE = (
    "Format de fichier non supporté ({extension}). Formats acceptés : .csv, .xlsx."
)
DECLARATION_OP_ENFANT_FICHIER_ILLISIBLE = "Le fichier n'a pas pu être lu : {detail}"
DECLARATION_OP_ENFANT_LISTE_VIDE = (
    "Aucune collectivité connue dans la liste déclarée : le périmètre de l'OP "
    "{op_id} ne peut pas être vidé"
)
DECLARATION_OP_ENFANT_CYCLE = (
    "Déclaration refusée : {sirens} figure(nt) parmi les organismes parents de "
    "l'OP {op_id} et ne peu(ven)t pas être déclaré(s) comme ses enfants"
)
DECLARATION_OP_ENFANT_VERIFICATION_INTROUVABLE = (
    "Aucune demande de vérification de périmètre trouvée avec l'id {declaration_id}"
)
DECLARATION_OP_ENFANT_DEJA_VERIFIEE = (
    "La demande de vérification de périmètre {declaration_id} a déjà été marquée "
    "comme vérifiée"
)
ORGANISME_PUBLIC_DEJA_EXISTANT = (
    "Un organisme public avec le SIREN {siren} existe déjà."
)
DEMANDE_CREATION_OP_NON_TROUVEE = (
    "Aucune demande de création d'organisme public trouvée avec l'id {demande_id}"
)
DEMANDE_CREATION_OP_DEJA_EN_ATTENTE = (
    "Une demande de création d'organisme public est déjà en attente "
    "pour le SIREN {siren}"
)
DEMANDE_CREATION_OP_DEJA_TRAITEE = (
    "La demande de création d'organisme public {demande_id} a déjà été traitée "
    "(statut: {status})"
)
DEMANDE_CREATION_OP_NOM_REQUIS = (
    "Le nom de l'organisme public est requis : aucun nom n'a pu être récupéré "
    "automatiquement pour ce SIREN."
)
DEMANDE_CREATION_OP_SIREN_INDISPONIBLE = (
    "Aucun SIREN exploitable n'est associé à votre compte ProConnect."
)
CONSENTEMENT_COLLECTE_DEJA_ACTIF = (
    "Un consentement de collecte {provider} est déjà actif pour l'organisme {op_id}."
)
CONSENTEMENT_COLLECTE_NON_TROUVE = (
    "Consentement de collecte introuvable avec l'id {consentement_id}."
)
CONSENTEMENT_COLLECTE_DEJA_REVOQUE = (
    "Le consentement {consentement_id} a déjà été révoqué."
)
CONSENTEMENT_COLLECTE_DEJA_EXPIRE = (
    "Le consentement {consentement_id} est arrivé à échéance : "
    "il n'y a plus rien à révoquer."
)
CONSENTEMENT_COLLECTE_DEMANDEUR_INTROUVABLE = (
    "Le membre demandeur de la révocation {user_id} est introuvable "
    "pour cet organisme public."
)
CONSENTEMENT_COLLECTE_TITULAIRE_REQUIS = (
    "Le bloc 'titulaire' (raison sociale, courriel, dates, version du texte) "
    "est obligatoire pour un consentement {provider}."
)
CONSENTEMENT_COLLECTE_PREUVE_INTROUVABLE = (
    "Aucune preuve de consentement n'est disponible pour le consentement "
    "{consentement_id}."
)
CSV_FORMULA_INJECTION_DETECTED = (
    "La valeur ne peut pas commencer par =, +, -, @, ni par un "
    "caractère blanc (risque d'injection de formule CSV/Excel)."
)
PDL_MULTI_SITE_SUPPRESSION_IMPOSSIBLE = (
    "Impossible de supprimer les PDL associés : le PDL '{pdl_identifier}' "
    "est partagé avec d'autres sites."
)
PDL_PARTAGE_SUPPRESSION_BATIMENT_IMPOSSIBLE = (
    "Impossible de supprimer le PDL '{pdl_identifier}' : il est rattaché "
    "à d'autres bâtiments ou sites."
)
REFERENTIEL_PARCELLE_AUCUNE_REFERENCE = (
    "Aucune référence cadastrale fournie dans la requête."
)
REFERENTIEL_PARCELLE_INTROUVABLE = (
    "Parcelle {reference} inconnue du référentiel cadastral ou sans emprise."
)
INVITATION_MISE_EN_FILE_IMPOSSIBLE = (
    "L'invitation n'a pas pu être mise en file d'envoi. Merci de réessayer."
)
PROPOSITION_ADMIN_MISE_EN_FILE_IMPOSSIBLE = (
    "La proposition n'a pas pu être mise en file d'envoi. Merci de réessayer."
)
PROPOSITION_ADMIN_OP_A_DEJA_UN_ADMINISTRATEUR = (
    "L'organisme {op_id} a déjà un administrateur : il n'est plus possible "
    "d'en proposer un."
)
NOTIFICATION_ADMINS_MISE_EN_FILE_IMPOSSIBLE = (
    "La notification n'a pas pu être mise en file d'envoi. Merci de réessayer."
)
NOTIFICATION_ADMINS_AUCUN_ADMINISTRATEUR = (
    "L'organisme {op_id} n'a aucun administrateur à notifier."
)
NOTIFICATION_ADMINS_RIEN_A_DECLARER = (
    "Les collectivités adhérentes de l'organisme {op_id} sont déjà déclarées "
    "ou l'organisme n'en a pas."
)
RESSOURCE_INTROUVABLE = "Ressource introuvable."
SITE_SUPPRESSION_ERREUR_INATTENDUE = (
    "Une erreur inattendue est survenue lors de la suppression du site."
)
REFERENTIEL_FAMILLE_REQUISE = (
    "Aucune famille d'entrée fournie : renseignez l'un des paramètres "
    "suivants : {families}."
)
REFERENTIEL_PLUSIEURS_FAMILLES = (
    "Une seule famille d'entrée est autorisée à la fois, "
    "plusieurs ont été fournies : {families}."
)
ADRESSE_SUGGESTION_RNB_INTROUVABLES = (
    "Bâtiments RNB inconnus du référentiel : {rnb_ids}. "
    "Corrigez les identifiants avant de réessayer."
)
ADRESSE_SUGGESTION_PARCELLES_INTROUVABLES = (
    "Parcelles inconnues du référentiel cadastral : {references}. "
    "Corrigez les références cadastrales avant de réessayer."
)
ADRESSE_SUGGESTION_AUCUNE_GEOMETRIE = (
    "Aucune géométrie exploitable pour les données fournies : impossible de "
    "calculer des suggestions d'adresses."
)
ADRESSE_SUGGESTION_PARCELLES_SANS_EMPRISE = (
    "Aucune des parcelles fournies n'a d'emprise connue du référentiel "
    "cadastral : {references}. Impossible de calculer des suggestions "
    "d'adresses."
)
ADRESSE_SUGGESTION_EMPRISE_INVALIDE = (
    "Emprise invalide ({reason}). Fournissez un MultiPolygon GeoJSON en WGS84 "
    "valide : coordonnées lon/lat finies, anneaux fermés d'au moins 4 points, "
    "géométrie non auto-intersectée."
)
ADRESSE_SUGGESTION_EMPRISE_TROP_GRANDE = (
    "Étendue de la requête trop grande : {extent_m} m de diagonale pour un "
    "maximum de {max_extent_m} m. Restreignez la zone de recherche "
    "(emprise, parcelles ou bâtiments plus proches)."
)
REFERENTIEL_INDISPONIBLE = (
    "Les données référentielles sont momentanément indisponibles. "
    "Réessayez dans quelques instants."
)
REFERENTIEL_RPC_ERREUR = "Erreur de l'API référentiels (fonction {rpc}): {message}"
REFERENTIEL_RPC_TIMEOUT = "Timeout de l'API référentiels (fonction {rpc})."

# Water meter annual consumptions
CONSOMMATION_EAU_PDL_NON_EAU = (
    "Le PDL {pdl_id} n'est pas un compteur d'eau (type actuel : {energy_class}). "
    "Les volumes annuels ne concernent que les compteurs d'eau."
)
CONSOMMATION_EAU_ANNEE_DEJA_SAISIE = (
    "L'année {annee} est déjà saisie : utilisez la modification pour la corriger."
)
CONSOMMATION_EAU_ANNEE_EN_DOUBLE = (
    "L'année {annee} apparaît plusieurs fois dans la saisie."
)
CONSOMMATION_EAU_ANNEE_FUTURE = (
    "L'année {annee} est postérieure à l'année en cours : la dernière année "
    "saisissable est {annee_max}."
)
CONSOMMATION_EAU_INVALIDE = (
    "Saisie refusée, rien n'a été enregistré : {nombre} année(s) invalide(s). "
    "Corrigez les lignes signalées, puis relancez l'enregistrement."
)
CONSOMMATION_EAU_NON_TROUVEE = (
    "Consommation d'eau non trouvée avec l'ID : {consommation_eau_id}"
)
CONSOMMATION_EAU_CONFLIT = (
    "Une année de la saisie vient d'être enregistrée par un autre appel : "
    "recharger l'historique du compteur avant de relancer."
)
