"""Brevo transactional email template IDs."""

BREVO_TEMPLATE_BIENVENUE: int = 7
# DIGITAL - IPPER - TR - Bienvenue - Inscription plateforme
# Variables Brevo : {{ params.prenom }}

BREVO_TEMPLATE_INVITATION: int = 55
# Inviter un utilisateur
# Variables Brevo : {{ params.inviter_nom }}, {{ params.inviter_prenom }}, {{ params.login_url }}

BREVO_TEMPLATE_DEMANDE_ACCES_NOTIFICATION_CSM: int = 56
# Demande d'accès (notification envoyée au CSM)
# Variables Brevo : {{ params.contact_prenom }}, {{ params.contact_nom }} (prénom et nom du contact
# référent), {{ params.contact_email }}, {{ params.prenom }},
# ainsi que {{ params.nom }}, {{ params.email }}, {{ params.op_nom }}, {{ params.justification }},
# {{ params.lien }} (écran superadmin : drawer de la demande de l'utilisateur)

BREVO_TEMPLATE_DEMANDE_ACCES_CONFIRMATION: int = 61
# Confirmation de demande d'accès (utilisateur d'organisation privée)
# Variables Brevo : {{ params.prenom }}, {{ params.ops_list }} (liste: op_nom, op_id)

BREVO_TEMPLATE_RAPPEL_CONNEXION_J1: int = 105
# DIGITAL - IPPER - TR - Mail premiers pas (rappel de connexion J+1 après
# inscription, envoi asynchrone Procrastinate)
# Variables Brevo : {{ params.prenom }}
# ⚠️ Doit pointer sur un template ACTIF côté Brevo. Un template inactif est
# accepté par l'API (HTTP 201 → job succeeded) mais l'envoi échoue ensuite de
# façon asynchrone et invisible. (Le template #35 homonyme est inactif.)

BREVO_TEMPLATE_MAGIC_LINK: int = 226
# DIGITAL - IPPER - TR - Connexion par lien magique (POC)
# Variables Brevo : {{ params.prenom }}, {{ params.email }}, {{ params.magic_link_url }}

BREVO_TEMPLATE_VERIFICATION_PERIMETRE_CSM: int = 252
# IS-2016 / IS-1625 - Demande de vérification de périmètre (notification
# envoyée au CSM à chaque déclaration faite par un utilisateur dans son
# parcours, confirmation Banatic ou import : le périmètre est déjà appliqué,
# le CSM vérifie a posteriori). L'import back-office (IS-2005) n'en envoie pas.
# Variables Brevo (params.*) : op_nom, op_siren, prenom, nom, email,
# declared_at, nb_enfants, lien (écran superadmin de la demande)

BREVO_TEMPLATE_DEMANDE_ACCES_RECAP: int = 217
# DIGITAL - IPPER - TR - Récap demandes de rattachement (envoi périodique
# groupé par utilisateur, remplace les envois immédiats des ex-templates 57/58
# qui restent en ligne côté Brevo jusqu'à la mise en prod)
# Variables Brevo : {{ params.prenom }}, {{ params.login_url }},
# {{ params.reponses }} (liste: op_nom, decision "acceptee"|"refusee",
# role — libellé lisible si acceptée, motif — si refusée)
# ⚠️ Créé en brouillon : doit être ACTIVÉ côté Brevo avant la mise en prod
# (même piège que le template 105 : un template inactif renvoie 201 silencieux).

BREVO_TEMPLATE_PROPOSITION_ADMIN_COMPTE_EXISTANT: int = 262
# DIGITAL - IPPER - TR - Proposition admin - Compte existant
# Proposition d'administrateur, la personne a déjà un compte IPPER :
# l'organisme n'a aucun administrateur (déclaration des collectivités
# adhérentes et consentement bloqués), elle est invitée à demander le rôle au
# CSM (bouton mailto vers csm_email). Envoyé aussi quand le membre saisit
# son propre email (self_proposal = true : l'objet et la 1re phrase deviennent
# « Vous souhaitez devenir administrateur... »).
# Variables Brevo (params.*) : destinataire_prenom — vide si inconnu, le
# template écrit alors « Bonjour, » —, proposeur_prenom, proposeur_nom, op_nom,
# self_proposal — booléen —, csm_email
# ⚠️ Doit pointer sur un template ACTIF côté Brevo (même piège que le #105).

BREVO_TEMPLATE_PROPOSITION_ADMIN_SANS_COMPTE: int = 263
# DIGITAL - IPPER - TR - Proposition admin - Sans compte
# Proposition d'administrateur, la personne n'a pas de compte IPPER :
# elle est invitée à rejoindre IPPER comme administrateur de l'organisme
# (création de compte ProConnect où elle choisit le rôle « Administrateur »,
# puis déclaration des collectivités adhérentes). Aucune action du CSM.
# Variables Brevo (params.*) : proposeur_prenom, proposeur_nom, op_nom, signup_url
# ⚠️ Doit pointer sur un template ACTIF côté Brevo (même piège que le #105).

BREVO_TEMPLATE_NOTIFICATION_ADMINS_DECLARATION: int = 269
# DIGITAL - IPPER - TR - Notification admins - Collectivités adhérentes
# Un membre non-admin demande aux administrateurs de son organisme de
# déclarer les collectivités adhérentes : un email par administrateur, sans
# limite d'envoi. Le bouton mène au parcours de déclaration de l'organisme
# (lien), en passant par la connexion si l'administrateur n'est pas connecté.
# Variables Brevo (params.*) : admin_prenom, demandeur_prenom, demandeur_nom,
# op_nom, lien
# ⚠️ Doit pointer sur un template ACTIF côté Brevo (même piège que le #105).

BREVO_TEMPLATE_CLE_API_EXPIRATION_J30: int = 273
# DIGITAL - IPPER - TR - Expiration clé API (J-30)
# Rappel unique, envoyé par la tâche quotidienne du worker 30 jours avant
# l'expiration d'une clé API : aux administrateurs actifs de l'OP propriétaire
# pour une clé de collectivité, au créateur pour une clé interne (adresse de
# repli PARTNER_KEY_EXPIRY_REMINDER_FALLBACK_EMAIL s'il n'a plus de compte
# actif). Même texte pour tous les destinataires, pas de prénom.
# Variables Brevo (params.*) : cle_nom, date_expiration (en toutes lettres,
# ex. « 17 décembre 2026 »), lien (onglet « Accès distants » de l'OP pour une
# clé de collectivité, écran super admin « Clés API » pour une clé interne)
# Le bouton pointe sur {{ params.lien | default:'https://app.ipper.fr/login' }}.
# Template actif côté Brevo depuis le 2026-11-20.

BREVO_TEMPLATE_GRDF_PREUVE_ALERTE: int = 295
# DIGITAL - IPPER - TR - Alerte preuve de consentement GRDF - CSM
# IS-2054 - Alerte preuve de consentement GRDF, envoyée au CSM par la tâche
# quotidienne du worker quand la preuve demandée par GRDF sur un droit d'accès
# n'a pas pu être transmise, quand GRDF redemande une preuve déjà transmise,
# ou quand l'échéance est à 5 jours ouvrés ou moins et que GRDF attend
# toujours la preuve (transmise auparavant ou non). Un seul envoi par motif
# et par contrôle.
# Variables Brevo (params.*) : op (nom de l'organisme), pce, echeance
# (JJ/MM/AAAA, vide si GRDF n'en donne pas : le template n'affiche alors pas
# la date limite), motif (phrase complète). Pas de bouton : aucun lien envoyé.
# Template actif côté Brevo depuis le 2026-12-04.

# Mails d'adoption (IS-2226) : envoyés une seule fois par compte par le balayage
# quotidien du worker (app.services.adoption_email), aux éditeurs de sites
# actifs, jamais le vendredi après-midi ni le week-end. Aucun n'est rétroactif :
# chacun part dans les 7 jours qui suivent son échéance, jamais après, et
# seulement si cette échéance tombe à partir de ADOPTION_EMAIL_START_DATE (un
# compte déjà inactif depuis 60 jours à la mise en service ne reçoit pas le 40).
# L'historique des envois est dans user_email_envoi. Contenu géré par les CSM
# dans Brevo.
# Variables Brevo (params.*) : prenom, login_url
# ⚠️ Doivent pointer sur des templates ACTIFS côté Brevo (même piège que le #105).

BREVO_TEMPLATE_PREMIERE_ACTION_J5: int = 36
# Première action : compte créé depuis 5 jours, aucune action de l'utilisateur
# sur un site, un bâtiment ou un PDL.

BREVO_TEMPLATE_INVENTAIRE_J14: int = 37
# Compléter et vérifier l'inventaire : compte créé depuis 14 jours, moins de
# 50 % des sites d'un de ses OP vérifiés OU moins de 10 % des sites de son
# périmètre modifiés par lui.

BREVO_TEMPLATE_RELANCE_INACTIVITE: int = 40
# Relance d'inactivité avec mini-questionnaire : 60 jours sans connexion au front.

ADMIN_PROPOSITION_MAX_EMAILS: int = 10
BREVO_TEMPLATE_CONSENTEMENT_EXPIRATION_RAPPEL: int = 297
# DIGITAL - IPPER - TR - Consentement de collecte - Rappel avant échéance (J-30)
# IS-2078 - Rappel unique, envoyé par la tâche quotidienne du worker 30 jours
# avant la fin de validité d'un consentement de collecte (ou dès le lendemain
# de sa signature s'il dure moins) : au signataire, tant que son compte est
# actif, et au courriel du titulaire du contrat.
# Variables Brevo (params.*) : op_nom, fournisseur (« GRDF »), date_fin (en
# toutes lettres, ex. « 17 décembre 2026 »), lien (page des consentements de
# l'organisme).
# ⚠️ Créé INACTIF le 2026-12-07 : à ACTIVER côté Brevo avant la mise en prod
# (un template inactif renvoie 201 sans jamais envoyer, même piège que le #105).

BREVO_TEMPLATE_CONSENTEMENT_EXPIRE: int = 298
# DIGITAL - IPPER - TR - Consentement de collecte - Arrivé à échéance
# IS-2078 - Envoyé une fois, le jour où la tâche quotidienne passe un
# consentement au statut « expired » : mêmes destinataires et mêmes variables
# que le rappel #297. Invite à donner un nouveau consentement.
# ⚠️ Créé INACTIF le 2026-12-07 : à ACTIVER côté Brevo avant la mise en prod.

# Plafond d'adresses par appel à POST /users/propose-admin : la route est
# ouverte à tout membre de l'OP et envoie à des adresses libres.
