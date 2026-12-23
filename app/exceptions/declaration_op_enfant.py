"""Child-OP perimeter declaration error classes."""

from uuid import UUID

from starlette.status import (
    HTTP_400_BAD_REQUEST,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_413_CONTENT_TOO_LARGE,
    HTTP_415_UNSUPPORTED_MEDIA_TYPE,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from app.exceptions.base import BaseError
from app.ressources.string import (
    DECLARATION_OP_ENFANT_CYCLE,
    DECLARATION_OP_ENFANT_DEJA_VERIFIEE,
    DECLARATION_OP_ENFANT_FICHIER_DECOMPRESSE_TROP_VOLUMINEUX,
    DECLARATION_OP_ENFANT_FICHIER_FORMAT_NON_SUPPORTE,
    DECLARATION_OP_ENFANT_FICHIER_ILLISIBLE,
    DECLARATION_OP_ENFANT_FICHIER_TROP_VOLUMINEUX,
    DECLARATION_OP_ENFANT_LISTE_VIDE,
    DECLARATION_OP_ENFANT_VERIFICATION_INTROUVABLE,
    NOTIFICATION_ADMINS_AUCUN_ADMINISTRATEUR,
    NOTIFICATION_ADMINS_RIEN_A_DECLARER,
)


class DeclarationOpEnfantFichierTropVolumineuxError(BaseError):
    """Raised when the uploaded SIREN file exceeds the size limit (413)."""

    def __init__(self, taille: int, max_taille: int) -> None:
        super().__init__(
            name="DeclarationOpEnfantFichierTropVolumineuxError",
            message=DECLARATION_OP_ENFANT_FICHIER_TROP_VOLUMINEUX.format(
                taille=taille, max_taille=max_taille
            ),
            status_code=HTTP_413_CONTENT_TOO_LARGE,
        )


class DeclarationOpEnfantFichierDecompresseTropVolumineuxError(BaseError):
    """Raised when an .xlsx declares more decompressed bytes than allowed (413)."""

    def __init__(self, taille: int, max_taille: int) -> None:
        super().__init__(
            name="DeclarationOpEnfantFichierDecompresseTropVolumineuxError",
            message=DECLARATION_OP_ENFANT_FICHIER_DECOMPRESSE_TROP_VOLUMINEUX.format(
                taille=taille, max_taille=max_taille
            ),
            status_code=HTTP_413_CONTENT_TOO_LARGE,
        )


class DeclarationOpEnfantFichierFormatNonSupporteError(BaseError):
    """Raised when the uploaded file is neither .csv nor .xlsx (415)."""

    def __init__(self, extension: str) -> None:
        super().__init__(
            name="DeclarationOpEnfantFichierFormatNonSupporteError",
            message=DECLARATION_OP_ENFANT_FICHIER_FORMAT_NON_SUPPORTE.format(
                extension=extension or "(aucune)"
            ),
            status_code=HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        )


class DeclarationOpEnfantFichierIllisibleError(BaseError):
    """Raised when the uploaded file cannot be parsed as CSV / XLSX (422)."""

    def __init__(self, detail: str) -> None:
        super().__init__(
            name="DeclarationOpEnfantFichierIllisibleError",
            message=DECLARATION_OP_ENFANT_FICHIER_ILLISIBLE.format(detail=detail),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class DeclarationOpEnfantListeVideError(BaseError):
    """Raised when a declared list holds no known collectivité (422).

    A declaration can never empty the perimeter of an OP: the declaration (or
    its acceptance) and the perimeter replacement are both refused.
    """

    def __init__(self, op_id: str) -> None:
        super().__init__(
            name="DeclarationOpEnfantListeVideError",
            message=DECLARATION_OP_ENFANT_LISTE_VIDE.format(op_id=op_id),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class DeclarationOpEnfantCycleError(BaseError):
    """Raised when a declared child is an ancestor of the OP (IS-2159, 422).

    Attaching an ancestor under the OP would close a cycle in the hierarchy:
    the OP tree of the users concerned would lose its root and they would
    lose every access. The whole declaration is refused, nothing is written.
    """

    def __init__(self, op_id: str, sirens: list[str]) -> None:
        super().__init__(
            name="DeclarationOpEnfantCycleError",
            message=DECLARATION_OP_ENFANT_CYCLE.format(
                op_id=op_id, sirens=", ".join(sirens)
            ),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class DeclarationOpEnfantVerificationNotFoundError(BaseError):
    """Raised when no verification request matches the id (IS-2016, 404).

    Also raised for a declaration that exists but carries no verification
    request (``verification_status`` NULL): it is not part of the CSM queue.
    """

    def __init__(self, declaration_id: UUID) -> None:
        super().__init__(
            name="DeclarationOpEnfantVerificationNotFoundError",
            message=DECLARATION_OP_ENFANT_VERIFICATION_INTROUVABLE.format(
                declaration_id=declaration_id
            ),
            status_code=HTTP_404_NOT_FOUND,
        )


class DeclarationOpEnfantDejaVerifieeError(BaseError):
    """Raised when a verification request was already marked verified (400)."""

    def __init__(self, declaration_id: UUID) -> None:
        super().__init__(
            name="DeclarationOpEnfantDejaVerifieeError",
            message=DECLARATION_OP_ENFANT_DEJA_VERIFIEE.format(
                declaration_id=declaration_id
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )


class NotificationAdminsAucunAdministrateurError(BaseError):
    """Raised when the OP has no administrator to notify (409)."""

    def __init__(self, op_id: str) -> None:
        super().__init__(
            name="NotificationAdminsAucunAdministrateurError",
            message=NOTIFICATION_ADMINS_AUCUN_ADMINISTRATEUR.format(op_id=op_id),
            status_code=HTTP_409_CONFLICT,
        )


class NotificationAdminsRienADeclarerError(BaseError):
    """Raised when there is nothing left to declare on the OP (409).

    Either its member collectivities are already declared, or it has none.
    """

    def __init__(self, op_id: str) -> None:
        super().__init__(
            name="NotificationAdminsRienADeclarerError",
            message=NOTIFICATION_ADMINS_RIEN_A_DECLARER.format(op_id=op_id),
            status_code=HTTP_409_CONFLICT,
        )
