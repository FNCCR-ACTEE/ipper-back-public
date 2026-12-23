import enum


class SiteAvertissementCodeEnum(enum.StrEnum):
    """Non-blocking warning codes raised on site parcelles / verification."""

    parcelle_deja_rattachee = "parcelle_deja_rattachee"
    batiment_hors_emprise = "batiment_hors_emprise"
