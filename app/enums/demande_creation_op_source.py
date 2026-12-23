from enum import Enum


class DemandeCreationOpSourceEnum(str, Enum):
    """Origin of an organisme public creation request (IS-1786).

    - web_service: request recorded through the dedicated IPPER web service
      (``POST /demandes-creation-op``), i.e. submitted by the user from the
      "organisme public non référencé" step of the account creation flow.
      Since IS-1810 the SIREN and the organisme name are taken from the
      user's ProConnect context, never from the request body.

    The list is intentionally open: future automatic sources (for example a
    request created directly by the ProConnect callback) may be added later.
    The DB column is a plain VARCHAR with no CHECK constraint, matching the
    project pattern for SourceDonneeEnum.

    This column is never client-writable: it is absent from every request
    schema and the service sets it from the members of this enum only.
    """

    web_service = "web_service"
