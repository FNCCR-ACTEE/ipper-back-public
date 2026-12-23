"""Utility functions for address formatting."""


def format_adresse_ban(
    numero: str | None = None,
    rep: str | None = None,
    nom_voie: str | None = None,
    code_postal: str | None = None,
    commune: str | None = None,
    format_type: str = "short",
) -> str | None:
    """
    Format address components into a readable string.

    Args:
        numero: Street number
        rep: Repetition (bis, ter, etc.)
        nom_voie: Street name
        code_postal: Postal code
        commune: City/municipality name
        format_type: "short" for "numero rep nom_voie" or "full" for complete address

    Returns:
        Formatted address string or None if no components provided

    Examples:
        >>> format_adresse_ban("13", None, "rue Marcel Cachan", format_type="short")
        "13 rue Marcel Cachan"

        >>> format_adresse_ban("13", "bis", "rue Marcel Cachan", format_type="short")
        "13 bis rue Marcel Cachan"

        >>> format_adresse_ban("13", None, "rue Marcel Cachan", "49400", "Saumur", format_type="full")
        "13 rue Marcel Cachan, 49400 Saumur"

        >>> format_adresse_ban("13", None, None, format_type="short")
        "13"

        >>> format_adresse_ban(None, None, None, format_type="short")
        None
    """
    if format_type == "full":
        street_part = _format_street_part(numero, rep, nom_voie)
        city_part = _format_city_part(code_postal, commune)

        if street_part and city_part:
            return f"{street_part}, {city_part}".strip()
        elif street_part:
            return street_part
        elif city_part:
            return city_part
        else:
            return None
    else:
        return _format_street_part(numero, rep, nom_voie)


def _format_street_part(
    numero: str | None = None,
    rep: str | None = None,
    nom_voie: str | None = None,
) -> str | None:
    """Format street number, repetition, and name."""
    parts = []

    if numero:
        parts.append(str(numero).strip())

    if rep:
        parts.append(rep.strip())

    if nom_voie:
        parts.append(nom_voie.strip())

    return " ".join(parts) if parts else None


def _format_city_part(
    code_postal: str | None = None, commune: str | None = None
) -> str | None:
    """Format postal code and city."""
    if code_postal and commune:
        return f"{code_postal.strip()} {commune.strip()}"
    elif code_postal:
        return code_postal.strip()
    elif commune:
        return commune.strip()
    else:
        return None
