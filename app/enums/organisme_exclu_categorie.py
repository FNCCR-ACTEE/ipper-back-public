import enum


class OrganismeExcluCategorieEnum(enum.StrEnum):
    """Which exclusion list an organisation comes from.

    - service_etat: state services
    - operateur_etat: state operators

    Validated in Python only; stored as VARCHAR in DB.
    """

    service_etat = "service_etat"
    operateur_etat = "operateur_etat"
