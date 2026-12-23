from enum import Enum


class ConsentementCollecteStatutEnum(str, Enum):
    """Status of a data collection consent (Enedis or GRDF).

    - active: consent is currently granted
    - revoked: consent has been revoked (by a super-admin on behalf of the user)
    - expired: the end of validity chosen by the holder has passed (set by
      the daily worker task, never by a user)
    """

    active = "active"
    revoked = "revoked"
    expired = "expired"
