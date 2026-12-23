from enum import StrEnum


class BandeauConsentementVarianteEnum(StrEnum):
    """Which electricity-consent banner the front shows to the current user.

    Computed server-side from the OP's active Enedis consent, the caller's
    permission to grant it, and the presence of at least one admin on the OP:

    - aucun: the OP already has an active Enedis consent, no banner
    - admin: the caller can grant the consent ("Activer la récupération")
    - relancer_admin: the caller cannot, but at least one admin exists
      ("Relancer votre administrateur", mailto to ``admin_emails``)
    - proposer_admin: the caller cannot and the OP has no admin at all
      ("Proposer un administrateur")
    """

    aucun = "aucun"
    admin = "admin"
    relancer_admin = "relancer_admin"
    proposer_admin = "proposer_admin"
