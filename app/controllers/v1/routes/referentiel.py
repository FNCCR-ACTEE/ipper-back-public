"""RNB referentiel API routes."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.schemas.referentiel import (
    MAX_REFERENCE_LENGTH,
    MAX_RNB_IDS,
    AdresseSuggestionListResponse,
    AdresseSuggestionQueryParams,
    NonBlankQueryId,
    ParcelleDetailResponse,
    ParcelleListResponse,
    ParcelleQueryParams,
    RnbListResponse,
)
from app.schemas.user import UserResponse
from app.services import (
    adresse_suggestion as adresse_suggestion_service,
    referentiel as referentiel_service,
)
from app.services.authorization import authorize_authenticated


router = APIRouter(
    prefix="/referentiel/rnbs",
    tags=["referentiel"],
)

parcelles_router = APIRouter(
    prefix="/referentiel/parcelles",
    tags=["referentiel"],
)

adresses_router = APIRouter(
    prefix="/referentiel/adresses",
    tags=["referentiel"],
)


@router.get(
    "",
    response_model=RnbListResponse,
    summary="Récupérer les shapes et adresses de bâtiments RNB",
    description=(
        "Récupère les données géométriques (position, emprise), la hauteur "
        "(en centimètres) et les adresses enrichies de bâtiments RNB, à "
        "partir de **l'un** de ces deux filtres, mutuellement exclusifs "
        "(au moins un requis) :\n\n"
        "- `rnbId` (répétable, 50 maximum) : bâtiments RNB à récupérer ;\n"
        "- `parcelle` : référence cadastrale d'une parcelle ; les bâtiments "
        "qui lui sont rattachés sont découverts avec le ratio du flux "
        "« création de site » (au moins 25 % de l'aire de leur emprise "
        "incluse dans la parcelle), du plus proche du centroïde de l'emprise "
        "au plus lointain.\n\n"
        "Fournir les deux filtres ensemble, ou aucun des deux, est refusé en "
        "400. Une référence inconnue du référentiel cadastral, ou connue sans "
        "emprise exploitable, est refusée en 404. La découverte par parcelle "
        "est plafonnée à 1000 bâtiments : une parcelle portant davantage de "
        "bâtiments n'en retourne pas plus.\n\n"
        "Le ratio est appliqué à cette seule parcelle, jamais à l'union des "
        "parcelles d'un site : un bâtiment à cheval sur deux parcelles sans "
        "atteindre 25 % dans l'une ni dans l'autre n'est listé par aucune. "
        "Les bâtiments sans emprise ne sont pas classables et sont exclus "
        "de la découverte. Une parcelle sans bâtiment rattaché retourne une "
        "liste vide (200)."
    ),
    responses={
        200: {"description": "Succès (liste éventuellement vide)"},
        400: {
            "description": (
                "Aucun filtre fourni, ou `rnbId` et `parcelle` fournis ensemble"
            )
        },
        404: {
            "description": (
                "Référence cadastrale inconnue ou sans emprise (filtre `parcelle`)"
            )
        },
        422: {"description": "Paramètre invalide (référence vide, plus de 50 rnbId…)"},
        503: {
            "description": (
                "Données référentielles indisponibles : les tables "
                "`referentiel_*` ne peuvent pas être lues"
            )
        },
    },
    status_code=200,
)
async def list_rnb_buildings(
    rnb_id: Annotated[
        list[str] | None,
        Query(
            alias="rnbId",
            description=(
                "Famille A : liste des IDs RNB à récupérer (répétition du "
                f"paramètre, {MAX_RNB_IDS} maximum)"
            ),
            min_length=1,
            max_length=MAX_RNB_IDS,
        ),
    ] = None,
    parcelle: Annotated[
        NonBlankQueryId | None,
        Query(
            description=(
                "Famille B : référence cadastrale (IDU) d'une parcelle, dont "
                "on veut les bâtiments RNB rattachés (une seule référence par "
                "appel)"
            ),
            max_length=MAX_REFERENCE_LENGTH,
        ),
    ] = None,
    _auth: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> RnbListResponse:
    """
    Récupérer les shapes et adresses de bâtiments RNB par IDs ou par parcelle.

    Cet endpoint sert les données référentielles. Pour chaque bâtiment, il
    récupère les données géométriques (position, emprise) puis enrichit les
    adresses de la table référentielle des adresses, et retourne le tout au
    format GeoJSON.

    Args:
        rnb_id: Liste des IDs RNB à récupérer (ex: ?rnbId=ID1&rnbId=ID2).
        parcelle: Référence cadastrale d'une parcelle, dont les bâtiments
            rattachés sont découverts (ex: ?parcelle=940800000C0051).

    Returns:
        RnbListResponse: Liste des bâtiments avec leurs géométries et adresses

    Raises:
        SingleFamilyRequiredError: Ni rnbId ni parcelle fournis
        MultipleFamiliesError: rnbId et parcelle fournis ensemble
        ReferentielParcelleNotFoundError: Référence inconnue ou sans emprise
        ReferentielUnavailableError: Tables `referentiel_*` illisibles
    """
    family = referentiel_service.detect_single_family(rnbId=rnb_id, parcelle=parcelle)

    if family == "parcelle" and parcelle is not None:
        items = await referentiel_service.get_rnbs_for_parcelle(parcelle, session=db)
    else:
        items = await referentiel_service.get_rnb_by_ids(rnb_id or [], session=db)

    return RnbListResponse(
        items=items,
        total=len(items),
    )


@parcelles_router.get(
    "",
    response_model=ParcelleListResponse,
    summary="Récupérer les emprises de parcelles cadastrales",
    description=(
        "Récupère l'emprise géométrique d'une liste de références cadastrales "
        "pour la prévisualisation carte. Les références inconnues du "
        "référentiel sont absentes de la réponse."
    ),
    responses={
        200: {"description": "Succès"},
        400: {"description": "Aucune référence fournie"},
        503: {
            "description": (
                "Données référentielles indisponibles : les tables "
                "`referentiel_*` ne peuvent pas être lues"
            )
        },
    },
    status_code=200,
)
async def list_parcelles(
    params: Annotated[ParcelleQueryParams, Query()],
    _auth: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> ParcelleListResponse:
    items = await referentiel_service.get_parcelles_by_references(
        params.reference, session=db
    )

    return ParcelleListResponse(
        items=items,
        total=len(items),
    )


@parcelles_router.get(
    "/{reference}",
    response_model=ParcelleDetailResponse,
    summary="Récupérer l'emprise d'une parcelle cadastrale",
    description=(
        "Récupère l'emprise géométrique, la boîte englobante et un point "
        "intérieur d'une parcelle cadastrale, pour zoomer et surligner la "
        "parcelle sur la carte sans dépendre des tuiles vectorielles chargées "
        "côté navigateur. L'emprise est toujours un MultiPolygon WGS84 (un "
        "Polygon du référentiel est encapsulé). Une référence inconnue du "
        "référentiel, ou connue sans emprise, est refusée en 404."
    ),
    responses={
        200: {"description": "Succès"},
        404: {
            "description": "Référence inconnue du référentiel cadastral ou sans emprise"
        },
        422: {"description": "Référence vide ou invalide"},
        503: {
            "description": (
                "Données référentielles indisponibles : les tables "
                "`referentiel_*` ne peuvent pas être lues"
            )
        },
    },
    status_code=200,
)
async def get_parcelle(
    reference: Annotated[
        str,
        Path(
            min_length=1,
            max_length=MAX_REFERENCE_LENGTH,
            description="Référence cadastrale (IDU, ex. 33063000TY0002)",
        ),
    ],
    _auth: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> ParcelleDetailResponse:
    """Récupérer l'emprise, la bbox et un point intérieur d'une parcelle."""
    return await referentiel_service.get_parcelle_by_reference(reference, session=db)


@adresses_router.get(
    "/suggestions",
    response_model=AdresseSuggestionListResponse,
    summary="Suggérer des adresses pour un bâtiment, des parcelles ou une emprise",
    description=(
        "Propose des adresses pour le champ « adresse d'un bâtiment ».\n\n"
        "L'entrée est **l'une** de ces trois familles, mutuellement "
        "exclusives (au moins une requise) :\n\n"
        "- `rnbId` (répétable, 50 maximum) : bâtiments RNB concernés ;\n"
        "- `reference` (répétable, 50 maximum) : références cadastrales des "
        "parcelles du site ;\n"
        "- `emprise` : emprise GeoJSON (MultiPolygon, WGS84) encodée en JSON "
        "dans le paramètre.\n\n"
        "Deux catégories complémentaires sont retournées, distinguées par "
        "`type` :\n\n"
        "- **`rattachee_rnb`** : adresses liées aux bâtiments RNB de la "
        "requête (`rnb.cle_interop_ban`), avec le `rnbId` de rattachement. "
        "Pour les familles `reference` et `emprise`, les bâtiments sont "
        "découverts avec la règle du flux « création de site » : au moins "
        "25 % de l'aire de l'emprise du bâtiment incluse dans l'**union** "
        "des polygones fournis ;\n"
        "- **`proximite_parcelle`** : adresses incluses dans la géométrie de "
        "requête ou à moins de `rayonM`, en excluant celles de type "
        "`rattachee_rnb`.\n\n"
        "`distanceM` est la distance de l'adresse à la géométrie de requête "
        "(0 = adresse à l'intérieur), pour les deux catégories. Les "
        "suggestions sont triées par catégorie (`rattachee_rnb` d'abord), "
        "puis par distance, puis par clé d'interopérabilité BAN.\n\n"
        "`limit` (10 par défaut) est un budget **global** : les adresses "
        "`rattachee_rnb` ne sont jamais tronquées par `limit`, même quand "
        "elles le dépassent (seules les adresses non affichables, sans "
        "numéro ni voie, peuvent les amputer) ; les adresses "
        "`proximite_parcelle` complètent ensuite jusqu'à la limite (aucune "
        "si elle est déjà atteinte).\n\n"
        "Une indisponibilité de la seule recherche de proximité ne fait pas "
        "échouer la requête (elle est journalisée) : les adresses "
        "`rattachee_rnb` sont alors retournées sans complément "
        "`proximite_parcelle`.\n\n"
        "L'étendue de recherche (diagonale de la boîte englobante de la "
        "géométrie de requête) est plafonnée à 5 km. Les `rnbId` ou "
        "`reference` inconnus du référentiel, une emprise GeoJSON invalide et "
        "un dépassement de cette étendue sont refusés en 400."
    ),
    responses={
        200: {"description": "Succès"},
        400: {
            "description": (
                "Aucune entrée, plusieurs familles d'entrée, `rnbId` ou "
                "`reference` inconnu, emprise invalide, aucune géométrie "
                "exploitable ou étendue supérieure à 5 km de diagonale"
            )
        },
        422: {"description": "Paramètre invalide (rayonM, limit, emprise…)"},
        503: {
            "description": (
                "Données référentielles indisponibles ; une indisponibilité "
                "de la seule recherche de proximité est journalisée et ne fait "
                "pas échouer la requête"
            )
        },
    },
    status_code=200,
)
async def list_adresse_suggestions(
    params: Annotated[AdresseSuggestionQueryParams, Query()],
    _auth: UserResponse = authorize_authenticated(),
    db: AsyncSession = Depends(get_db),
) -> AdresseSuggestionListResponse:
    """
    Suggérer des adresses pour des bâtiments RNB, des parcelles ou une emprise.

    Args:
        params: Famille d'entrée (rnbId, reference ou emprise), rayon de
            recherche et nombre maximum de suggestions au total.

    Returns:
        AdresseSuggestionListResponse: suggestions des deux catégories
        (rattachee_rnb puis proximite_parcelle), triées par catégorie puis
        par distance.

    Raises:
        SingleFamilyRequiredError: Aucune famille d'entrée fournie
        MultipleFamiliesError: Plusieurs familles d'entrée
        AdresseSuggestionRnbNotFoundError: rnbId inconnus du référentiel
        AdresseSuggestionParcelleNotFoundError: references inconnues
        AdresseSuggestionParcelleNoGeometryError: Aucune parcelle n'a d'emprise
        AdresseSuggestionNoGeometryError: Aucune géométrie exploitable
        AdresseSuggestionInvalidEmpriseError: Emprise GeoJSON invalide
        AdresseSuggestionEmpriseTooLargeError: Étendue supérieure à 5 km
        ReferentielUnavailableError: Tables `referentiel_*` illisibles (la
            recherche de proximité seule ne lève jamais : elle est journalisée
            et la réponse est privée des adresses de proximité)
    """
    return await adresse_suggestion_service.suggest_adresses(params, session=db)
