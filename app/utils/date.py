"""Calendar helpers."""

from datetime import date


def add_years(value: date, years: int) -> date:
    """Shift ``value`` by ``years`` calendar years (negative to go back).

    February 29 falls back to February 28 when the target year is not a leap
    year, so the result never overflows the month.
    """
    try:
        return value.replace(year=value.year + years)
    except ValueError:
        return value.replace(year=value.year + years, day=28)


MOIS_FR = (
    "janvier",
    "février",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "août",
    "septembre",
    "octobre",
    "novembre",
    "décembre",
)


def format_date_fr(value: date) -> str:
    """Spell a date out in French, e.g. ``17 décembre 2026`` (``1er`` on the 1st)."""
    day = "1er" if value.day == 1 else str(value.day)
    return f"{day} {MOIS_FR[value.month - 1]} {value.year}"
