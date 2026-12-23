import enum


class CouvertureOrganismeEnum(enum.StrEnum):
    """How an organisme public is reached by the accounts (partner statistics).

    - directe: at least one direct role on the OP
    - heritee: only inherited roles

    Computed, never stored.
    """

    directe = "directe"
    heritee = "heritee"
