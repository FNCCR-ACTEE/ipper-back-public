"""User-related helpers shared across services."""

from collections.abc import Iterable

from app.enums.origine_compte import OrigineCompteEnum
from app.enums.segment_op import SegmentOpEnum
from app.enums.type_op import TypeOpEnum
from app.schemas.user import UserResponse


def user_display_name(user: UserResponse) -> str:
    """Human-readable user name denormalized on data rows.

    Mirrors the formatting used by AuthContextMiddleware for audit logs:
    'Prenom Nom' when both are present, email otherwise.
    """
    full_name = f"{user.prenom} {user.nom}".strip() if user.prenom and user.nom else ""
    return full_name or user.email


def organisme_principal(
    siret: str | None, roles_directs: Iterable[tuple[str, str, str]]
) -> str | None:
    """SIREN of a user's main OP among its direct OP roles.

    ``roles_directs`` are ``(op_id, role, op_nom)`` triples. The OP whose SIREN
    starts the ProConnect SIRET wins (the users export's "organisme public"
    identity check); otherwise the first role in (role, OP name, SIREN) order,
    the export's order. None without any direct OP role. Single source of the
    rule for the activity statistics and the LOGIN audit event.
    """
    candidats = sorted(roles_directs, key=lambda item: (item[1], item[2], item[0]))
    if not candidats:
        return None
    for op_id, _role, _nom in candidats:
        if _siret_de_l_op(siret, op_id):
            return op_id
    return candidats[0][0]


def _siret_de_l_op(siret: str | None, op_id: str) -> bool:
    """The ProConnect SIRET of the account belongs to the OP (SIREN prefix)."""
    return (siret or "").strip().startswith(op_id)


SEGMENT_PAR_TYPE_OP: dict[TypeOpEnum, SegmentOpEnum] = {
    **dict.fromkeys(
        (
            TypeOpEnum.smf,
            TypeOpEnum.syndicat_mixte,
            TypeOpEnum.syndicat_intercommunal_autre,
            TypeOpEnum.syndicat_intercommunal_a_vocation,
            TypeOpEnum.syndicat_intercommunal_a_vocation_multiple,
            TypeOpEnum.smo,
            TypeOpEnum.sivu,
            TypeOpEnum.sivom,
            TypeOpEnum.epci_sfp,
            TypeOpEnum.petr,
        ),
        SegmentOpEnum.syndicat,
    ),
    **dict.fromkeys(
        (
            TypeOpEnum.commune,
            TypeOpEnum.cc,
            TypeOpEnum.cu,
            TypeOpEnum.ca,
            TypeOpEnum.metro,
            TypeOpEnum.ept,
            TypeOpEnum.intercommunalite,
            TypeOpEnum.departement,
            TypeOpEnum.region,
            TypeOpEnum.collectivite_territoriale_specifique,
            TypeOpEnum.collectivite_de_paris,
            TypeOpEnum.met69,
        ),
        SegmentOpEnum.collectivite,
    ),
    **dict.fromkeys(
        (TypeOpEnum.etat, TypeOpEnum.agence_etat, TypeOpEnum.autre),
        SegmentOpEnum.autre,
    ),
}


def segment_op(type_op: str | None) -> SegmentOpEnum:
    """Family of an OP from its ``type_op``: ``autre`` without OP or type."""
    if type_op is None:
        return SegmentOpEnum.autre
    return SEGMENT_PAR_TYPE_OP.get(TypeOpEnum(type_op), SegmentOpEnum.autre)


def origine_compte(
    *,
    creation_op_acceptee: bool,
    demande_acceptee: bool,
    siret: str | None,
    op_ids_directs: Iterable[str],
    is_active: bool,
) -> OrigineCompteEnum | None:
    """How an account got activated, first matching rule wins: accepted OP
    creation request, accepted access request, direct role on the OP of its
    ProConnect SIRET, other direct OP role (granted by an OP admin), active
    without any direct OP role (activated by an IPPER admin). None for a
    pending account without any of these traces."""
    op_ids = list(op_ids_directs)
    if creation_op_acceptee:
        return OrigineCompteEnum.creation_op
    if demande_acceptee:
        return OrigineCompteEnum.demande_acces
    if any(_siret_de_l_op(siret, op_id) for op_id in op_ids):
        return OrigineCompteEnum.rattachement_siret
    if op_ids:
        return OrigineCompteEnum.admin_op
    if is_active:
        return OrigineCompteEnum.admin_ipper
    return None
