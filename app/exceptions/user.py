"""User management error classes."""

from starlette.status import (
    HTTP_400_BAD_REQUEST,
    HTTP_403_FORBIDDEN,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from app.constants.user import USER_PREFERENCES_MAX_KEYS
from app.exceptions.base import BaseError
from app.ressources.string import (
    UTILISATEUR_NON_EN_ATTENTE,
    UTILISATEUR_PREFERENCES_TROP_NOMBREUSES,
)


class UserNotPendingError(BaseError):
    """Raised when activating a user that is not awaiting validation."""

    def __init__(self):
        super().__init__(
            name="UserNotPendingError",
            message=UTILISATEUR_NON_EN_ATTENTE,
            status_code=HTTP_400_BAD_REQUEST,
        )


class UserNotFoundError(BaseError):
    def __init__(self, message: str, status_code: int = HTTP_403_FORBIDDEN):
        super().__init__(
            name="UserNotFoundError",
            message=message,
            status_code=status_code,
        )


class UserPreferencesLimitError(BaseError):
    """Raised when merging a patch would leave more preference keys than allowed."""

    def __init__(self):
        super().__init__(
            name="UserPreferencesLimitError",
            message=UTILISATEUR_PREFERENCES_TROP_NOMBREUSES.format(
                max_keys=USER_PREFERENCES_MAX_KEYS
            ),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )
