"""Schemas for the Enedis-specific PDL distributor payload.

These types describe what is extracted from the Enedis SGE
``consulterDonneesTechniquesContractuelles`` SOAP response and exposed to the
front-end so it can pre-fill the PDL creation form.
"""

from app.schemas.base import APIModel


class PDLEnedisAdresseInstallationResponse(APIModel):
    escalier_etage_appartement: str | None = None
    batiment: str | None = None
    numero_et_nom_voie: str | None = None
    lieu_dit: str | None = None
    code_postal: str | None = None
    commune: str | None = None


class PDLEnedisDataResponse(APIModel):
    marque_modele: str | None = None
    puissance_souscrite: float | None = None
    tarif: str | None = None
    description: str | None = None
    est_communicant: bool | None = None
    adresse_installation: PDLEnedisAdresseInstallationResponse | None = None
