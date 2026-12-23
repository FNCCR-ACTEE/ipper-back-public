from enum import StrEnum


class DiagramGroup(StrEnum):
    """Semantic grouping of database tables for ER diagram generation."""

    patrimoine = "patrimoine"
    energie = "energie"
    utilisateur = "utilisateur"
    organisation = "organisation"
    audit = "audit"
    referentiel = "referentiel"
