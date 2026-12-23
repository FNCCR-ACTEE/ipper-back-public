import enum


class DeclarationOpEnfantSourceEnum(enum.StrEnum):
    """Origin of the target children list of a perimeter declaration (IS-1923).

    - banatic: the list proposed by IPPER (Banatic data), confirmed as is by
      the user.
    - import_utilisateur: the list comes from a SIREN file uploaded by the
      user (checked by IS-1922).

    For both user sources, at confirmation the list replaces the whole
    perimeter of the OP without team review (IS-1923, IS-1625): the
    declaration is recorded ``accepted``, the inherited roles on the former
    and new subtree are resynced and the favorites that became inaccessible
    are removed, all in the same transaction; a verification request is
    recorded and the CSM is notified.

    - import_ipper_hors_plateforme: the SIREN file was received outside the
      platform (by email on the support / CSM mailbox) and imported by an IPPER
      global admin on behalf of the OP (IS-2005). Same file check and same
      perimeter replacement as ``import_utilisateur``; the declaration also
      records the sender, a free comment, the file name and the check result.
      Only the back-office import sets this value: it is refused on
      ``POST /declarations-op-enfants``.
    """

    banatic = "banatic"
    import_utilisateur = "import_utilisateur"
    import_ipper_hors_plateforme = "import_ipper_hors_plateforme"
