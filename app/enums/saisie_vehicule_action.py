import enum


class SaisieVehiculeActionEnum(enum.StrEnum):
    """What an entry of vehicle consumptions did to the (OP, year) row.

    ``creee``: no row existed, it was created with the given energies (the
    other ones at zero). ``completee``: the existing row was kept and only the
    given energies were overwritten.
    """

    creee = "creee"
    completee = "completee"
