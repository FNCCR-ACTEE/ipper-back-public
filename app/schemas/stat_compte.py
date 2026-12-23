"""Schemas for the partner account list endpoint
(``GET /partner/v1/stats/comptes``)."""

from datetime import date, datetime

from pydantic import Field, field_validator

from app.schemas.base import APIModel
from app.schemas.stat_activite import StatsConnexionsUtilisateurSchema
from app.utils.stat_periode import MIN_PERIODE_DATE, today_paris


class StatsComptesParams(APIModel):
    """Query parameters of the account list."""

    actions_depuis: date | None = Field(
        default=None,
        ge=MIN_PERIODE_DATE,
        description=(
            "Premier jour inclus de jours_action (YYYY-MM-DD, jour civil "
            "Europe/Paris). Maximum : aujourd'hui. Défaut : tout le journal des "
            "actions (audit_activity), alimenté depuis le 2026-03-31. Un appelant "
            "qui garde l'historique ne demande que le récent"
        ),
    )

    @field_validator("actions_depuis")
    @classmethod
    def _pas_dans_le_futur(cls, actions_depuis: date | None) -> date | None:
        if actions_depuis and actions_depuis > today_paris():
            raise ValueError("actions_depuis ne peut pas être dans le futur")
        return actions_depuis


class StatsCompteSchema(StatsConnexionsUtilisateurSchema):
    """One account, whatever its login counter."""

    email: str
    type_op: str | None = Field(
        description="Valeur brute de organisme_public.type_op de op_id"
    )
    role_global: str | None = Field(
        description="Rôle global IPPER du compte ; None pour un compte de collectivité"
    )
    cree_le: datetime = Field(description="Création du compte (Europe/Paris)")
    jours_action: list[date] = Field(
        description=(
            "Jours distincts (Europe/Paris) avec au moins une action du compte dans "
            "le journal, à partir de actions_depuis, croissants"
        )
    )


class PartnerStatsComptesResponse(APIModel):
    """Every account of the platform, for partner reporting tools."""

    date_calcul: datetime = Field(description="Instant du calcul (Europe/Paris)")
    comptes: list[StatsCompteSchema] = Field(
        description="Tous les comptes, quel que soit leur statut, triés par user_id"
    )
