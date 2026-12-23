import enum


class DeclarationOpEnfantVerificationStatusEnum(enum.StrEnum):
    """Status of the CSM verification request carried by a declaration (IS-2016).

    Every declaration made by an OP member in their flow (Banatic confirmation
    or import, IS-1625) is a "demande de vérification": users already have
    access to the new child OPs, the IPPER team checks the content afterwards.

    - a_verifier: created at confirmation, waiting for a CSM check
    - verifie: a CSM marked it as verified (``verified_by_id`` / ``verified_at``)

    The back-office import done by the IPPER team itself is recorded
    ``verifie`` at once by the importing admin, so it stays listed in the queue.
    ``declaration_op_enfant.verification_status`` is NULL only for the rows
    recorded before the verification queue existed (nothing to verify, hidden
    from the queue). Stored as a plain VARCHAR like ``source``: no PG enum.
    """

    a_verifier = "a_verifier"
    verifie = "verifie"
