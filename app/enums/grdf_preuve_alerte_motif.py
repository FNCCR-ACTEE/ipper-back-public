import enum


class GrdfPreuveAlerteMotifEnum(enum.StrEnum):
    """Why the CSM is warned about the consent proof of a GRDF access right.

    The values are the keys of ``grdf_droit_acces.preuve_alertes``.
    """

    echec = "echec"
    echeance = "echeance"
    controle_rouvert = "controle_rouvert"
