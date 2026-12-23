import enum


class CategorieOperatEnum(enum.StrEnum):
    """Operat activity categories used by the climatic adjustment.

    Only the categories (or groups of categories sharing the same
    coefficients) that an IPPER usage maps to. The labels follow annexe II
    of the decree of 1 August 2025.
    """

    bureaux_services_publics = "bureaux_services_publics"
    enseignement = "enseignement"
    petite_enfance = "petite_enfance"
    hebergement = "hebergement"
    sport_couvert = "sport_couvert"
    piscine = "piscine"
    culture_spectacles = "culture_spectacles"
    loisirs = "loisirs"
    centre_hospitalier = "centre_hospitalier"
    medico_social = "medico_social"
    restauration = "restauration"
    entrepot_temperature_ambiante = "entrepot_temperature_ambiante"
    data_center = "data_center"
