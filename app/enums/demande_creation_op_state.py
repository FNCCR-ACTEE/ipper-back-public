from enum import Enum


class DemandeCreationOpStateEnum(str, Enum):
    """Referencing state of the current user's organisme public (IS-1811).

    Computed for the SIREN carried by the user's ProConnect SIRET, whoever
    submitted the request (a colleague of the same organisme sees the same
    state, see IS-1814):

    - op_referenced: the OP exists in ``organisme_public`` -> normal account
      creation flow. Wins over any request status, which is how an accepted
      request is surfaced.
    - no_request: the OP is unknown and no request has been submitted yet
      (or the only requests were accepted but the OP has since disappeared).
    - pending: the most recent request for the SIREN awaits review.
    - refused: the most recent request for the SIREN was refused; a new one
      may be submitted.
    """

    op_referenced = "op_referenced"
    no_request = "no_request"
    pending = "pending"
    refused = "refused"
