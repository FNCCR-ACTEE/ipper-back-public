"""Pydantic schemas of the climatic adjustment exposed next to every
consumption value (monthly rows, annual aggregations, KPI)."""

from uuid import UUID

from pydantic import ConfigDict, Field

from app.enums.ajustement_absence import AjustementAbsenceEnum
from app.enums.statut_normale import StatutNormaleEnum
from app.schemas.base import APIModel


class SiteNonAjusteSchema(APIModel):
    """A site of a shared PDL whose share of the consumption is not adjusted:
    its factor is 1 by construction (no Operat category, no heated surface)."""

    site_id: UUID = Field(description="Identifiant du site")
    nom: str = Field(description="Nom du site")
    taux: float = Field(
        description="Part de la consommation du PDL affectée à ce site (0 à 1)"
    )
    motif_absence: AjustementAbsenceEnum = Field(
        description="Pourquoi cette part n'est pas ajustée"
    )


class AjustementSchema(APIModel):
    """Factor applied to a raw consumption, or why there is none.

    ``facteur`` is set when ``consommationAjustee`` is: the adjusted value is
    ``brute × facteur``. Otherwise ``motifAbsence`` says what is missing.
    The station flags let the front-end explain a partial or replaced
    station, and the degree-days of the period (actual and normal) let it
    show why the factor moves from one month to the next.
    ``recalculEnCours`` warns that the site was just modified and that the
    factor or the reason may be stale; ``partAjustee`` and ``sitesNonAjustes``
    tell how much of a shared PDL the factor really adjusts.
    """

    facteur: float | None = Field(
        default=None,
        description="Multiplicateur appliqué à la consommation brute (null = pas d'ajustement)",
    )
    motif_absence: AjustementAbsenceEnum | None = Field(
        default=None,
        description=(
            "Raison de l'absence d'ajustement (null quand facteur est renseigné). "
            "`recalcul_en_cours` : le site vient d'être modifié, le recalcul de ses "
            "facteurs est en attente, relire après son passage"
        ),
    )
    recalcul_en_cours: bool | None = Field(
        default=None,
        description=(
            "Un recalcul climatique du site (ou de l'un des sites du PDL) est en "
            "attente ou en cours : le facteur ou le motif peuvent être périmés. "
            "Null quand aucun site n'est en jeu"
        ),
    )
    part_ajustee: float | None = Field(
        default=None,
        description=(
            "Vues PDL : part des taux de répartition portée par des sites ajustés "
            "(0 à 1) ; un site au facteur 1 par construction (usage sans catégorie "
            "OPERAT, aucune surface chauffée) pèse dans le facteur sans être ajusté, "
            "et la part vaut 0 dès que le PDL n'a pas de facteur (site bloquant, site "
            "unique non ajusté). Null dans les vues par site"
        ),
    )
    sites_non_ajustes: list[SiteNonAjusteSchema] | None = Field(
        default=None,
        description=(
            "Vues PDL : les sites dont la part n'est pas ajustée (facteur 1 par "
            "construction ou site qui bloque le PDL), avec leur taux normalisé et "
            "leur motif ; liste vide quand tous les sites sont ajustés. Null dans "
            "les vues par site"
        ),
    )
    est_complet: bool | None = Field(
        default=None,
        description="Période close avec des degrés-jours complets",
    )
    est_approximatif: bool | None = Field(
        default=None,
        description=(
            "Part chauffée estimée faute de surface déclarée : au moins un bâtiment "
            "du site n'a pas de surface plancher (il ne compte pas dans les parts ; "
            "sans aucune surface plancher, tout le site est compté chauffé), ou au "
            "moins un bâtiment avec surface plancher n'a pas de surface chauffée "
            "déclarée, statut chauffé/refroidi oui ou non précisé (toute sa surface "
            "est comptée chauffée). Jamais vrai sur un facteur OPERAT importé. Null sans "
            "ajustement"
        ),
    )
    station_meteo_id: str | None = Field(
        default=None, description="Numéro Météo-France de la station du site"
    )
    station_nom: str | None = Field(
        default=None, description="Nom de la station (annexe III)"
    )
    statut_normale: StatutNormaleEnum | None = Field(
        default=None,
        description="Fiabilité de la normale 2001-2020 de la station",
    )
    est_station_remplacee: bool | None = Field(
        default=None,
        description="La station de l'annexe est fermée, les réels viennent d'une station de repli",
    )
    dju_chauffage_reel: float | None = Field(
        default=None,
        description="Degrés-jours de chauffage réels de la période (null sans ligne de facteur)",
    )
    dju_chauffage_normale: float | None = Field(
        default=None,
        description="Degrés-jours de chauffage de la normale 2001-2020 sur la même période",
    )
    dju_refroidissement_reel: float | None = Field(
        default=None, description="Degrés-jours de refroidissement réels de la période"
    )
    dju_refroidissement_normale: float | None = Field(
        default=None,
        description="Degrés-jours de refroidissement de la normale sur la même période",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "facteur": 1.1718,
                    "motifAbsence": None,
                    "estComplet": True,
                    "estApproximatif": False,
                    "recalculEnCours": False,
                    "partAjustee": 0.6,
                    "sitesNonAjustes": [
                        {
                            "siteId": "3f2504e0-4f89-11d3-9a0c-0305e82c3301",
                            "nom": "Église Saint-Martin",
                            "taux": 0.4,
                            "motifAbsence": "usage_sans_categorie",
                        }
                    ],
                    "stationMeteoId": "01089001",
                    "stationNom": "Ambérieu-en-Bugey",
                    "statutNormale": "complete",
                    "estStationRemplacee": False,
                    "djuChauffageReel": 412.0,
                    "djuChauffageNormale": 482.3,
                    "djuRefroidissementReel": 0.0,
                    "djuRefroidissementNormale": 0.0,
                },
                {
                    "facteur": None,
                    "motifAbsence": "periode_incomplete",
                    "estComplet": False,
                    "estApproximatif": False,
                    "recalculEnCours": False,
                    "partAjustee": 1.0,
                    "sitesNonAjustes": [],
                    "stationMeteoId": "01089001",
                    "stationNom": "Ambérieu-en-Bugey",
                    "statutNormale": "complete",
                    "estStationRemplacee": False,
                    "djuChauffageReel": 96.5,
                    "djuChauffageNormale": 143.0,
                    "djuRefroidissementReel": 0.0,
                    "djuRefroidissementNormale": 0.0,
                },
                {
                    "facteur": None,
                    "motifAbsence": "recalcul_en_cours",
                    "recalculEnCours": True,
                    "partAjustee": None,
                    "sitesNonAjustes": None,
                },
            ]
        }
    )
