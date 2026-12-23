import logging
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.openapi.models import Example
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.pdl_export import EXPORT_HEADERS, SHEET_TITLE
from app.controllers.dependencies.authorization import current_user_dependency
from app.core.constants import MEDIA_TYPE
from app.db.database import get_db
from app.enums.energy_type import EnergyTypeEnum
from app.enums.module import ModuleEnum
from app.enums.pdl_class import PDLClassEnum
from app.enums.permission import PermissionEnum
from app.enums.type_rattachement_pdl import TypeRattachementPDLEnum
from app.exceptions.batiment import BatimentNotFoundError
from app.exceptions.enedis import EnedisSgeApiError, EnedisSgeTimeoutError
from app.exceptions.grdf import GrdfError, GrdfTimeoutError
from app.exceptions.pdl import (
    PDLEclairageSansRepartitionError,
    PDLIdentifierAlreadyExistsError,
    PDLNotFoundError,
)
from app.models import PDL
from app.schemas.consommation_pdl_enedis import (
    FetchConsommationsJobParams,
    FetchConsommationsJobResponse,
    FetchConsommationsParams,
    FetchConsommationsQueuedResponse,
)
from app.schemas.energie import FacteursConversionEnergieResponse
from app.schemas.grdf_droit_acces import (
    GrdfDroitAccesRelanceResponse,
    GrdfDroitAccesResponse,
)
from app.schemas.pagination import ListResponse
from app.schemas.pdl import (
    ENERGY_TYPE_TO_PDL_TYPE_MAPPING,
    DistributionPDLRequest,
    PDLCheckIdentifierChecksSchema,
    PDLCheckIdentifierParams,
    PDLCheckIdentifierResponse,
    PDLCreate,
    PDLDeleteParams,
    PDLDeletionSummaryResponse,
    PDLEauResponse,
    PDLElectriciteResponse,
    PDLExportParams,
    PDLGazNaturelResponse,
    PDLListParams,
    PDLOffNetworkResponse,
    PDLRattachementSummaryResponse,
    PDLRCURFUResponse,
    PDLUpdate,
    RattachementPDLRequest,
    RattachementSitesBatimentsRequest,
)
from app.schemas.pdl_distributor import (
    PDLVerifyDistributorParams,
    PDLVerifyDistributorResponse,
)
from app.services import (
    consommation_pdl_enedis as consommation_pdl_enedis_service,
    consommation_pdl_grdf as consommation_pdl_grdf_service,
    grdf_droit_acces as grdf_droit_acces_service,
    pdl as pdl_service,
    pdl_enedis as pdl_enedis_service,
    pdl_grdf as pdl_grdf_service,
)
from app.services.authorization import authorize, load_and_authorize
from app.services.organisme_public import get_op_name_by_id
from app.services.pdl_export import build_export_rows, filter_pdls_by_search
from app.services.site import (
    validate_op_batiments_consistency,
    validate_op_sites_consistency,
)
from app.utils.excel import export_rows_to_simple_excel, make_pdl_export_filename


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/pdls", dependencies=[Depends(current_user_dependency)])


@router.get(
    "",
    summary="List PDLs",
    description="Returns list of PDLs",
    responses={
        200: {"description": "Success"},
        404: {"description": "Site or OP does not exist"},
    },
    status_code=200,
)
async def list_pdls(
    params: Annotated[PDLListParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.energies_pdl,
        op_from="query:op_id:OrganismePublic|query:site_id:Site",
    ),
    db: AsyncSession = Depends(get_db),
) -> ListResponse[
    PDLElectriciteResponse
    | PDLGazNaturelResponse
    | PDLRCURFUResponse
    | PDLOffNetworkResponse
    | PDLEauResponse
]:
    filters = pdl_service.PDLFilterCriteria(
        site_id=params.site_id,
        op_id=params.op_id,
        type_rattachement=params.type_rattachement,
        type_energie=params.type_energie,
    )

    pdls = await pdl_service.get_pdls(db, filters=filters)
    count = len(pdls)

    latest_dates = await pdl_service.get_latest_data_dates(db, pdls)

    return ListResponse(
        items=[
            await pdl_service.build_pdl_response(pdl, latest_dates.get(pdl.id))
            for pdl in pdls
        ],
        total=count,
    )


@router.get(
    "/export",
    summary="Exporter la liste des PDL en Excel",
    description=(
        "Exporte les PDL d'un organisme public au format .xlsx, une ligne par "
        "PDL, avec les filtres de la liste : type d'énergie, type de "
        "rattachement, recherche. Une valeur absente est remplacée par "
        "« Manquant ». Le nom du fichier "
        "(`IPPER_PDL_{collectivité}_{AAAA-MM-JJ}.xlsx`) est dans l'en-tête "
        "`Content-Disposition`."
    ),
    response_class=StreamingResponse,
    responses={
        200: {"description": "Fichier Excel", "content": {MEDIA_TYPE: {}}},
        422: {
            "description": (
                "Paramètre invalide, ou organisme public introuvable ou non accessible"
            )
        },
    },
    status_code=200,
)
async def export_pdls_xlsx(
    params: Annotated[PDLExportParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.energies_pdl,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    filters = pdl_service.PDLFilterCriteria(
        op_id=params.op_id,
        types_energie=params.type_energie,
        types_rattachement=params.type_rattachement,
    )
    pdls = filter_pdls_by_search(
        await pdl_service.get_pdls(db, filters=filters), params.search
    )
    latest_dates = await pdl_service.get_latest_data_dates(db, pdls)

    buffer = export_rows_to_simple_excel(
        build_export_rows(pdls, latest_dates), EXPORT_HEADERS, SHEET_TITLE
    )
    filename = make_pdl_export_filename(await get_op_name_by_id(db, params.op_id))
    return StreamingResponse(
        buffer,
        media_type=MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/facteurs-conversion-energie",
    response_model=FacteursConversionEnergieResponse,
    summary="Lister les facteurs de conversion en kWh d'énergie finale",
    description=(
        "Référentiel des facteurs de conversion des énergies des PDL vers le "
        "kWh d'énergie finale (PCI) : pour chaque couple (énergie, unité "
        "d'achat), le facteur de l'annexe I de l'arrêté du 10 avril 2020, "
        "celui qu'applique OPERAT.\n\n"
        "C'est la table qui produit tous les `quantiteKwh` de l'API "
        "(consommations, livraisons, agrégations) ; une quantité saisie en kWh "
        "sur une énergie absente de la table compte pour 1. Liste figée côté "
        "back : un nouvel arrêté change la table et sa `version`, et "
        "s'applique à tout l'historique."
    ),
)
async def list_energy_conversion_rates() -> FacteursConversionEnergieResponse:
    return pdl_service.list_energy_conversion_rates()


@router.get(
    "/check-identifier",
    summary="Validate a PDL identifier (format + uniqueness in IPPER)",
    description=(
        "Returns the local validation status of a PDL identifier for the "
        "given energy type and OP. No external call is made. Always returns "
        "200 — invalid format is reported in the `checks.formatValid` field, "
        "not as an HTTP error. For distributor-side verification + data "
        "fetch, use `GET /pdls/verify-distributor`."
    ),
    responses={200: {"description": "Validation result"}},
    status_code=200,
)
async def check_identifier(
    params: Annotated[PDLCheckIdentifierParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.energies_pdl,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> PDLCheckIdentifierResponse:
    energy_class = ENERGY_TYPE_TO_PDL_TYPE_MAPPING[params.type_energie]

    format_valid = pdl_service.check_pdl_format(
        params.pdl_identifier, params.type_energie
    )
    conflict = await pdl_service.get_conflicting_pdl_by_identifier(
        db, params.pdl_identifier, energy_class, params.op_id
    )

    checks = PDLCheckIdentifierChecksSchema(
        format_valid=format_valid,
        unique=conflict is None,
    )
    return PDLCheckIdentifierResponse(
        valid=checks.format_valid and checks.unique,
        checks=checks,
    )


@router.get(
    "/verify-distributor",
    summary="Verify a PDL identifier with its distributor and fetch technical data",
    description=(
        "Generic distributor verification + technical data fetch. Dispatches "
        "by typeEnergie: `electricite` → Enedis SGE, `gaz_naturel` → GRDF "
        "ADICT (`distributeur='grdf'` in the response). Other energy types "
        "are not supported yet and return 501. "
        "When the OP has an active provider consent, the response includes "
        "the full payload; otherwise a partial payload is returned with "
        "`consentGiven=false`. Read-only pre-fill helper: nothing is "
        "persisted — the PDL's computed `distributeur`/`est_communicant` fields "
        "are stored by the asynchronous verification task run at creation.\n\n"
        "GRDF only serves a PCE holding an active access right, which exists "
        "once the PDL is created under an active GRDF consent: without it no "
        "call is made and the response is `exists=null`, `consentGiven=false`, "
        "`code='GRDF_DROIT_ACCES_REQUIS'`. A GRDF timeout or failure is "
        "returned as a 200 with `exists=null` (existence unknown) and "
        "`code='GRDF_TIMEOUT'` / `'GRDF_ERROR'`. A gas "
        "identifier must be a GRDF PCE (14 digits, or GI + 6 digits)."
    ),
    responses={
        200: {"description": "Verification result and distributor data when available"},
        400: {"description": "Invalid PDL identifier format"},
        501: {"description": "Distributor not supported yet for this energy type"},
    },
    status_code=200,
)
async def verify_distributor(
    params: Annotated[PDLVerifyDistributorParams, Query()],
    _auth=authorize(
        PermissionEnum.read,
        ModuleEnum.energies_pdl,
        op_from="query:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> PDLVerifyDistributorResponse:
    if not pdl_service.check_pdl_format(params.pdl_identifier, params.type_energie):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid PDL identifier format for {params.type_energie.value}",
        )

    if params.type_energie == EnergyTypeEnum.electricite:
        try:
            return await pdl_enedis_service.fetch_enedis_data(
                db, params.pdl_identifier, params.op_id
            )
        except EnedisSgeTimeoutError:
            return PDLVerifyDistributorResponse(
                exists=False,
                consent_given=False,
                code="SGE_TIMEOUT",
                libelle="Le service Enedis SGE n'a pas répondu dans les temps.",
            )
        except EnedisSgeApiError as exc:
            return PDLVerifyDistributorResponse(
                exists=False,
                consent_given=False,
                code="SGE_ERROR",
                libelle=exc.message,
            )

    if params.type_energie == EnergyTypeEnum.gaz_naturel:
        if not pdl_grdf_service.is_pce_identifier(params.pdl_identifier):
            raise HTTPException(
                status_code=400,
                detail="Invalid PCE identifier format for gaz_naturel",
            )
        try:
            return await pdl_grdf_service.fetch_grdf_data(
                db, params.pdl_identifier, params.op_id
            )
        except GrdfTimeoutError as exc:
            return PDLVerifyDistributorResponse(
                exists=None,
                consent_given=False,
                code="GRDF_TIMEOUT",
                libelle=exc.message,
                distributeur=pdl_grdf_service.DISTRIBUTEUR_GRDF,
            )
        except GrdfError as exc:
            logger.warning("GRDF verification of a PCE failed: %s", exc.message)
            return PDLVerifyDistributorResponse(
                exists=None,
                consent_given=False,
                code="GRDF_ERROR",
                libelle=exc.message,
                distributeur=pdl_grdf_service.DISTRIBUTEUR_GRDF,
            )

    raise HTTPException(
        status_code=501,
        detail=f"Distributor not supported yet for typeEnergie={params.type_energie.value}",
    )


@router.get(
    "/{pdl_id}",
    summary="Get a single PDL",
    description="Returns data for a single PDL",
    responses={
        200: {"description": "Success"},
        404: {"description": "PDL not found"},
    },
    status_code=200,
)
async def retrieve_pdl(
    pdl: Annotated[
        PDL,
        Depends(
            load_and_authorize(
                "pdl_id", PDL, PermissionEnum.read, ModuleEnum.energies_pdl
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> (
    PDLElectriciteResponse
    | PDLGazNaturelResponse
    | PDLRCURFUResponse
    | PDLOffNetworkResponse
    | PDLEauResponse
):
    # Refetch pdl for polymorphism
    pdl = await pdl_service.get_pdl(db, pdl.id)

    latest_dates = await pdl_service.get_latest_data_dates(db, [pdl])

    return await pdl_service.build_pdl_response(pdl, latest_dates.get(pdl.id))


update_pdl_examples: dict[str, Example] = {
    "update_pdl_electricite": {
        "summary": "Mise à jour PDL Electricite",
        "description": "Mets à jour un PDL de type electricité.",
        "value": {
            "typeEnergie": "electricite",
            "customIdentifier": "PDL_00007",
            "position": {
                "type": "Point",
                "coordinates": [2.4255611, 48.8481729],
            },
            "description": "PDL Description",
            "contrat": {
                "identifiant": "0000111",
                "fournisseur": "Enedis",
                "dateDebut": "2025-01-01",
                "dateFin": "2025-12-31",
                "tarif": "C1",
                "puissanceSouscrite": 9,
            },
            "marqueModele": "Linky",
            "dateMiseEnService": "2025-01-02",
            "estCommunicant": True,
        },
    },
    "update_distribution_batiments": {
        "summary": "Mise à jour distribution par bâtiments",
        "description": (
            "Mets à jour la distribution par bâtiments — peut couvrir plusieurs "
            "sites du même OP. Chaque site liste ses bâtiments et leurs %."
        ),
        "value": {
            "distribution": {
                "items": [
                    {
                        "siteId": "123e4567-e89b-12d3-a456-426614174010",
                        "batiments": [
                            {
                                "batimentId": "123e4567-e89b-12d3-a456-426614174000",
                                "percentage": 45,
                            },
                            {
                                "batimentId": "123e4567-e89b-12d3-a456-426614174001",
                                "percentage": 55,
                            },
                        ],
                    },
                ],
            },
        },
    },
    "update_distribution_sites": {
        "summary": "Mise à jour distribution par sites",
        "description": "Mets à jour la distribution du PDL entre plusieurs sites (mode site flat).",
        "value": {
            "distribution": {
                "items": [
                    {
                        "siteId": "123e4567-e89b-12d3-a456-426614174000",
                        "percentage": 70,
                    },
                    {
                        "siteId": "123e4567-e89b-12d3-a456-426614174001",
                        "percentage": 30,
                    },
                ],
            },
        },
    },
}


async def _validate_distribution_consistency(
    db: AsyncSession,
    op_id: str,
    distribution: DistributionPDLRequest,
) -> None:
    """Validate the hierarchical distribution against ``op_id``.

    All declared sites must belong to the OP. For batiments-mode items, the
    Pydantic layer has already enforced uniform mode and exclusivity per site,
    so we additionally check that every batiment exists, belongs to the OP,
    and is rooted under its declared parent ``site_id``.
    """
    if not distribution.items:
        return

    await validate_op_sites_consistency(
        db,
        op_id=op_id,
        site_ids=[item.site_id for item in distribution.items],
    )

    all_batiment_ids = [
        bat.batiment_id for item in distribution.items for bat in item.batiments
    ]
    if not all_batiment_ids:
        return

    batiments_to_sites = await validate_op_batiments_consistency(
        db,
        op_id=op_id,
        batiment_ids=all_batiment_ids,
    )
    for item in distribution.items:
        for bat in item.batiments:
            actual_site_id = batiments_to_sites.get(bat.batiment_id)
            if actual_site_id != item.site_id:
                raise BatimentNotFoundError(bat.batiment_id)


@router.patch(
    "/{pdl_id}",
    summary="Update a single PDL",
    description="Updates data for a single PDL. Note: typeEnergie is mandatory and MUST match the typeEnergie of the existing PDL",
    responses={
        200: {"description": "PDL updated successfully"},
        400: {"description": "Validation error"},
    },
    status_code=200,
)
async def update_pdl(
    pdl: Annotated[
        PDL,
        Depends(
            load_and_authorize(
                "pdl_id", PDL, PermissionEnum.write, ModuleEnum.energies_pdl
            )
        ),
    ],
    payload: Annotated[PDLUpdate, Body(openapi_examples=update_pdl_examples)],
    db: AsyncSession = Depends(get_db),
) -> (
    PDLElectriciteResponse
    | PDLGazNaturelResponse
    | PDLRCURFUResponse
    | PDLOffNetworkResponse
    | PDLEauResponse
):
    # Refetch pdl for polymorphism
    pdl = await pdl_service.get_pdl(db, pdl.id)

    # Editing pdl_identifier is only allowed for off-network PDLs, so only that
    # update schema carries the field. Guard the
    # (pdl_identifier, energy_class, op_id) unique index when the identifier
    # actually changes (an unchanged value would match the PDL's own row).
    new_pdl_identifier = getattr(payload, "pdl_identifier", None)
    if new_pdl_identifier is not None and new_pdl_identifier != pdl.pdl_identifier:
        energy_class = ENERGY_TYPE_TO_PDL_TYPE_MAPPING[payload.type_energie]
        conflict = await pdl_service.get_conflicting_pdl_by_identifier(
            db, new_pdl_identifier, energy_class, pdl.op_id
        )
        if conflict is not None:
            raise PDLIdentifierAlreadyExistsError(
                pdl_identifier=new_pdl_identifier,
                energy_class=conflict.energy_class,
            )

    distribution = payload.distribution
    if distribution is not None:
        # A public lighting PDL is never distributed over sites: switching
        # it back goes through PUT /pdls/:pdl_id/rattachement.
        if pdl.type_rattachement == TypeRattachementPDLEnum.armoire_eclairage:
            raise PDLEclairageSansRepartitionError(pdl.id)
        await _validate_distribution_consistency(db, pdl.op_id, distribution)

    # A body without typeEnergie (PDLDistributionOnlyUpdate) only carries a
    # distribution: nothing to update on the PDL row itself. This is the
    # payload used to (re)attach an orphan PDL to its sites (IS-2020).
    if getattr(payload, "type_energie", None) is not None:
        updated_pdl = await pdl_service.update_pdl(db, pdl, payload)
    else:
        updated_pdl = pdl

    if distribution is not None:
        await pdl_service.apply_distribution_pdl(db, updated_pdl, distribution)

    pdl = await pdl_service.get_pdl(db, updated_pdl.id)

    latest_dates = await pdl_service.get_latest_data_dates(db, [pdl])

    return await pdl_service.build_pdl_response(pdl, latest_dates.get(pdl.id))


change_rattachement_examples: dict[str, Example] = {
    "vers_eclairage_public": {
        "summary": "Passer un PDL en éclairage public",
        "description": "Supprime la répartition et crée l'armoire du compteur.",
        "value": {
            "type": "armoire_eclairage",
            "armoire": {
                "nom": "Armoire place de la Mairie",
                "adressePrincipale": "92040_0000_00012",
            },
        },
    },
    "vers_sites_batiments": {
        "summary": "Rattacher un compteur d'éclairage public à un site",
        "description": "Supprime l'armoire et répartit le PDL sur un site.",
        "value": {
            "type": "sites_batiments",
            "distribution": {
                "items": [
                    {
                        "siteId": "123e4567-e89b-12d3-a456-426614174000",
                        "percentage": 100,
                    }
                ]
            },
        },
    },
}


@router.get(
    "/{pdl_id}/rattachement-summary",
    summary="Get the recap of a change of attachment of a PDL",
    description=(
        "Aperçu, sans rien modifier, d'un changement de rattachement : "
        "rattachement actuel et cible, répartition sur les sites et bâtiments "
        "ou armoire qui seraient supprimées, et volumes de consommations et "
        "livraisons, conservés."
    ),
    responses={
        200: {"description": "Success"},
        404: {"description": "PDL introuvable"},
        422: {"description": "Un PDL non électricité ne peut pas passer en éclairage"},
    },
    status_code=200,
)
async def get_pdl_rattachement_summary(
    pdl: Annotated[
        PDL,
        Depends(
            load_and_authorize(
                "pdl_id", PDL, PermissionEnum.write, ModuleEnum.energies_pdl
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> PDLRattachementSummaryResponse:
    # Refetch pdl for its distribution and armoire
    pdl = await pdl_service.get_pdl(db, pdl.id)
    return await pdl_service.get_pdl_rattachement_summary(db, pdl)


@router.put(
    "/{pdl_id}/rattachement",
    summary="Change what a PDL is attached to",
    description=(
        "Fait passer un PDL de « Sites et bâtiments » à « Éclairage public » "
        "(électricité seulement), ou inversement, en une seule opération.\n\n"
        "- Vers `armoire_eclairage` : la répartition sur les sites et bâtiments "
        "est supprimée ; une armoire (nom et/ou adresse BAN) peut être "
        "renseignée.\n"
        "- Vers `sites_batiments` : l'armoire est supprimée ; une répartition "
        "sur au moins un site est obligatoire.\n\n"
        "La perte est définitive : revenir au rattachement précédent ne "
        "restaure ni l'ancienne répartition ni l'ancienne armoire. Le numéro, "
        "les informations du point de livraison, le consentement et "
        "l'historique des consommations sont conservés."
    ),
    responses={
        200: {"description": "Rattachement modifié"},
        404: {"description": "PDL introuvable"},
        409: {"description": "Le PDL a déjà ce rattachement"},
        422: {"description": "Rattachement incompatible ou répartition invalide"},
    },
    status_code=200,
)
async def replace_pdl_rattachement(
    pdl: Annotated[
        PDL,
        Depends(
            load_and_authorize(
                "pdl_id", PDL, PermissionEnum.write, ModuleEnum.energies_pdl
            )
        ),
    ],
    payload: Annotated[
        RattachementPDLRequest, Body(openapi_examples=change_rattachement_examples)
    ],
    db: AsyncSession = Depends(get_db),
) -> (
    PDLElectriciteResponse
    | PDLGazNaturelResponse
    | PDLRCURFUResponse
    | PDLOffNetworkResponse
    | PDLEauResponse
):
    # Refetch pdl for polymorphism
    pdl = await pdl_service.get_pdl(db, pdl.id)

    if isinstance(payload, RattachementSitesBatimentsRequest):
        await _validate_distribution_consistency(db, pdl.op_id, payload.distribution)

    await pdl_service.change_rattachement(db, pdl, payload)

    pdl = await pdl_service.get_pdl(db, pdl.id)
    latest_dates = await pdl_service.get_latest_data_dates(db, [pdl])
    return await pdl_service.build_pdl_response(pdl, latest_dates.get(pdl.id))


create_pdl_examples: dict[str, Example] = {
    "create_pdl_electricite": {
        "summary": "Création de PDL Electricite",
        "description": "Crée un PDL de type electricité.",
        "value": {
            "opId": "219400801",
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678901234",
            "customIdentifier": "PDL_00007",
            "position": {
                "type": "Point",
                "coordinates": [2.4255611, 48.8481729],
            },
            "description": "PDL Description",
            "contrat": {
                "identifiant": "0000111",
                "fournisseur": "Enedis",
                "dateDebut": "2025-01-01",
                "dateFin": "2025-12-31",
                "tarif": "C1",
                "puissanceSouscrite": 9,
            },
            "marqueModele": "Linky",
            "dateMiseEnService": "2025-01-02",
            "estCommunicant": True,
            "distribution": {
                "items": [
                    {
                        "siteId": "123e4567-e89b-12d3-a456-426614174010",
                        "batiments": [
                            {
                                "batimentId": "123e4567-e89b-12d3-a456-426614174000",
                                "percentage": 45,
                            },
                            {
                                "batimentId": "123e4567-e89b-12d3-a456-426614174001",
                                "percentage": 55,
                            },
                        ],
                    },
                ],
            },
        },
    },
    "create_pdl_eclairage_public": {
        "summary": "Création d'un compteur d'éclairage public",
        "description": (
            "Crée un PDL électricité rattaché à l'éclairage public, sans site "
            "ni répartition, avec son armoire (nom et/ou adresse BAN, "
            "facultatifs)"
        ),
        "value": {
            "opId": "219400801",
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678901234",
            "typeRattachement": "armoire_eclairage",
            "armoire": {
                "nom": "Armoire place de la Mairie",
                "adressePrincipale": "92040_0000_00012",
            },
        },
    },
    "create_pdl_with_sites_distribution": {
        "summary": "Création de PDL réparti entre plusieurs sites",
        "description": "Crée un PDL en mode 'sites' avec un pourcentage par site",
        "value": {
            "opId": "219400801",
            "typeEnergie": "electricite",
            "pdlIdentifier": "12345678901234",
            "customIdentifier": "PDL_00008",
            "estCommunicant": False,
            "distribution": {
                "items": [
                    {
                        "siteId": "123e4567-e89b-12d3-a456-426614174000",
                        "percentage": 70,
                    },
                    {
                        "siteId": "123e4567-e89b-12d3-a456-426614174001",
                        "percentage": 30,
                    },
                ],
            },
        },
    },
    "create_pdl_eau": {
        "summary": "Création d'un compteur d'eau",
        "description": (
            "Crée un compteur d'eau : le numéro de compteur est le seul champ "
            "obligatoire, l'unité est toujours le m³, sans contrat ni "
            "consentement. Les volumes annuels se saisissent ensuite avec "
            "POST /consommations-eau."
        ),
        "value": {
            "opId": "219400801",
            "typeEnergie": "eau",
            "pdlIdentifier": "CPT-EAU-0001",
            "customIdentifier": "EAU_00001",
            "distributeurEau": "Régie des eaux",
            "description": "Compteur du gymnase",
            "distribution": {
                "items": [
                    {
                        "siteId": "123e4567-e89b-12d3-a456-426614174000",
                        "percentage": 100,
                    },
                ],
            },
        },
    },
}


@router.post(
    "",
    summary="Create a new PDL",
    description="Creates a new PDL",
    responses={
        201: {"description": "PDL created successfully"},
        400: {"description": "Validation error"},
    },
    status_code=201,
)
async def create_pdl(
    payload: Annotated[PDLCreate, Body(openapi_examples=create_pdl_examples)],
    _auth=authorize(
        PermissionEnum.write,
        ModuleEnum.energies_pdl,
        op_from="body:op_id:OrganismePublic",
    ),
    db: AsyncSession = Depends(get_db),
) -> (
    PDLElectriciteResponse
    | PDLGazNaturelResponse
    | PDLRCURFUResponse
    | PDLOffNetworkResponse
    | PDLEauResponse
):
    if payload.distribution is not None:
        await _validate_distribution_consistency(
            db, payload.op_id, payload.distribution
        )

    energy_class = ENERGY_TYPE_TO_PDL_TYPE_MAPPING[payload.type_energie]
    conflict = await pdl_service.get_conflicting_pdl_by_identifier(
        db, payload.pdl_identifier, energy_class, payload.op_id
    )
    if conflict is not None:
        raise PDLIdentifierAlreadyExistsError(
            pdl_identifier=payload.pdl_identifier,
            energy_class=conflict.energy_class,
        )

    created_pdl = await pdl_service.create_new_pdl(db, payload)

    if payload.distribution is not None:
        await pdl_service.apply_distribution_pdl(db, created_pdl, payload.distribution)

    pdl = await pdl_service.get_pdl(db, created_pdl.id)

    return await pdl_service.build_pdl_response(pdl)


@router.get(
    "/{pdl_id}/deletion-summary",
    summary="Get the deletion recap of a PDL",
    description=(
        "Récapitulatif avant suppression définitive d'un PDL : sites rattachés "
        "(dissociés à la suppression) et volumes de données de consommation / "
        "livraisons (supprimés en cascade)."
    ),
    responses={
        200: {"description": "Success"},
        404: {"description": "PDL not found"},
    },
    status_code=200,
)
async def get_pdl_deletion_summary(
    pdl: Annotated[
        PDL,
        Depends(
            load_and_authorize(
                "pdl_id", PDL, PermissionEnum.delete, ModuleEnum.energies_pdl
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> PDLDeletionSummaryResponse:
    return await pdl_service.get_pdl_deletion_summary(db, pdl)


@router.delete(
    "/{pdl_id}",
    summary="Delete a PDL",
    description=(
        "Suppression définitive d'un PDL : dissociation de tous les sites "
        "rattachés et suppression en cascade des données de consommation et "
        "livraisons associées. Irréversible."
    ),
    responses={
        204: {"description": "PDL deleted successfully"},
        404: {"description": "PDL not found"},
    },
    status_code=204,
)
async def delete_pdl(
    pdl: Annotated[
        PDL,
        Depends(
            load_and_authorize(
                "pdl_id", PDL, PermissionEnum.delete, ModuleEnum.energies_pdl
            )
        ),
    ],
    params: Annotated[PDLDeleteParams, Query()],
    db: AsyncSession = Depends(get_db),
):
    # Refetch pdl for polymorphism
    pdl = await pdl_service.get_pdl(db, pdl.id)

    success = await pdl_service.delete_pdl(db, pdl, motif=params.motif)

    if not success:
        raise PDLNotFoundError(pdl.id)


@router.post(
    "/{pdl_id}/fetch-consommations",
    summary="Queue the retrieval of monthly distributor consumptions for a PDL",
    description=(
        "Valide la demande puis planifie la récupération des consommations "
        "mensuelles auprès du distributeur dans une tâche asynchrone : "
        "Enedis (SGE) pour un PDL électricité (consentement Enedis actif "
        "requis), GRDF (ADICT) pour un PDL gaz naturel (droit d'accès GRDF "
        "actif sur le PCE requis). Les valeurs "
        "récupérées alimentent les champs API des consommations "
        "(`consommationApi`, `apiProvider`, `apiUpdatedAt`, `apiNature`) ; "
        "les saisies manuelles ne sont jamais modifiées et la récupération "
        "est relançable sans risque. Suivre l'avancement via "
        "`GET /pdls/{pdl_id}/fetch-consommations?jobId=...`."
    ),
    responses={
        202: {"description": "Retrieval queued; poll the job status endpoint"},
        400: {
            "description": (
                "PDL is neither an electricity nor a natural gas PDL, or is a "
                "natural gas PDL not counted in kWh (GRDF readings are kWh)"
            )
        },
        403: {
            "description": (
                "No active Enedis consent for the OP (electricity), or no "
                "active GRDF access right on the PCE (natural gas)"
            )
        },
        404: {"description": "PDL not found"},
        409: {"description": "A retrieval is already queued or running for this PDL"},
        422: {"description": "Invalid period"},
        503: {"description": "Collection from this distributor is globally disabled"},
    },
    status_code=202,
)
async def retrieve_consommations_pdl(
    pdl: Annotated[
        PDL,
        Depends(
            load_and_authorize(
                "pdl_id", PDL, PermissionEnum.write, ModuleEnum.energies_pdl
            )
        ),
    ],
    params: Annotated[FetchConsommationsParams, Query()],
    db: AsyncSession = Depends(get_db),
) -> FetchConsommationsQueuedResponse:
    if pdl.energy_class == PDLClassEnum.gaz_naturel:
        return await consommation_pdl_grdf_service.enqueue_fetch_consommations_grdf(
            db, pdl, date_debut=params.date_debut, date_fin=params.date_fin
        )
    # Electricity, and every other energy (rejected there with a 400).
    return await consommation_pdl_enedis_service.enqueue_fetch_consommations_enedis(
        db, pdl, date_debut=params.date_debut, date_fin=params.date_fin
    )


@router.get(
    "/{pdl_id}/fetch-consommations",
    summary="Get the status of a distributor consumption retrieval job",
    description=(
        "Retourne le statut du job de récupération des consommations "
        "(Enedis pour un PDL électricité, GRDF pour un PDL gaz naturel) "
        "planifié via POST /pdls/{pdl_id}/fetch-consommations (`?jobId=...`) : "
        "`queued`, `running`, `succeeded`, `failed`, `cancelled` ou "
        "`aborted`. Un job inconnu ou appartenant à un autre PDL renvoie 404."
    ),
    responses={
        200: {"description": "Job status"},
        404: {"description": "PDL or job not found"},
    },
    status_code=200,
)
async def get_fetch_consommations_job(
    pdl: Annotated[
        PDL,
        Depends(
            load_and_authorize(
                "pdl_id", PDL, PermissionEnum.read, ModuleEnum.energies_pdl
            )
        ),
    ],
    params: Annotated[FetchConsommationsJobParams, Query()],
) -> FetchConsommationsJobResponse:
    if pdl.energy_class == PDLClassEnum.gaz_naturel:
        return await consommation_pdl_grdf_service.get_fetch_consommations_job(
            pdl, params.job_id
        )
    return await consommation_pdl_enedis_service.get_fetch_consommations_job(
        pdl, params.job_id
    )


@router.get(
    "/{pdl_id}/grdf/droit-acces",
    response_model=GrdfDroitAccesResponse,
    summary="Get the GRDF access right of a gas PDL",
    description=(
        "Retourne le droit d'accès GRDF ADICT du PDL gaz : le droit vivant "
        "(`a_valider`, `active`, `a_reverifier`) s'il existe, sinon la "
        "dernière tentative de déclaration. `etat` est nul quand la "
        "déclaration n'a pas abouti ; la raison est dans `lastCodeStatut` et "
        "`lastMessage`."
    ),
    responses={
        200: {"description": "Access right returned"},
        400: {"description": "PDL is not a natural gas PDL"},
        404: {"description": "PDL not found or no access right declared"},
    },
)
async def get_grdf_droit_acces_pdl(
    pdl: Annotated[
        PDL,
        Depends(
            load_and_authorize(
                "pdl_id", PDL, PermissionEnum.read, ModuleEnum.energies_pdl
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> GrdfDroitAccesResponse:
    return await grdf_droit_acces_service.get_droit_acces_pdl(db, pdl)


@router.post(
    "/{pdl_id}/grdf/droit-acces",
    response_model=GrdfDroitAccesRelanceResponse,
    status_code=202,
    summary="Queue a new declaration of the GRDF access right of a gas PDL",
    description=(
        "Planifie la (re)déclaration du droit d'accès GRDF ADICT du PDL, par "
        "exemple après un refus ou un code postal manquant. Sans effet si un "
        "droit vivant existe déjà. Suivre le résultat via "
        "`GET /pdls/{pdl_id}/grdf/droit-acces`."
    ),
    responses={
        202: {"description": "Declaration queued (or already queued)"},
        400: {
            "description": (
                "PDL is not a natural gas PDL, or is not counted in kWh "
                "(GRDF readings are kWh)"
            )
        },
        404: {"description": "PDL not found"},
        409: {"description": "No active GRDF consent for the OP"},
        503: {"description": "GRDF collection is globally disabled"},
    },
)
async def create_grdf_droit_acces_pdl(
    pdl: Annotated[
        PDL,
        Depends(
            load_and_authorize(
                "pdl_id", PDL, PermissionEnum.write, ModuleEnum.energies_pdl
            )
        ),
    ],
    db: AsyncSession = Depends(get_db),
) -> GrdfDroitAccesRelanceResponse:
    return await grdf_droit_acces_service.relancer_droit_acces_pdl(db, pdl)
