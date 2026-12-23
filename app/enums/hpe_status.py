import enum


class HpeStatusEnum(str, enum.Enum):
    """
    Enum pour les statuts HPE (Haute Performance Énergétique) des bâtiments.
    """

    non_renseigne = "non_renseigne"
    non_atteint = "non_atteint"
    en_cours = "en_cours"
    atteint = "atteint"
