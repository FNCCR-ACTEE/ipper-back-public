import enum


class DemandeAccesStatusEnum(enum.StrEnum):
    """Status enumeration for access requests.

    - pending: Request is awaiting admin review
    - accepted: Request has been accepted by an admin
    - refused: Request has been refused by an admin
    """

    pending = "pending"
    accepted = "accepted"
    refused = "refused"
