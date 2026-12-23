from enum import StrEnum


class EtatCollectePdlEnum(StrEnum):
    """One-word summary of where the Enedis readings collection of a PDL stands.

    - non_applicable: not an Enedis electricity PDL (no PRM, other distributor)
    - sans_consentement: PRM identifier, but the OP has no active Enedis consent
    - verification_distributeur_en_attente: the asynchronous verification that
      sets the distributor has not run yet (PDL just created)
    - en_echec: the last attempt failed (see the error and the SGE code)
    - historique_en_attente: full-history backfill queued or not yet completed
    - a_jour: the last attempt succeeded and the history is complete
    - jamais_tentee: eligible and consented, no attempt recorded yet
    """

    non_applicable = "non_applicable"
    sans_consentement = "sans_consentement"
    verification_distributeur_en_attente = "verification_distributeur_en_attente"
    en_echec = "en_echec"
    historique_en_attente = "historique_en_attente"
    a_jour = "a_jour"
    jamais_tentee = "jamais_tentee"
