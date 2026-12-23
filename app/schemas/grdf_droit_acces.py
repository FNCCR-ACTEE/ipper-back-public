from datetime import date, datetime
from uuid import UUID

from pydantic import ConfigDict, Field

from app.enums.grdf_droit_acces_etat import GrdfDroitAccesEtatEnum
from app.enums.grdf_statut_controle_preuve import GrdfStatutControlePreuveEnum
from app.schemas.base import APIModel


class GrdfDroitAccesResponse(APIModel):
    """A GRDF ADICT access right of a gas PDL.

    ``etat`` is ``None`` when the declaration did not go through; the reason
    is then in ``last_code_statut`` / ``last_message``.
    """

    id: UUID
    pdl_id: UUID
    consentement_id: UUID
    id_droit_acces: str | None = None
    etat: GrdfDroitAccesEtatEnum | None = None
    role_tiers: str | None = None
    code_postal: str | None = None
    statut_controle_preuve: GrdfStatutControlePreuveEnum | None = None
    date_limite_transmission_preuve: date | None = None
    date_debut: date | None = None
    date_fin: date | None = None
    date_debut_perimetre_conso: date | None = None
    date_fin_perimetre_conso: date | None = None
    a_perimetre_contractuelles: bool | None = None
    a_perimetre_techniques: bool | None = None
    a_perimetre_informatives: bool | None = None
    a_perimetre_publiees: bool | None = None
    last_code_statut: str | None = None
    last_message: str | None = None
    source_revocation: str | None = None
    source_obsolescence: str | None = None
    source_refus: str | None = None
    declared_at: datetime | None = None
    synced_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class GrdfDroitAccesSummary(APIModel):
    """Access rights of a GRDF consent, counted by state."""

    par_etat: dict[str, int] = Field(
        default_factory=dict,
        description=(
            "Nombre de droits par état GRDF ; la clé 'non_declare' compte les "
            "déclarations qui n'ont pas abouti."
        ),
    )
    preuves_en_attente: int = Field(
        0, description="Droits pour lesquels GRDF attend une preuve de consentement."
    )


class GrdfDroitAccesRelanceResponse(APIModel):
    """Answer of the manual re-declaration of a PDL access right."""

    pdl_id: UUID
    queued: bool = Field(
        description="Faux si une déclaration est déjà en file pour ce PDL."
    )
