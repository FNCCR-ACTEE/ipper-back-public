"""Schemas for the site import endpoint."""

from pydantic import Field

from app.schemas.base import APIModel


class SiteImportWarningSchema(APIModel):
    """Avertissement émis lors de l'import CSV."""

    op_id: str = Field(..., description="SIREN de l'OP concerné")
    site_nom: str | None = Field(None, description="Nom du site concerné")
    batiment_nom: str | None = Field(None, description="Nom du bâtiment concerné")
    champ: str | None = Field(None, description="Champ concerné (ex: usage_principal)")
    message: str = Field(..., description="Description de l'avertissement")


class SiteImportOpDetailSchema(APIModel):
    """Per-OP detail after a CSV import."""

    op_id: str = Field(..., description="SIREN de l'OP")
    sites_crees: int = Field(..., description="Nombre de sites créés")
    batiments_crees: int = Field(..., description="Nombre de bâtiments créés")
    sites_supprimes: int = Field(..., description="Nombre de sites supprimés")
    batiments_supprimes: int = Field(..., description="Nombre de bâtiments supprimés")
    pdls_crees: int = Field(0, description="Nombre de PDLs créés")
    pdls_supprimes: int = Field(0, description="Nombre de PDLs supprimés")
    avertissements: list[SiteImportWarningSchema] = Field(
        default_factory=list, description="Avertissements pour cet OP"
    )


class SiteImportOpDetailErreurSchema(APIModel):
    """Per-OP error details"""

    op_id: str = Field(..., description="SIREN de l'OP")
    erreur: str = Field(..., description="Details de l'erreur")


class SiteImportResponse(APIModel):
    """Response returned by POST /sites/import."""

    ops_traites: int = Field(..., description="Nombre d'OPs traités")
    sites_crees: int = Field(..., description="Total sites créés")
    batiments_crees: int = Field(..., description="Total bâtiments créés")
    sites_supprimes: int = Field(..., description="Total sites supprimés")
    batiments_supprimes: int = Field(..., description="Total bâtiments supprimés")
    pdls_crees: int = Field(0, description="Total PDLs créés")
    pdls_supprimes: int = Field(0, description="Total PDLs supprimés")
    details: list[SiteImportOpDetailSchema] = Field(
        default_factory=list, description="Détails par OP"
    )
    ops_en_erreur: list[SiteImportOpDetailErreurSchema] = Field(
        default_factory=list, description="Détails des OPs en erreur"
    )
    avertissements: list[SiteImportWarningSchema] = Field(
        default_factory=list,
        description="Avertissements globaux (OPs non trouvés, etc.)",
    )
