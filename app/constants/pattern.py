import re

from app.enums.energy_type import EnergyTypeEnum


CLE_INTEROP_BAN_PATTERN = re.compile(
    r"^[a-zA-Z0-9]{4,8}_[a-zA-Z0-9]{4,8}_[a-zA-Z0-9]{4,8}(?:_[a-zA-Z0-9]+)?$"
)
# PDL identifier: alphanumeric + hyphen, 5-30 characters, at least one
# alphanumeric character (local distributors may use non-PRM/PCE alphanumeric
# identifiers of variable length). Uses a lookahead: Pydantic models validating
# against it need regex_engine="python-re".
PDL_IDENTIFIER_PATTERN = r"^(?=.*[a-zA-Z0-9])[a-zA-Z0-9-]{5,30}$"

# Enedis PRM (point de référence et de mesure): exactly 14 digits. Only such
# identifiers can be verified against SGE and synchronized (V1 scope).
ENEDIS_PRM_PATTERN = r"^[0-9]{14}$"

# GRDF PCE: 14 digits, or "GI" followed by 6 digits (injection / large meters).
GRDF_PCE_PATTERN = r"^(GI\d{6}|\d{14})$"

# Energy type → identifier format pattern (absent key = no format constraint)
ENERGY_TYPE_TO_FORMAT_PATTERN: dict[EnergyTypeEnum, str] = {
    EnergyTypeEnum.electricite: PDL_IDENTIFIER_PATTERN,
    EnergyTypeEnum.gaz_naturel: PDL_IDENTIFIER_PATTERN,
    EnergyTypeEnum.eau: PDL_IDENTIFIER_PATTERN,
}

# SIREN validation pattern
# 1. Format standard: exactement 9 chiffres (ex: "123456789")
# 2. Format temporaire: "U" suivi de 8 chiffres (ex: "U12345678")
SIREN_PATTERN = r"^(\d{9}|U\d{8})$"

# Key of a user display preference (``users.preferences``): a lowerCamelCase
# identifier, as every other key of an API payload (``tutoBienvenueVu``).
USER_PREFERENCE_KEY_PATTERN = r"^[a-z][a-zA-Z0-9]{0,63}$"
