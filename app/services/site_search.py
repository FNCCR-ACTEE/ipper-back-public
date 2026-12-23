"""Site autocomplete for the map search box (IS-1915).

Finds the sites of one organisation whose name, main address or attached PDL
number matches the typed text, ranked so the front can list them as-is:
name matches first, then address matches, then PDL matches; within a group
the earlier the match in the text the higher the site; ties by name.

Matching is prefix-of-word: every typed token must start a word of the same
field, in any order ("mairie saumur" finds "Mairie de Saumur"). Case and
accents are ignored, French linking words are dropped from the query. For
PDLs the typed text, blanks removed, must be a prefix of the number. A text
without any letter or digit matches nothing. Ties are ordered on the
normalised name so the order does not depend on the database collation. No
fuzzy matching. Accent folding is done in plain SQL (``translate``) so no
Postgres extension (``unaccent``, ``pg_trgm``) is required.
"""

from collections.abc import Mapping
import re
from typing import Any
import unicodedata

from sqlalchemy import (
    Text,
    and_,
    case,
    cast,
    exists,
    false,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import ColumnElement, Select, Subquery

from app.models.adresse import Adresse
from app.models.pdl import PDL, DistributionPDL
from app.models.site import Site
from app.schemas.carto import (
    SiteListItemResponse,
    SiteSearchItemResponse,
    SiteSearchParams,
)
from app.utils.adresse import format_adresse_ban


MAX_RESULTS = 20

# French linking words ignored in the typed text ("mairie de saumur" ->
# "mairie", "saumur"). Stored after normalisation, so "l'" and "d'" are the
# bare "l" and "d" tokens produced by splitting on the apostrophe.
STOP_WORDS = frozenset(
    {
        "de",
        "du",
        "des",
        "la",
        "le",
        "les",
        "l",
        "d",
        "et",
        "a",
        "au",
        "aux",
        "en",
        "sur",
    }
)

# Accented characters folded to ASCII, in SQL via translate() and in Python
# via str.translate(). Upper-case variants are listed so the fold does not
# depend on the database collation's lower().
_ACCENT_GROUPS: dict[str, str] = {
    "àáâãäåÀÁÂÃÄÅ": "a",
    "èéêëÈÉÊË": "e",
    "ìíîïÌÍÎÏ": "i",
    "òóôõöÒÓÔÕÖ": "o",
    "ùúûüÙÚÛÜ": "u",
    "ýÿÝŸ": "y",
    "çÇ": "c",
    "ñÑ": "n",
}
_TRANSLATE_FROM = "".join(_ACCENT_GROUPS)
_TRANSLATE_TO = "".join(dst * len(src) for src, dst in _ACCENT_GROUPS.items())
# One-to-two expansions: translate() cannot produce them, replace() can.
_LIGATURES: dict[str, str] = {"œ": "oe", "Œ": "oe", "æ": "ae", "Æ": "ae"}
_PY_TRANSLATE = str.maketrans(
    {char: dst for src, dst in _ACCENT_GROUPS.items() for char in src}
)
_NON_ALNUM = re.compile(r"[^a-z0-9]+")

MATCHED_FIELD_NOM = "nom"
MATCHED_FIELD_ADRESSE = "adresse"
MATCHED_FIELD_PDL = "pdl"


# ---------------------------------------------------------------------------
# Normalisation (one rule, applied on both the Python and the SQL side)
# ---------------------------------------------------------------------------


def normalize_text(value: str) -> str:
    """Lower-case, fold accents and ligatures, collapse non-alphanumeric runs.

    ``"L'École Jules-Ferry"`` becomes ``"l ecole jules ferry"``. The explicit
    accent map is applied first so the result agrees with the SQL twin
    (:func:`normalized_sql`); NFKD is only a safety net for characters absent
    from the map, which the SQL side turns into a separator instead (a mere
    non-match, never a wrong match).
    """
    for src, dst in _LIGATURES.items():
        value = value.replace(src, dst)
    value = value.translate(_PY_TRANSLATE)
    value = "".join(
        char
        for char in unicodedata.normalize("NFKD", value)
        if not unicodedata.combining(char)
    )
    return _NON_ALNUM.sub(" ", value.lower()).strip()


def tokenize_query(q: str) -> list[str]:
    """Split the typed text into normalised search tokens.

    Linking words are dropped unless the text is made only of them (then
    they are kept so the query still returns something). Duplicates are
    removed, first occurrence wins, so the first token stays the user's
    primary intent for ranking.
    """
    tokens = normalize_text(q).split()
    meaningful = [token for token in tokens if token not in STOP_WORDS]
    kept = meaningful or tokens
    return list(dict.fromkeys(kept))


def normalized_sql(column: ColumnElement) -> ColumnElement:
    """SQL twin of :func:`normalize_text` built from plain Postgres functions.

    Order matters: ligatures and accents are folded before ``lower()`` so
    accented capitals do not depend on the collation, and ``lower()`` runs
    before the ``[^a-z0-9]`` collapse so ASCII capitals are not wiped out.
    """
    expr = column
    for src, dst in _LIGATURES.items():
        expr = func.replace(expr, src, dst)
    expr = func.lower(func.translate(expr, _TRANSLATE_FROM, _TRANSLATE_TO))
    # 'g' flag: replace every run, not only the first one.
    return func.btrim(func.regexp_replace(expr, "[^a-z0-9]+", " ", "g"))


# ---------------------------------------------------------------------------
# Query building
# ---------------------------------------------------------------------------


def _padded(normalized_column: ColumnElement) -> ColumnElement:
    """Prefix the normalised text with a space so every word, including the
    first one, is preceded by a separator and prefix-of-word matching becomes
    a plain ``LIKE '% token%'``."""
    return literal(" ").op("||")(normalized_column)


def _matches_all_tokens(
    normalized_column: ColumnElement, tokens: list[str]
) -> ColumnElement:
    """True when every token starts a word of the normalised text."""
    if not tokens:
        return false()
    padded = _padded(normalized_column)
    return and_(*(padded.contains(f" {token}", autoescape=True) for token in tokens))


def _word_position(
    normalized_column: ColumnElement, tokens: list[str]
) -> ColumnElement:
    """1-based offset of the first typed token in the normalised text.

    The first word typed is taken as the user's primary intent: with
    "mairie saumur", "Mairie de Saumur" (offset 1) must beat "Saumur,
    mairie annexe" (offset 8), which a min over all tokens would tie.
    ``tokens`` must not be empty (:func:`search_sites` returns early).
    """
    return func.strpos(_padded(normalized_column), f" {tokens[0]}")


def _apply_map_filters(stmt: Select, params: SiteSearchParams) -> Select:
    """Apply the active map filters with the same semantics as the front:
    usage in list, at least one attached PDL of one of the energy types,
    total surface within bounds with NULL counted as 0."""
    if params.usages:
        stmt = stmt.where(
            Site.usage_principal.in_([usage.value for usage in params.usages])
        )
    if params.surface_min is not None:
        stmt = stmt.where(func.coalesce(Site.surface_totale, 0) >= params.surface_min)
    if params.surface_max is not None:
        stmt = stmt.where(func.coalesce(Site.surface_totale, 0) <= params.surface_max)
    if params.types_energie:
        stmt = stmt.where(
            exists().where(
                DistributionPDL.site_id == Site.id,
                DistributionPDL.pdl_id == PDL.id,
                PDL.op_id == params.op_id,
                PDL.type_energie.in_(params.types_energie),
            )
        )
    return stmt


def _scoped_sites_subquery(params: SiteSearchParams) -> Subquery:
    """Sites of the organisation under the map filters, with the normalised
    name and address computed once, for the search and the listing."""
    # concat_ws skips NULLs; a site without any address piece yields '' and
    # never matches. All three address sources (BAN, manual, import) are
    # searched together since a site holds at most one of them.
    adresse_text = func.concat_ws(
        " ",
        cast(Adresse.numero, Text),
        Adresse.rep,
        Adresse.nom_voie,
        Adresse.code_postal,
        Adresse.nom_commune,
        Site.adresse_manuelle,
        Site.adresse_label_import,
        Site.code_postal_import,
        Site.nom_commune_import,
    )

    inner = (
        select(
            Site.id,
            Site.nom,
            Site.usage_principal,
            Adresse.cle_interop_ban,
            Adresse.numero,
            Adresse.rep,
            Adresse.nom_voie,
            Adresse.code_postal,
            Adresse.nom_commune,
            Site.adresse_manuelle,
            Site.adresse_label_import,
            Site.code_postal_import,
            Site.nom_commune_import,
            normalized_sql(Site.nom).label("normalized_nom"),
            normalized_sql(adresse_text).label("normalized_adresse"),
        )
        .select_from(Site)
        .outerjoin(Adresse, Site.adresse_principale_id == Adresse.cle_interop_ban)
        .where(Site.op_id == params.op_id)
    )
    inner = _apply_map_filters(inner, params)
    return inner.subquery("sites")


def build_search_query(
    params: SiteSearchParams,
    pdl_prefix: str,
    tokens: list[str],
    limit: int = MAX_RESULTS,
) -> Select:
    """Build the ranked search statement for one organisation.

    ``tokens`` are the normalised words matched against the name and the
    address (at least one); ``pdl_prefix`` is the typed text without blanks,
    matched against the start of the PDL numbers.

    An inner subquery scopes the sites (organisation, map filters) and
    computes the normalised name and address once; the outer select reuses
    them in the WHERE, the matched-field CASE and the ORDER BY (Postgres
    cannot reference a select alias from the WHERE clause).

    One row per site is guaranteed without DISTINCT: the address join is
    many-to-one and PDLs are only consulted through EXISTS.
    """
    sites = _scoped_sites_subquery(params)

    match_nom = _matches_all_tokens(sites.c.normalized_nom, tokens)
    match_adresse = _matches_all_tokens(sites.c.normalized_adresse, tokens)
    # PDL: the typed text, blanks removed, is a prefix of the number
    # (case-insensitive). Scoped to the organisation so the lookup walks the
    # PDLs of this OP only (index on pdl.op_id) instead of the whole table.
    match_pdl = exists().where(
        DistributionPDL.site_id == sites.c.id,
        DistributionPDL.pdl_id == PDL.id,
        PDL.op_id == params.op_id,
        func.lower(PDL.pdl_identifier).startswith(pdl_prefix.lower(), autoescape=True),
    )

    # Best match per site: name beats address beats PDL.
    matched_field = case(
        (match_nom, literal(MATCHED_FIELD_NOM)),
        (match_adresse, literal(MATCHED_FIELD_ADRESSE)),
        else_=literal(MATCHED_FIELD_PDL),
    )
    rank_group = case((match_nom, 1), (match_adresse, 2), else_=3)
    rank_position = case(
        (match_nom, _word_position(sites.c.normalized_nom, tokens)),
        (match_adresse, _word_position(sites.c.normalized_adresse, tokens)),
        # A PDL match is a prefix match: always at the start.
        else_=literal(1),
    )

    # Ties on the normalised name: ASCII only, so the order is the same
    # whatever the database collation (under C.UTF-8, lower(nom) would sort
    # "École" after "Zoo").
    return (
        select(sites, matched_field.label("matched_field"))
        .where(or_(match_nom, match_adresse, match_pdl))
        .order_by(rank_group, rank_position, sites.c.normalized_nom, sites.c.id)
        .limit(limit)
    )


# ---------------------------------------------------------------------------
# Response building
# ---------------------------------------------------------------------------


def build_display_adresse(row: Mapping[str, Any]) -> str | None:
    """Format the site's main address for display: BAN address first, then
    the manual free text, then the imported pieces, else None."""
    if row["cle_interop_ban"] is not None:
        return format_adresse_ban(
            numero=str(row["numero"]) if row["numero"] else None,
            rep=row["rep"],
            nom_voie=row["nom_voie"],
            code_postal=row["code_postal"],
            commune=row["nom_commune"],
            format_type="full",
        )
    if row["adresse_manuelle"]:
        return row["adresse_manuelle"].strip()
    return format_adresse_ban(
        nom_voie=row["adresse_label_import"],
        code_postal=row["code_postal_import"],
        commune=row["nom_commune_import"],
        format_type="full",
    )


async def search_sites(
    db: AsyncSession, params: SiteSearchParams, limit: int = MAX_RESULTS
) -> list[SiteSearchItemResponse]:
    """Return the sites of ``params.op_id`` matching ``params.q``, ranked,
    at most ``limit`` of them. Access to the organisation must have been
    checked by the caller."""
    q = params.q.strip()
    tokens = tokenize_query(q)
    if not tokens:
        # No letter or digit typed ("##", "--"): nothing can match a name or
        # an address, and no PDL number starts with punctuation only.
        return []
    pdl_prefix = "".join(q.split())
    result = await db.execute(build_search_query(params, pdl_prefix, tokens, limit))
    return [
        SiteSearchItemResponse(
            id=row["id"],
            nom=row["nom"],
            adresse=build_display_adresse(row),
            usage_principal=row["usage_principal"],
            matched_field=row["matched_field"],
        )
        for row in result.mappings().all()
    ]


def build_list_query(params: SiteSearchParams, limit: int) -> Select:
    """All the sites of the organisation under the map filters, by name."""
    sites = _scoped_sites_subquery(params)
    return select(sites).order_by(sites.c.normalized_nom, sites.c.id).limit(limit)


async def list_sites(
    db: AsyncSession, params: SiteSearchParams, limit: int
) -> list[SiteListItemResponse]:
    """Return the sites of ``params.op_id`` (``params.q`` ignored) sorted by
    name, at most ``limit`` of them, in the shape of the search results."""
    result = await db.execute(build_list_query(params, limit))
    return [
        SiteListItemResponse(
            id=row["id"],
            nom=row["nom"],
            adresse=build_display_adresse(row),
            usage_principal=row["usage_principal"],
        )
        for row in result.mappings().all()
    ]
