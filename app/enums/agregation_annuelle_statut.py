"""Annual-aggregation status enums exposed by the PDL list endpoints.

The consumption and delivery annual aggregations share part of their
status vocabulary, but each endpoint only ever produces its own values:

- consumption: ``renseignee``, ``annee_en_cours``, ``conflit``,
  ``donnee_manquante``;
- delivery: ``renseignee``, ``annee_en_cours``, ``aucune_livraison``.

One enum per endpoint (instead of a shared union) keeps each OpenAPI
contract exact: the consumption schema never advertises the delivery-only
``aucune_livraison`` value, and the delivery schema never advertises the
consumption-only ``conflit``/``donnee_manquante`` values.
"""

from enum import Enum


AGREGATION_LABELS = {
    "renseignee": "Renseignée",
    "annee_en_cours": "Année en cours",
    "conflit": "Conflit",
    "donnee_manquante": "Donnée Manquante",
    "aucune_livraison": "Aucune livraison",
}
"""Human-readable status, e.g. for exports and audit descriptions."""


class ConsommationAgregationStatutEnum(str, Enum):
    """Computed status of an annual consumption aggregation in API responses.

    Purely derived from the year's resolved consumption values — there is
    no DB column:

    - renseignee: every expected month of the year holds a resolved value,
      without any unresolved conflict (past years only)
    - annee_en_cours: the current calendar year, when no conflict or
      missing data has been detected yet on the elapsed months
    - conflit: at least one month of the year holds an unresolved
      manual/API conflict
    - donnee_manquante: at least one expected month of the year has no
      resolved value; takes precedence over conflit
    """

    renseignee = "renseignee"
    annee_en_cours = "annee_en_cours"
    conflit = "conflit"
    donnee_manquante = "donnee_manquante"

    @property
    def label(self) -> str:
        return AGREGATION_LABELS[self.value]


class LivraisonAgregationStatutEnum(str, Enum):
    """Computed status of an annual delivery aggregation in API responses.

    Purely derived from the year's deliveries — there is no DB column:

    - renseignee: the year holds at least one delivery (past years only)
    - annee_en_cours: the current calendar year, whether or not a delivery
      has been recorded yet
    - aucune_livraison: a past year without any delivery
    """

    renseignee = "renseignee"
    annee_en_cours = "annee_en_cours"
    aucune_livraison = "aucune_livraison"

    @property
    def label(self) -> str:
        return AGREGATION_LABELS[self.value]
