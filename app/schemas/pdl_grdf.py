"""Schemas for the GRDF-specific PDL distributor payload.

These types describe what is extracted from the GRDF ADICT
``donnees_contractuelles`` and ``donnees_techniques`` answers of a PCE and
exposed through ``GET /pdls/verify-distributor``.
"""

from datetime import date

from pydantic import Field

from app.schemas.base import APIModel


class PDLGrdfAdresseInstallationResponse(APIModel):
    numero_rue: str | None = None
    nom_rue: str | None = None
    complement_adresse: str | None = None
    code_postal: str | None = None
    commune: str | None = None


class PDLGrdfDataResponse(APIModel):
    frequence_releve: str | None = Field(
        default=None,
        description="Code GRDF de la fréquence de relève (6M, 1M, MM, JJ).",
    )
    date_mes: date | None = None
    matricule_compteur: str | None = None
    consommation_annuelle_reference: float | None = None
    profil_consommation: str | None = None
    option_tarifaire: str | None = None
    est_communicant: bool | None = None
    adresse_installation: PDLGrdfAdresseInstallationResponse | None = None
