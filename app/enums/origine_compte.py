import enum


class OrigineCompteEnum(enum.StrEnum):
    """Path through which a pending account got activated, derived from the
    access requests, OP creation requests and roles (never audited as such)."""

    creation_op = "creation_op"
    demande_acces = "demande_acces"
    rattachement_siret = "rattachement_siret"
    admin_op = "admin_op"
    admin_ipper = "admin_ipper"
