import enum


class DeclarationOpEnfantMotifEnum(enum.StrEnum):
    """Reason a SIREN line of an uploaded perimeter file is ignored.

    ``op_parent`` covers the OP itself and every ancestor of the OP: declaring
    one of them as a child would close a cycle in the hierarchy (IS-2159).
    """

    format_incorrect = "format_incorrect"
    introuvable = "introuvable"
    op_parent = "op_parent"
