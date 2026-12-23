from enum import Enum


class ConsommationMotifEnum(str, Enum):
    """Reason justifying the arbitration of a manual/API conflict.

    Required when the user selects a source (source_retenue) on a
    consommation_pdl row. When the reason is 'autre', a free-text
    precision (motif_precision) is required alongside.

    Product-validated list:
    - erreur_compteur: the meter reading is known to be wrong
    - compteur_defaillant: the meter is malfunctioning
    - compteur_remplace: the meter was replaced
    - ecart_releve_physique: mismatch with the physical reading
    - incoherence_historique: inconsistency with the consumption history
    - saisie_manuelle_selectionnee: the user keeps their manual entry
    - telereleve_selectionne: the user keeps the API-retrieved reading
    - autre: any other reason, detailed in motif_precision

    Validity is enforced both at the Python layer (Pydantic schemas) and
    by a DB CHECK constraint (ck_consommation_pdl_motif_valide), since
    the set of values is fixed by design.
    """

    erreur_compteur = "erreur_compteur"
    compteur_defaillant = "compteur_defaillant"
    compteur_remplace = "compteur_remplace"
    ecart_releve_physique = "ecart_releve_physique"
    incoherence_historique = "incoherence_historique"
    saisie_manuelle_selectionnee = "saisie_manuelle_selectionnee"
    telereleve_selectionne = "telereleve_selectionne"
    autre = "autre"

    @property
    def label(self) -> str:
        """Human-readable reason (e.g. for audit descriptions)."""
        return {
            "erreur_compteur": "Erreur compteur",
            "compteur_defaillant": "Compteur défaillant",
            "compteur_remplace": "Compteur remplacé",
            "ecart_releve_physique": "Écart avec le relevé physique",
            "incoherence_historique": "Incohérence historique",
            "saisie_manuelle_selectionnee": "Saisie manuelle sélectionnée",
            "telereleve_selectionne": "Télérelevé sélectionné",
            "autre": "Autre",
        }[self.value]
