from enum import Enum


class SourceDonneeEnum(str, Enum):
    """Business origin of a stored data value.

    - utilisateur: value entered or imported by a user through the app
    - urbs: value produced by the URBS dataset
    - operat: value produced by the Operat dataset
    - bdnb: value produced by the BDNB dataset

    The list is intentionally open: new business sources may be added later
    by the data team. The DB columns are plain VARCHAR with no CHECK
    constraint, matching the project pattern for ConsentementProviderEnum and
    usage_principal.

    These columns are never client-writable: they are absent from every
    request schema, and the application sets them from the members of this
    enum only. The single caller-supplied path is the CSV import column
    source_surface_plancher, which is checked against these members and falls
    back to 'utilisateur' when absent or unrecognized.
    """

    utilisateur = "utilisateur"
    urbs = "urbs"
    operat = "operat"
    bdnb = "bdnb"
