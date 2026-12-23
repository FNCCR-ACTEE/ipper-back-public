"""Frozen proof of a data-collection consent.

The proof is a JSON snapshot of what the signer saw, ticked and filled when
the consent was granted, written once on ``consentement_collecte.preuve``.
It copies the values instead of pointing at them: the user, the OP or the
PDLs may change or disappear afterwards, while the distributor may ask for
the proof for years (GRDF ADICT contract, art. 5.1.1 and appendix 2:
identified author, date, ticked or filled fields, holder, meters).

Pure function only: the caller reads the database and stores the result.
"""

from datetime import date, datetime
from typing import Any

from app.enums.consentement_provider import ConsentementProviderEnum
from app.models.user import User
from app.schemas.consentement import ConsentementTitulaireCreate
from app.schemas.session import RequestMetadata


def _json_value(value: Any) -> Any:
    """ISO text for the dates, everything else as is."""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def build_preuve(
    *,
    provider: ConsentementProviderEnum,
    op_id: str,
    op_name: str | None,
    titulaire: ConsentementTitulaireCreate,
    date_debut: date | None,
    user: User,
    pces: list[tuple[str, str | None]],
    perimetre: dict[str, Any],
    accepte_le: datetime,
    metadata: RequestMetadata | None,
) -> dict[str, Any]:
    """Snapshot of a consent at the moment it is granted.

    ``date_debut`` is the first day of validity stored on the consent;
    ``pces`` lists ``(PCE, postal code)`` of the meters covered at signature;
    ``perimetre`` is the data perimeter asked to the distributor. The result
    only holds JSON-native values, so it reads back unchanged from JSONB.
    """
    return {
        "provider": provider.value,
        "op": {"id": op_id, "nom": op_name},
        "texte_consentement_version": titulaire.texte_consentement_version,
        # Ticked boxes: both are guaranteed true by the request schema,
        # which rejects the consent otherwise.
        "champs": {
            "data_collection_accepted": True,
            "privacy_notice_acknowledged": True,
        },
        "titulaire": {
            "raison_sociale": titulaire.raison_sociale,
            "courriel": titulaire.courriel,
            "telephone": titulaire.telephone,
        },
        "date_debut": _json_value(date_debut),
        "date_fin": _json_value(titulaire.date_fin),
        "perimetre": {key: _json_value(value) for key, value in perimetre.items()},
        "pce": [
            {"pce": pce, "code_postal": code_postal}
            for pce, code_postal in sorted(pces, key=lambda item: item[0])
        ],
        "signataire": {
            "nom": user.nom,
            "prenom": user.prenom,
            "email": user.email,
        },
        "accepte_le": accepte_le.isoformat(),
        "ip": metadata.ip if metadata else None,
        "user_agent": metadata.user_agent if metadata else None,
    }
