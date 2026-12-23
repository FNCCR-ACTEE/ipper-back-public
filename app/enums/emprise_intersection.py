import enum


class EmpriseIntersectionEnum(enum.StrEnum):
    """How a batiment emprise relates to a site emprise that does not cover it.

    - ``partielle``: the batiment overlaps the site emprise but sticks out.
    - ``aucune``: the batiment lies entirely outside the site emprise.
    """

    partielle = "partielle"
    aucune = "aucune"
