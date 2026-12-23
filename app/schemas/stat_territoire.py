"""Schemas for the partner per-département statistics endpoint
(``GET /partner/v1/stats/territoires``)."""

from datetime import datetime

from pydantic import Field

from app.schemas.base import APIModel


class StatsDepartementSchema(APIModel):
    """Sites and organismes of one département.

    organisme_public carries no geography: a site is placed by the INSEE code
    of its main address (BAN), and an OP with an account in the département
    where it has the most localised sites."""

    code: str = Field(
        description=(
            "Code du département (01 à 95, 2A, 2B, 971 à 976) : deux premiers "
            "caractères du code INSEE de l'adresse principale du site, trois pour "
            "l'outre-mer"
        )
    )
    sites: int
    surface_m2: float = Field(description="Somme des surface_totale des sites")
    sites_organismes_avec_compte: int = Field(
        description="Sites dont l'OP propriétaire a au moins un rôle direct"
    )
    organismes_avec_compte: int = Field(
        description=(
            "OP avec au moins un rôle direct rattachés au département (celui où "
            "ils ont le plus de sites localisés ; à égalité, le plus petit code)"
        )
    )
    pdls: int = Field(description="PDL des OP rattachés au département")
    consentements: int = Field(
        description="OP rattachés au département ayant un consentement de collecte actif"
    )


class PartnerStatsTerritoiresResponse(APIModel):
    """Platform deployment per département. A snapshot at request time."""

    date_calcul: datetime
    departements: list[StatsDepartementSchema] = Field(
        description="Départements avec au moins un site localisé, triés par code"
    )
    sites_sans_departement: int = Field(
        description="Sites sans adresse principale normalisée, non rattachables"
    )
    organismes_sans_departement: int = Field(
        description="OP avec au moins un rôle direct dont aucun site n'est localisé"
    )
