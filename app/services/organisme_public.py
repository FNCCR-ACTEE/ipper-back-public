from collections.abc import Iterable, Sequence
import logging

import httpx
from sqlalchemy import delete, insert, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.core.constants import DECLARATION_OP_ENFANT_SIREN_LOOKUP_CHUNK
from app.enums.api_entreprise_statut import ApiEntrepriseStatutEnum
from app.enums.declaration_op_enfant_status import DeclarationOpEnfantStatusEnum
from app.enums.siren_verification import (
    SirenVerificationErrorCodeEnum,
    SirenVerificationStatusEnum,
)
from app.exceptions.base import Loc
from app.exceptions.organisme_public import OrganismePublicNotFoundError
from app.exceptions.referentiel import (
    SirenExternalLookupUnavailableError,
    SirenNotFoundError,
)
from app.models.declaration_op_enfant import DeclarationOpEnfant
from app.models.organisme_public import OrganismePublic, OrganismePublicParent
from app.schemas.organisme_public import (
    OrganismePublicExternalVerificationResponse,
    OrganismePublicExternalVerificationSchema,
    OrganismePublicRecursiveChildrenResponse,
    OrganismePublicSirenVerificationBatchResponse,
    OrganismePublicSirenVerificationErrorSchema,
    OrganismePublicSirenVerificationOpSimple,
    OrganismePublicSirenVerificationResultResponse,
    OrganismePublicSirenVerificationSummary,
    OrganismePublicWithChildrenResponse,
)
from app.services.site_search import normalize_text, normalized_sql
from app.utils.tree_builder import build_op_tree_from_ops


logger = logging.getLogger(__name__)


async def get_op_by_siren(db: AsyncSession, siren: str) -> OrganismePublic | None:
    """Récupère un organisme public par son SIREN."""
    return await db.scalar(
        select(OrganismePublic).where(OrganismePublic.id == siren).limit(1)
    )


async def get_op_by_siren_or_raise404(db: AsyncSession, siren: str) -> OrganismePublic:
    """Récupère un organisme public à partir de son SIREN ou lève une erreur 404."""
    op = await get_op_by_siren(db, siren)
    if not op:
        raise OrganismePublicNotFoundError(op_id=siren)
    return op


async def is_user_from_private_org(db: AsyncSession, user_siret: str | None) -> bool:
    """Check if the user belongs to a private organisation.

    A user is considered private if their SIREN (first 9 chars of proconnect_siret)
    does not match any organisme_public.id in the database.
    """
    if not user_siret or len(user_siret) < 9:
        return True

    siren = user_siret[:9]
    op = await get_op_by_siren(db, siren)
    return op is None


async def get_op_by_siren_with_children(
    db: AsyncSession, siren: str
) -> OrganismePublic | None:
    """Récupère un organisme public par son SIREN avec ses enfants."""
    stmt = (
        select(OrganismePublic)
        .where(OrganismePublic.id == siren)
        .options(selectinload(OrganismePublic.children))
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def search_ops(db: AsyncSession, q: str, limit: int) -> list[OrganismePublic]:
    """Search organismes publics by name fragment or SIREN prefix.

    The name match ignores case, accents and punctuation on both sides
    (``"ile de france"`` finds « Île-de-France »), with the same folding as
    the site search. Exact SIREN matches come first, then names in
    alphabetical order.
    """
    term = q.strip()
    stmt = (
        select(OrganismePublic)
        .where(
            or_(
                normalized_sql(OrganismePublic.nom).like(f"%{normalize_text(term)}%"),
                OrganismePublic.id.like(f"{term}%"),
            )
        )
        .order_by((OrganismePublic.id == term).desc(), OrganismePublic.nom.asc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_op_by_name(db: AsyncSession, op_name: str) -> OrganismePublic | None:
    """Filtrer un organisme public à partir de son nom (case-insensitive)."""
    stmt = select(OrganismePublic).where(OrganismePublic.nom.ilike(op_name))
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def get_op_name_by_id(db: AsyncSession, op_id: str | None) -> str | None:
    """Résoudre un SIREN en nom d'organisme (lecture de la seule colonne nom).

    Utilisé par les services CRUD pour figer le nom de l'organisme au moment de
    l'écriture (dénormalisation audit). Renvoie None si op_id est falsy ou si
    l'organisme est introuvable.
    """
    if not op_id:
        return None
    return await db.scalar(
        select(OrganismePublic.nom).where(OrganismePublic.id == op_id)
    )


async def retrieve_op_by_siren_with_children(
    db: AsyncSession,
    siren: str,
) -> OrganismePublicWithChildrenResponse:
    """
    Récupère un organisme public par SIREN avec ses enfants.

    Args:
        db: AsyncSession
        siren: SIREN de l'organisme public

    Returns:
        OrganismePublic avec enfants chargés

    Raises:
        OrganismePublicNotFoundError: Si aucun OP trouvé avec le SIREN donné
    """
    op = await get_op_by_siren_with_children(db, siren)

    if not op:
        raise OrganismePublicNotFoundError(siren)

    return OrganismePublicWithChildrenResponse.model_validate(op, from_attributes=True)


# Maximum number of OP ids bound in a single ``IN (...)`` lookup: a hierarchy
# of a few thousand OPs stays well under asyncpg's limit of bind parameters.
OP_ID_LOOKUP_CHUNK = 1_000


async def _load_ops_by_ids(
    db: AsyncSession, op_ids: Sequence[str]
) -> list[OrganismePublic]:
    """Load the OP rows of ``op_ids``, one query per chunk of ids.

    No relationship is eager-loaded: a caller that needs the hierarchy reads
    the edges with :func:`_load_parent_edges` instead of touching
    ``OrganismePublic.parents`` (an async lazy-load outside the session).
    """
    ops: list[OrganismePublic] = []
    for start in range(0, len(op_ids), OP_ID_LOOKUP_CHUNK):
        chunk = op_ids[start : start + OP_ID_LOOKUP_CHUNK]
        result = await db.execute(
            select(OrganismePublic).where(OrganismePublic.id.in_(chunk))
        )
        ops.extend(result.scalars().all())
    return ops


async def _load_parent_edges(
    db: AsyncSession, op_ids: Sequence[str]
) -> dict[str, list[str]]:
    """Map each OP of ``op_ids`` to its sorted parent ids, one query per chunk."""
    edges: dict[str, list[str]] = {}
    for start in range(0, len(op_ids), OP_ID_LOOKUP_CHUNK):
        chunk = op_ids[start : start + OP_ID_LOOKUP_CHUNK]
        rows = await db.execute(
            select(
                OrganismePublicParent.child_id, OrganismePublicParent.parent_id
            ).where(OrganismePublicParent.child_id.in_(chunk))
        )
        for child_id, parent_id in rows.all():
            edges.setdefault(child_id, []).append(parent_id)
    for parent_ids in edges.values():
        parent_ids.sort()
    return edges


async def retrieve_op_by_siren_with_all_descendants(
    db: AsyncSession,
    siren: str,
) -> OrganismePublicRecursiveChildrenResponse:
    """
    Récupère un organisme public par SIREN avec TOUS les descendants (arbre récursif).

    Args:
        db: AsyncSession
        siren: SIREN de l'organisme public

    Returns:
        OrganismePublicRecursiveChildrenResponse avec arbre complet des descendants

    Raises:
        OrganismePublicNotFoundError: Si aucun OP trouvé avec le SIREN donné
    """
    op = await get_op_by_siren(db, siren)
    if not op:
        raise OrganismePublicNotFoundError(siren)

    # Ids level by level, then the rows and the edges in a bounded number of
    # queries: the cost no longer grows with the number of descendants.
    descendant_ids = await get_all_descendant_op_ids(db, siren)
    descendants = await _load_ops_by_ids(db, descendant_ids)
    parent_edges = await _load_parent_edges(db, descendant_ids)
    return build_op_tree_from_ops([op, *descendants], parent_edges=parent_edges)


async def get_latest_declaration_status(
    db: AsyncSession, op_id: str
) -> DeclarationOpEnfantStatusEnum | None:
    """Return the status of the most recent perimeter declaration of an OP.

    Args:
        db: Database session
        op_id: SIREN of the OP

    Returns:
        The status of the latest declaration, None when the OP has none
    """
    return await db.scalar(
        select(DeclarationOpEnfant.status)
        .where(DeclarationOpEnfant.op_id == op_id)
        .order_by(DeclarationOpEnfant.created_at.desc())
        .limit(1)
    )


async def is_op_perimeter_confirmed(db: AsyncSession, op_id: str) -> bool:
    """Tell whether the member collectivities of an OP have been confirmed.

    The perimeter is confirmed when the most recent declaration of the OP is
    ``accepted``. Until then a role granted on the OP never propagates to its
    children: the declaration opens them (see
    ``resync_inherited_roles_after_children_change``).

    Args:
        db: Database session
        op_id: SIREN of the OP

    Returns:
        True when the latest declaration of the OP is accepted
    """
    status = await get_latest_declaration_status(db, op_id)
    return status == DeclarationOpEnfantStatusEnum.accepted


async def get_all_descendant_op_ids(db: AsyncSession, op_id: str) -> list[str]:
    """Return the ids of every strict descendant of ``op_id``, sorted.

    Delegates to :func:`get_descendant_ids_of_many`: one query per hierarchy
    level reading only ``organisme_public_parents``, whatever the number of
    descendants. Diamonds (a descendant reachable through several parents)
    yield the id once, cycles terminate, and the OP itself is never returned
    even when a malformed cycle leads back to it.

    Args:
        db: AsyncSession
        op_id: SIREN of the parent OP

    Returns:
        Sorted list of descendant SIRENs (the parent itself excluded)
    """
    descendants = await get_descendant_ids_of_many(db, [op_id])
    descendants.discard(op_id)
    return sorted(descendants)


async def get_descendant_ids_of_many(
    db: AsyncSession, root_ids: Iterable[str]
) -> set[str]:
    """Return the ids of every strict descendant of any OP of ``root_ids``.

    Level-by-level traversal of ``organisme_public_parents`` on the current
    graph: one query per hierarchy level, whatever the number of roots or
    descendants. A visited set stops cycles and diamonds. The roots themselves
    are not returned unless one of them is a descendant of another.

    Args:
        db: Database session
        root_ids: SIRENs of the OPs whose subtrees are wanted

    Returns:
        Set of descendant SIRENs (empty when the roots have no children)
    """
    frontier: set[str] = {root for root in root_ids if root}
    visited: set[str] = set(frontier)
    descendants: set[str] = set()
    while frontier:
        rows = await db.execute(
            select(OrganismePublicParent.child_id).where(
                OrganismePublicParent.parent_id.in_(frontier)
            )
        )
        children = {row[0] for row in rows.all()}
        descendants |= children
        frontier = children - visited
        visited |= frontier
    return descendants


async def get_ancestor_closure(
    db: AsyncSession, op_ids: Iterable[str]
) -> dict[str, set[str]]:
    """Map every ancestor of ``op_ids`` to the subset of ``op_ids`` below it.

    Upward level-by-level traversal of ``organisme_public_parents`` carrying,
    for each node reached, the set of origin OPs it is an ancestor of. The
    result holds ``{ancestor_id: {origin ids that are strict descendants}}``
    for every ancestor met, including ancestors that are themselves in
    ``op_ids``. A node re-enters the frontier only when it gained origins, so
    the walk terminates on cycles and costs one query per level, independent
    of the size of the subtrees under the ancestors.

    Args:
        db: Database session
        op_ids: SIRENs of the origin OPs

    Returns:
        Dict ancestor id -> set of origin ids found below it
    """
    frontier: dict[str, set[str]] = {op_id: {op_id} for op_id in op_ids if op_id}
    closure: dict[str, set[str]] = {}
    while frontier:
        rows = await db.execute(
            select(
                OrganismePublicParent.parent_id, OrganismePublicParent.child_id
            ).where(OrganismePublicParent.child_id.in_(frontier))
        )
        next_frontier: dict[str, set[str]] = {}
        for parent_id, child_id in rows.all():
            # An OP is never its own ancestor: drop the origin that is the parent itself.
            origins = frontier[child_id] - {parent_id}
            if not origins:
                continue
            known = closure.setdefault(parent_id, set())
            gained = origins - known
            if gained:
                known |= gained
                next_frontier.setdefault(parent_id, set()).update(gained)
        frontier = next_frontier
    return closure


async def get_ancestor_ids(db: AsyncSession, op_id: str) -> set[str]:
    """Return the ids of every strict ancestor of ``op_id``.

    Declaring one of them as a child of ``op_id`` would close a cycle in the
    hierarchy (IS-2159). Delegates to :func:`get_ancestor_closure`: one query
    per level, terminates on a cycle already present, ``op_id`` never returned.

    Args:
        db: Database session
        op_id: SIREN of the OP

    Returns:
        Set of ancestor SIRENs (empty for an OP without parent)
    """
    ancestors = set(await get_ancestor_closure(db, [op_id]))
    ancestors.discard(op_id)
    return ancestors


async def get_organisme_public_and_op_id(
    db: AsyncSession, siren: str
) -> tuple[OrganismePublic, str] | None:
    """Get OrganismePublic and its SIREN for authorization."""
    op = await get_op_by_siren(db, siren)
    if op:
        return op, op.id
    return None


async def lookup_siren_external(
    siren: str,
) -> OrganismePublicExternalVerificationSchema | None:
    """
    Look up SIREN information via API Recherche Entreprises.

    Args:
        siren: SIREN number (9 digits, can contain spaces/dashes)

    Returns:
        OrganismePublicExternalVerificationSchema if found, None if not found

    Raises:
        httpx.HTTPError: If API request fails (network/timeout/5xx)
    """
    # Clean SIREN (remove spaces and dashes)
    clean_siren = siren.replace(" ", "").replace("-", "")

    if len(clean_siren) != 9 or not clean_siren.isdigit():
        return None

    api_url = f"https://recherche-entreprises.api.gouv.fr/search?q={clean_siren}"

    # Set custom user-agent
    headers = {"User-Agent": "Ipper: https://app.ipper.fr"}

    async with httpx.AsyncClient(timeout=5.0, headers=headers) as client:
        try:
            response = await client.get(api_url)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 429:
                # Log rate limit errors with headers info
                logger.warning(
                    "Rate limit (429) hit when looking up SIREN %s. Headers: %s",
                    clean_siren,
                    e.response.headers,
                )
                raise
            raise

        if not data.get("results") or len(data["results"]) == 0:
            return None

        # Take first result (most relevant)
        result = data["results"][0]

        # ── nature_juridique ────────────────────────────────────────
        # A ``null`` nature_juridique signals a bogus / shell entry that
        # does not represent a real entity.  Treat it as "not found".
        nature_juridique = result.get("nature_juridique")
        if nature_juridique is None:
            return None

        # ── est_administration ──────────────────────────────────────
        # The API can return `null` for both the "complements" object and
        # the "est_administration" flag.  Defend against both so we never
        # pass None to a non-optional Pydantic field.
        complements = result.get("complements") or {}
        raw_est_administration = complements.get("est_administration")
        if raw_est_administration is None:
            # The API deprecated "est_service_public" in favor of
            # "est_administration".  Keep reading the old key as a fallback
            # until the deprecation window closes.
            raw_est_administration = complements.get("est_service_public")
        # Coerce None → False so the schema's ``bool`` field is always happy.
        est_administration = (
            raw_est_administration if raw_est_administration is not None else False
        )

        # Determine type based on est_administration flag.
        op_type = "public" if est_administration else "private"

        # ── nom_complet ─────────────────────────────────────────────
        # ``.get("nom_complet", "")`` still leaks ``None`` when the key
        # exists but holds JSON ``null``.  Use ``or`` to also collapse
        # ``None`` to the empty string.
        nom_complet = result.get("nom_complet") or ""

        return OrganismePublicExternalVerificationSchema(
            siren=result.get("siren", clean_siren),
            nom_complet=nom_complet,
            type=op_type,
            nature_juridique=nature_juridique,
            est_administration=est_administration,
            etat_administratif=result.get("etat_administratif"),
        )


async def resolve_siren_entity_type(
    db: AsyncSession, siren: str
) -> OrganismePublicExternalVerificationResponse:
    """Resolve a SIREN into an entity type, database first then external API.

    Resolution cascade (extracted from the ``/organismes-publics/verify``
    endpoint so the login flow can reuse it):

    1. SIREN present in ``organisme_public`` -> ``known_op`` (source database);
    2. otherwise API Recherche Entreprises:
       administration -> ``public_op_external``, else ``private_entity``,
       unknown SIREN -> ``not_found``.

    Raises:
        httpx.HTTPError: If the external API request fails (network,
            timeout, 5xx). Callers decide how to degrade: the verify
            endpoint maps it to a 503, the login flow swallows it.
    """
    op_in_db = await get_op_by_siren(db, siren)
    if op_in_db:
        return OrganismePublicExternalVerificationResponse(
            status=ApiEntrepriseStatutEnum.known_op,
            op_name=op_in_db.nom,
            type="public",
            source="database",
            siren=siren,
        )

    external_info = await lookup_siren_external(siren)

    if not external_info:
        return OrganismePublicExternalVerificationResponse(
            status=ApiEntrepriseStatutEnum.not_found,
            op_name="",
            type=None,
            source="external_api",
            siren=siren,
        )

    if external_info.type == "public":
        status = ApiEntrepriseStatutEnum.public_op_external
    else:  # type == "private"
        status = ApiEntrepriseStatutEnum.private_entity

    return OrganismePublicExternalVerificationResponse(
        status=status,
        op_name=external_info.nom_complet,
        type=external_info.type,
        source="external_api",
        siren=siren,
    )


async def validate_siren_exists_or_raise(
    db: AsyncSession, siren: str, *, loc: Loc | None = None
) -> None:
    """Ensure the SIREN exists in DB or via the external API.

    Format validation must be performed upstream (Pydantic validator).

    Args:
        db: Database session.
        siren: The SIREN to look for.
        loc: Payload location of the SIREN, reported in the 422 error so a
            client can point at the field that carries it.

    Raises:
        SirenNotFoundError: when DB miss and external API returns no match.
        SirenExternalLookupUnavailableError: when DB miss and external API
            request fails (network/timeout/5xx).
    """
    if await get_op_by_siren(db, siren):
        return
    try:
        external = await lookup_siren_external(siren)
    except httpx.HTTPError as exc:
        raise SirenExternalLookupUnavailableError(siren) from exc
    if external is None:
        raise SirenNotFoundError(siren, loc=loc)


async def validate_sirens_exist_or_raise(
    db: AsyncSession, sirens: list[tuple[str | None, Loc | None]]
) -> None:
    """Batch-variant of validate_siren_exists_or_raise.

    Performs a single DB query for all distinct SIRENs, then falls back to the
    external API only for those still missing. None / empty values are
    silently skipped. Raises on the first missing / unavailable SIREN, in
    payload order, with the location of the field that carried it.

    Each entry pairs a SIREN with the payload location it comes from (``None``
    when the caller has none). Format validation must be performed upstream
    (Pydantic validator).
    """
    distinct = {siren for siren, _ in sirens if siren}
    if not distinct:
        return

    db_hits = await db.scalars(
        select(OrganismePublic.id).where(OrganismePublic.id.in_(distinct))
    )
    missing = distinct - set(db_hits.all())
    checked: set[str] = set()
    for siren, loc in sirens:
        if not siren or siren not in missing or siren in checked:
            continue
        checked.add(siren)
        try:
            external = await lookup_siren_external(siren)
        except httpx.HTTPError as exc:
            raise SirenExternalLookupUnavailableError(siren) from exc
        if external is None:
            raise SirenNotFoundError(siren, loc=loc)


SIREN_VERIFICATION_ERROR_MESSAGES: dict[SirenVerificationErrorCodeEnum, str] = {
    SirenVerificationErrorCodeEnum.invalid_format: "Le SIREN doit contenir 9 chiffres",
    SirenVerificationErrorCodeEnum.not_found: "OP inconnu dans IPPER",
    SirenVerificationErrorCodeEnum.duplicate: "SIREN déjà présent dans la liste",
}

# Separators a user may type or paste inside a SIREN ("200 054 781",
# "200-054-781", "200.054.781"), including non-breaking spaces from
# spreadsheets.
_SIREN_SEPARATORS = str.maketrans("", "", " \t\u00a0\u202f-.")


def normalize_siren_input(raw: str) -> str:
    """Strip a user-typed SIREN and remove its spaces, dashes and dots."""
    return raw.strip().translate(_SIREN_SEPARATORS)


def _siren_verification_error(
    raw: str, siren: str | None, code: SirenVerificationErrorCodeEnum
) -> OrganismePublicSirenVerificationResultResponse:
    return OrganismePublicSirenVerificationResultResponse(
        input=raw,
        siren=siren,
        status=SirenVerificationStatusEnum.error,
        error=OrganismePublicSirenVerificationErrorSchema(
            code=code, message=SIREN_VERIFICATION_ERROR_MESSAGES[code]
        ),
    )


async def verify_sirens_batch(
    db: AsyncSession, sirens: Sequence[str]
) -> OrganismePublicSirenVerificationBatchResponse:
    """Tell which SIRENs of a list are OPs known to IPPER.

    Database only: no call to the API Recherche Entreprises, and a single
    query whatever the size of the list. ``results[i]`` always describes
    ``sirens[i]``. A SIREN is normalized first, then reported as
    ``invalid_format``, ``duplicate`` (only its first occurrence is resolved)
    or ``not_found``; otherwise the matching OP summary is returned.
    """
    # First pass: results that need no database lookup. None marks the first
    # occurrence of a well-formed SIREN, resolved after the query.
    results: list[OrganismePublicSirenVerificationResultResponse | None] = []
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in sirens:
        siren = normalize_siren_input(raw)
        normalized.append(siren)
        # isascii() rejects unicode digits ("١٢٣"), which isdigit() accepts.
        if not (len(siren) == 9 and siren.isascii() and siren.isdigit()):
            results.append(
                _siren_verification_error(
                    raw, None, SirenVerificationErrorCodeEnum.invalid_format
                )
            )
        elif siren in seen:
            results.append(
                _siren_verification_error(
                    raw, siren, SirenVerificationErrorCodeEnum.duplicate
                )
            )
        else:
            seen.add(siren)
            results.append(None)

    ops: dict[str, OrganismePublicSirenVerificationOpSimple] = {}
    if seen:
        rows = await db.execute(
            select(
                OrganismePublic.id, OrganismePublic.nom, OrganismePublic.type_op
            ).where(OrganismePublic.id.in_(seen))
        )
        ops = {
            row.id: OrganismePublicSirenVerificationOpSimple(
                siren=row.id, nom=row.nom, type_op=row.type_op
            )
            for row in rows
        }

    # Second pass: resolve the pending rows, in input order.
    final: list[OrganismePublicSirenVerificationResultResponse] = []
    for raw, siren, result in zip(sirens, normalized, results, strict=True):
        if result is not None:
            final.append(result)
        elif siren in ops:
            final.append(
                OrganismePublicSirenVerificationResultResponse(
                    input=raw,
                    siren=siren,
                    status=SirenVerificationStatusEnum.found,
                    op=ops[siren],
                )
            )
        else:
            final.append(
                _siren_verification_error(
                    raw, siren, SirenVerificationErrorCodeEnum.not_found
                )
            )

    found = sum(1 for r in final if r.status == SirenVerificationStatusEnum.found)
    return OrganismePublicSirenVerificationBatchResponse(
        results=final,
        summary=OrganismePublicSirenVerificationSummary(
            total=len(final), found=found, errors=len(final) - found
        ),
    )


async def get_op_noms_by_ids(
    db: AsyncSession,
    ids: Sequence[str],
    *,
    chunk_size: int = DECLARATION_OP_ENFANT_SIREN_LOOKUP_CHUNK,
) -> dict[str, str]:
    """Return ``{id: nom}`` for the OP ids that exist in the database.

    Pure DB lookup: no external API fallback, no write. Unknown ids are simply
    absent from the result. The query is chunked because asyncpg caps the
    number of bind parameters per statement.
    """
    distinct = list(dict.fromkeys(i for i in ids if i))
    result: dict[str, str] = {}
    for start in range(0, len(distinct), chunk_size):
        chunk = distinct[start : start + chunk_size]
        rows = await db.execute(
            select(OrganismePublic.id, OrganismePublic.nom).where(
                OrganismePublic.id.in_(chunk)
            )
        )
        result.update({row.id: row.nom for row in rows})
    return result


async def replace_op_children(
    db: AsyncSession, op_id: str, child_ids: Sequence[str]
) -> None:
    """Replace the direct children of an OP in ``organisme_public_parents``.

    Every ``(parent_id=op_id, child_id=*)`` link is deleted, then one link per
    distinct id of ``child_ids`` is inserted. Nothing is committed and nothing
    else is touched: the former children keep their own rows, data and other
    parents. The caller owns the transaction so the replacement can be
    committed together with the declaration that triggered it (IS-1923).

    Args:
        db: Database session (flushed, not committed).
        op_id: SIREN of the parent OP.
        child_ids: SIRENs of the new children (must exist, ``op_id`` excluded).
    """
    distinct = list(dict.fromkeys(c for c in child_ids if c and c != op_id))

    await db.execute(
        delete(OrganismePublicParent).where(OrganismePublicParent.parent_id == op_id)
    )
    if distinct:
        await db.execute(
            insert(OrganismePublicParent),
            [{"parent_id": op_id, "child_id": child_id} for child_id in distinct],
        )
    await db.flush()
