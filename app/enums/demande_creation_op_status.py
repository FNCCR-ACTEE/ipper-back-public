import enum


class DemandeCreationOpStatusEnum(enum.StrEnum):
    """Status enumeration for organisme public creation requests (IS-1786).

    - pending: Request is awaiting review by an IPPER global admin
    - accepted: Request was validated, the organisme public row was created
    - refused: Request was rejected by an IPPER global admin
    """

    pending = "pending"
    accepted = "accepted"
    refused = "refused"
