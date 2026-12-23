"""Pydantic schemas for the Enedis consumption retrieval endpoints.

``POST /pdl/{pdl_id}/fetch-consommations`` validates synchronously, defers
the retrieval to the Procrastinate worker and answers 202 with a job id
(``FetchConsommationsEnedisQueuedResponse``); the job is then polled via
``GET /pdl/{pdl_id}/fetch-consommations?jobId=...``
(``FetchConsommationsEnedisJobResponse``). The retrieved values land in the
``consommation_pdl`` API fields (``consommation_api``, ``api_provider``,
``api_updated_at``, ``api_nature``); manual fields are never touched.

The same endpoints serve the gas PDLs (GRDF) with the same request and
answer shapes: the distributor-neutral ``FetchConsommations*`` aliases at
the end of the module are the names the route uses.
"""

from datetime import date

from pydantic import Field

from app.enums.worker_job_status import WorkerJobStatusEnum
from app.schemas.base import APIModel


class FetchConsommationsEnedisParams(APIModel):
    """Optional date range for the retrieval (defaults computed server-side)."""

    date_debut: date | None = Field(
        default=None,
        description=(
            "Début de la plage à récupérer (ramené au 1er du mois). "
            "Défaut et minimum : premier mois complet dans la profondeur "
            "d'historique du distributeur (Enedis : 36 mois glissants ; "
            "GRDF : 5 ans, dans le périmètre du droit d'accès)."
        ),
    )
    date_fin: date | None = Field(
        default=None,
        description=(
            "Fin de la plage à récupérer (mois inclus). "
            "Défaut et maximum : dernier mois révolu."
        ),
    )


class FetchConsommationsEnedisResponse(APIModel):
    """Summary of an executed Enedis consumption retrieval for one PDL.

    Returned by the execution core (worker side) and logged with the job;
    not served by the API — the endpoints answer with the queued/job
    schemas below.
    """

    mois_recuperes: int = Field(
        description="Nombre de mois retournés par Enedis et persistés"
    )
    mois_crees: int = Field(description="Nombre de lignes de consommation créées")
    mois_mis_a_jour: int = Field(
        description="Nombre de lignes de consommation mises à jour"
    )
    date_debut_effective: date = Field(
        description="Début effectif de la plage récupérée"
    )
    date_fin_effective: date = Field(
        description="Fin effective de la plage récupérée (dernier jour du mois)"
    )
    avertissements: list[str] = Field(
        default_factory=list,
        description="Avertissements (plage tronquée, mesures ignorées...)",
    )


class FetchConsommationsEnedisQueuedResponse(APIModel):
    """Acknowledgement of a queued Enedis consumption retrieval (202)."""

    job_id: int = Field(description="Identifiant du job de récupération à suivre")
    status: WorkerJobStatusEnum = Field(description="Statut initial du job (queued)")
    date_debut_effective: date = Field(
        description="Début effectif de la plage qui sera récupérée"
    )
    date_fin_effective: date = Field(
        description="Fin effective de la plage qui sera récupérée "
        "(dernier jour du mois)"
    )
    avertissements: list[str] = Field(
        default_factory=list,
        description="Avertissements de validation (plage tronquée...)",
    )


class FetchConsommationsEnedisJobParams(APIModel):
    """Query parameters of the job-status endpoint."""

    job_id: int = Field(description="Identifiant du job renvoyé par le POST")


class FetchConsommationsEnedisJobResponse(APIModel):
    """Current status of an Enedis consumption retrieval job."""

    job_id: int = Field(description="Identifiant du job de récupération")
    status: WorkerJobStatusEnum = Field(description="Statut du job")


# Distributor-neutral names: the fetch-consommations endpoints dispatch on the
# PDL's energy (Enedis for electricity, GRDF for natural gas).
FetchConsommationsParams = FetchConsommationsEnedisParams
FetchConsommationsQueuedResponse = FetchConsommationsEnedisQueuedResponse
FetchConsommationsJobParams = FetchConsommationsEnedisJobParams
FetchConsommationsJobResponse = FetchConsommationsEnedisJobResponse
