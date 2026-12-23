"""Degree-days and climatic adjustment formulas of the Operat method
(decree of 10 April 2020, article 5 and annexe III).

Pure functions, the single implementation shared by the loading command,
the adjustment service and the control script of ``scripts/dju``.
"""

from typing import NamedTuple


REFERENCE_THRESHOLD_C = 18.0
ECART_MIN = -0.5
ECART_MAX = 1.0


class DegreeDays(NamedTuple):
    """Heating and cooling degree-days of one day."""

    chauffage: float
    refroidissement: float


def degree_days(tn: float, tx: float, s: float = REFERENCE_THRESHOLD_C) -> DegreeDays:
    """Degree-days of one day from its minimum ``tn`` and maximum ``tx``,
    "professionnels de l'énergie" method of annexe III.

    Three cases around the reference temperature ``s``: the whole day below
    it (heating only), the whole day above it (cooling only), or ``s``
    between the two extremes (weighted share of each).
    """
    tmoy = (tn + tx) / 2
    if s > tx:
        return DegreeDays(s - tmoy, 0.0)
    if s <= tn:
        return DegreeDays(0.0, tmoy - s)
    return DegreeDays(
        (s - tn) * (0.08 + 0.42 * (s - tn) / (tx - tn)),
        (tx - s) * (0.08 + 0.42 * (tx - s) / (tx - tn)),
    )


def ecart_borne(normale: float, reel: float) -> float:
    """Bounded relative gap ``(normale − reel) / reel`` of article 5.

    A null actual value means no degree-day at all over the period (no
    heating or cooling need): the gap is 0, nothing to adjust. Bounded to
    [−50 %; +100 %] as the decree requires.
    """
    if reel <= 0:
        return 0.0
    return max(ECART_MIN, min((normale - reel) / reel, ECART_MAX))


def part_estimee(coefficient: float, normale_annuelle: float) -> float:
    """Share of the consumption attributed to heating or cooling when it is
    unknown: ``coefficient × DJ normale annuelle``, capped at 1."""
    return min(1.0, coefficient * normale_annuelle)


def facteur_ajustement(
    *,
    part_chauffage: float,
    ecart_chauffage: float,
    part_refroidissement: float,
    ecart_refroidissement: float,
    part_surface_chauffee: float = 1.0,
    part_surface_refroidie: float = 1.0,
) -> float:
    """Multiplier turning a raw consumption into its climate-adjusted value.

    ``1 + Σ part_surface × part × ecart`` for heating and cooling: the share
    of the consumption that depends on the climate, weighted by the share
    of the floor area concerned, is corrected by the bounded gap.
    """
    return (
        1.0
        + part_surface_chauffee * part_chauffage * ecart_chauffage
        + part_surface_refroidie * part_refroidissement * ecart_refroidissement
    )
