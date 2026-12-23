from enum import Enum


class OrganismePublicSourceEnum(str, Enum):
    """Business origin of an ``organisme_public`` row (IS-1786).

    - demande_utilisateur: row created by an IPPER global admin when accepting
      a user creation request (``demande_creation_op``)

    ``organisme_public.source`` is NULL for rows referenced by the data team
    (historical loads, no backfill). The list is intentionally open and the
    DB column is a plain VARCHAR with no CHECK constraint, matching the
    project pattern for SourceDonneeEnum / ``pdl.source``.

    This column is never client-writable: it is absent from every request
    schema and the application sets it from the members of this enum only.
    """

    demande_utilisateur = "demande_utilisateur"
