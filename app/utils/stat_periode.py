"""Civil-day period helpers for the partner usage statistics (Europe/Paris)."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo


STATS_TIMEZONE = ZoneInfo("Europe/Paris")
DEFAULT_PERIODE_JOURS = 30
MAX_PERIODE_JOURS = 366
# Technical lower bound: no platform data predates it, and it keeps the
# derived datetimes (period bounds minus look-back windows) in range.
MIN_PERIODE_DATE = date(2020, 1, 1)


def today_paris() -> date:
    return datetime.now(STATS_TIMEZONE).date()


def resolve_periode(
    date_debut: date | None, date_fin: date | None
) -> tuple[date, date]:
    """Apply the defaults (last 30 days, ending today in Europe/Paris) and check
    the bounds. Raises ``ValueError`` when the period ends in the future, is
    inverted or too long."""
    today = today_paris()
    fin = date_fin or today
    debut = date_debut or fin - timedelta(days=DEFAULT_PERIODE_JOURS - 1)
    if fin > today:
        raise ValueError("date_fin ne peut pas être dans le futur")
    if debut < MIN_PERIODE_DATE:
        raise ValueError(
            f"date_debut ne peut pas être antérieure au {MIN_PERIODE_DATE.isoformat()}"
        )
    if debut > fin:
        raise ValueError("date_debut doit être antérieure ou égale à date_fin")
    if nombre_jours(debut, fin) > MAX_PERIODE_JOURS:
        raise ValueError(f"la période ne peut pas dépasser {MAX_PERIODE_JOURS} jours")
    return debut, fin


def nombre_jours(date_debut: date, date_fin: date) -> int:
    return (date_fin - date_debut).days + 1


def periode_bounds(date_debut: date, date_fin: date) -> tuple[datetime, datetime]:
    """Aware ``[start, end)`` datetimes covering the civil days ``date_debut``
    to ``date_fin`` inclusive, in Europe/Paris."""
    start = datetime.combine(date_debut, time.min, tzinfo=STATS_TIMEZONE)
    end = datetime.combine(
        date_fin + timedelta(days=1), time.min, tzinfo=STATS_TIMEZONE
    )
    return start, end
