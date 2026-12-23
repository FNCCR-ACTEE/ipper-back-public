import enum


class UsageBatimentEnum(enum.StrEnum):
    """Building usage types.

    Validated in Python only; stored as VARCHAR(50) in DB.
    """

    administratif = "administratif"
    alimentation_eau = "alimentation_eau"
    autres = "autres"
    autre_etablissement_scolaire = "autre_etablissement_scolaire"
    batiments_usine = "batiments_usine"
    bibliotheque_mediatheque = "bibliotheque_mediatheque"
    cimetiere = "cimetiere"
    college = "college"
    commerce = "commerce"
    cultuel = "cultuel"
    ecole = "ecole"
    equipement_culturel = "equipement_culturel"
    equipement_loisirs = "equipement_loisirs"
    equipement_sportif = "equipement_sportif"
    etablissements_sanitaires = "etablissements_sanitaires"
    forces_armees = "forces_armees"
    gestion_dechets = "gestion_dechets"
    logement_habitation = "logement_habitation"
    lycee = "lycee"
    mairie = "mairie"
    medico_social = "medico_social"
    petite_enfance = "petite_enfance"
    piscine = "piscine"
    restauration_collective = "restauration_collective"
    salle_fetes_polyvalente = "salle_fetes_polyvalente"
    salles_serveurs_centres_exploitation_informatique = (
        "salles_serveurs_centres_exploitation_informatique"
    )
    secours_pompiers = "secours_pompiers"
    traitement_eaux_residuaires = "traitement_eaux_residuaires"
    universite_enseignement_superieur = "universite_enseignement_superieur"


# Official display labels (import template « Typologie » column, front
# `Usages` enum). The site import normalizes these labels back to members.
USAGE_BATIMENT_LABELS: dict[UsageBatimentEnum, str] = {
    UsageBatimentEnum.administratif: "Administratif et bureaux",
    UsageBatimentEnum.alimentation_eau: "Alimentation en eau",
    UsageBatimentEnum.autres: "Autres",
    UsageBatimentEnum.autre_etablissement_scolaire: (
        "Autre établissement scolaire / formation"
    ),
    UsageBatimentEnum.batiments_usine: "Bâtiments d'usine et d'ateliers",
    UsageBatimentEnum.bibliotheque_mediatheque: "Bibliothèque / médiathèque",
    UsageBatimentEnum.cimetiere: "Cimetière et pompes funèbres",
    UsageBatimentEnum.college: "Collège",
    UsageBatimentEnum.commerce: "Commerce",
    UsageBatimentEnum.cultuel: "Lieux de culte",
    UsageBatimentEnum.ecole: "Écoles (maternelle / primaire)",
    UsageBatimentEnum.equipement_culturel: (
        "Équipement culturel (théâtre, musées, salle de spectacle…)"
    ),
    UsageBatimentEnum.equipement_loisirs: "Équipement de loisirs",
    UsageBatimentEnum.equipement_sportif: "Équipement sportif (hors piscines)",
    UsageBatimentEnum.etablissements_sanitaires: (
        "Établissement sanitaire (dont hôpitaux)"
    ),
    UsageBatimentEnum.forces_armees: "Forces armées",
    UsageBatimentEnum.gestion_dechets: "Gestion des déchets",
    UsageBatimentEnum.logement_habitation: "Logement",
    UsageBatimentEnum.lycee: "Lycée",
    UsageBatimentEnum.mairie: "Mairie",
    UsageBatimentEnum.medico_social: "Médico-social (dont EHPAD)",
    UsageBatimentEnum.petite_enfance: "Petite enfance (dont crèche)",
    UsageBatimentEnum.piscine: "Piscine / centre aquatique",
    UsageBatimentEnum.restauration_collective: "Restauration collective",
    UsageBatimentEnum.salle_fetes_polyvalente: "Salle des fêtes / salle polyvalente",
    UsageBatimentEnum.salles_serveurs_centres_exploitation_informatique: (
        "Salles serveurs et centres d'exploitation informatiques"
    ),
    UsageBatimentEnum.secours_pompiers: "Centre de secours / pompiers",
    UsageBatimentEnum.traitement_eaux_residuaires: "Traitement des eaux résiduaires",
    UsageBatimentEnum.universite_enseignement_superieur: (
        "Universités et enseignement supérieur"
    ),
}


# Design-system icon name of each usage, consumed by the clients through
# GET /batiments/usages so the mapping is not duplicated in each of them.
USAGE_BATIMENT_ICONS: dict[UsageBatimentEnum, str] = {
    UsageBatimentEnum.administratif: "admin_office",
    UsageBatimentEnum.alimentation_eau: "water",
    UsageBatimentEnum.autre_etablissement_scolaire: "training",
    UsageBatimentEnum.autres: "other",
    UsageBatimentEnum.batiments_usine: "factory",
    UsageBatimentEnum.bibliotheque_mediatheque: "cultural",
    UsageBatimentEnum.cimetiere: "cemetery",
    UsageBatimentEnum.college: "middle_school",
    UsageBatimentEnum.commerce: "shop",
    UsageBatimentEnum.cultuel: "worship",
    UsageBatimentEnum.ecole: "school",
    UsageBatimentEnum.equipement_culturel: "theater",
    UsageBatimentEnum.equipement_loisirs: "recreational",
    UsageBatimentEnum.equipement_sportif: "sports",
    UsageBatimentEnum.etablissements_sanitaires: "medical_services",
    UsageBatimentEnum.forces_armees: "army",
    UsageBatimentEnum.gestion_dechets: "waste",
    UsageBatimentEnum.logement_habitation: "housing",
    UsageBatimentEnum.lycee: "education",
    UsageBatimentEnum.mairie: "mairie",
    UsageBatimentEnum.medico_social: "health",
    UsageBatimentEnum.petite_enfance: "social",
    UsageBatimentEnum.piscine: "pool",
    UsageBatimentEnum.restauration_collective: "food_service",
    UsageBatimentEnum.salle_fetes_polyvalente: "celebration",
    UsageBatimentEnum.salles_serveurs_centres_exploitation_informatique: "server",
    UsageBatimentEnum.secours_pompiers: "emergency",
    UsageBatimentEnum.traitement_eaux_residuaires: "wastewater_treatment",
    UsageBatimentEnum.universite_enseignement_superieur: "university",
}


# Design-system colour token of each usage, without the CSS var() wrapper:
# the clients compose it themselves.
USAGE_BATIMENT_COLORS: dict[UsageBatimentEnum, str] = {
    UsageBatimentEnum.administratif: "other-light-wood",
    UsageBatimentEnum.alimentation_eau: "other-sky-blue",
    UsageBatimentEnum.autre_etablissement_scolaire: "other-mauve",
    UsageBatimentEnum.autres: "other-matcha",
    UsageBatimentEnum.batiments_usine: "other-yellow",
    UsageBatimentEnum.bibliotheque_mediatheque: "main-accent-plus-35",
    UsageBatimentEnum.cimetiere: "other-water-green",
    UsageBatimentEnum.college: "other-lilac",
    UsageBatimentEnum.commerce: "signal-error-70",
    UsageBatimentEnum.cultuel: "other-sage-green",
    UsageBatimentEnum.ecole: "other-mystic",
    UsageBatimentEnum.equipement_culturel: "main-accent-plus-25",
    UsageBatimentEnum.equipement_loisirs: "main-accent-plus-55",
    UsageBatimentEnum.equipement_sportif: "main-accent-plus-45",
    UsageBatimentEnum.etablissements_sanitaires: "other-sunset",
    UsageBatimentEnum.forces_armees: "other-khaki",
    UsageBatimentEnum.gestion_dechets: "other-yellow-green",
    UsageBatimentEnum.logement_habitation: "other-coral",
    UsageBatimentEnum.lycee: "other-bright-lilac",
    UsageBatimentEnum.mairie: "signal-warning-40",
    UsageBatimentEnum.medico_social: "other-blossom",
    UsageBatimentEnum.petite_enfance: "other-old-rose",
    UsageBatimentEnum.piscine: "other-turquoise",
    UsageBatimentEnum.restauration_collective: "other-cream",
    UsageBatimentEnum.salle_fetes_polyvalente: "outstanding-accent-plus-50",
    UsageBatimentEnum.salles_serveurs_centres_exploitation_informatique: "other-camel-dark",
    UsageBatimentEnum.secours_pompiers: "other-camel",
    UsageBatimentEnum.traitement_eaux_residuaires: "other-iguana-green",
    UsageBatimentEnum.universite_enseignement_superieur: "other-lavender",
}
