import enum


class DeclarationOpEnfantStatusEnum(enum.StrEnum):
    """Status enumeration for child-OP perimeter change declarations.

    - accepted: Perimeter applied at declaration time, whatever the source
      (Banatic confirmation, user import, back-office import). Every
      declaration is created with this value since IS-1625.
    - pending: Legacy value of the Banatic declarations recorded before
      IS-1625 (IS-1617 workflow), which were never applied. Kept as a trace;
      no code creates it anymore.
    - refused: Never set (the team review was dropped).
    """

    pending = "pending"
    accepted = "accepted"
    refused = "refused"
