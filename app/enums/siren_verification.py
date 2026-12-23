import enum


class SirenVerificationStatusEnum(enum.StrEnum):
    """Per-SIREN outcome of ``POST /organismes-publics/verify``."""

    found = "found"
    error = "error"


class SirenVerificationErrorCodeEnum(enum.StrEnum):
    """Reason why a SIREN of ``POST /organismes-publics/verify`` is in error.

    - invalid_format: not exactly 9 digits once normalized
    - not_found: no organisme_public with this SIREN in the IPPER database
    - duplicate: normalized SIREN already seen earlier in the submitted list
    """

    invalid_format = "invalid_format"
    not_found = "not_found"
    duplicate = "duplicate"
