"""Monthly degree-day normal (2001-2020 mean) of a weather station.

The normal is frozen: it is the reference every year is compared to. It is
computed from the complete years only, and ``nombre_annees`` says how many
were used (``station_meteo.statut_normale`` summarizes it for the front-end).
"""

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
)
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class DjuNormale(Base):
    """Normal heating and cooling degree-days of one month of a station.

    Attributes:
        station_meteo_id: station (NUM_POSTE)
        mois: month 1-12
        djch: mean heating degree-days of the month over the complete years
        djfr: mean cooling degree-days of the month over the complete years
        periode_reference: years of the mean (``2001-2020``)
        nombre_annees: complete years used
        calculee_at: when the mean was computed
    """

    __tablename__ = "dju_normale"
    __table_group__ = DiagramGroup.referentiel
    __table_args__ = (
        CheckConstraint("mois BETWEEN 1 AND 12", name="mois_valide"),
        CheckConstraint("djch >= 0 AND djfr >= 0", name="dju_positifs"),
        {
            "comment": (
                "Degrés-jours normaux d'une station Météo-France pour un mois de "
                "l'année : moyenne 2001-2020, figée, servant de référence pour "
                "l'ajustement climatique. Calculée sur les seules années "
                "complètes ; aucune ligne pour une station dont la normale est "
                "insuffisante (station_meteo.statut_normale)."
            )
        },
    )

    station_meteo_id = Column(
        String(8),
        ForeignKey("station_meteo.numero_poste", ondelete="CASCADE"),
        primary_key=True,
        comment="Station Météo-France (station_meteo.numero_poste).",
    )
    mois = Column(Integer, primary_key=True, comment="Mois (1 à 12).")
    djch = Column(
        Float,
        nullable=False,
        comment=(
            "Calculé. Degrés-jours de chauffage normaux du mois (base 18 °C), "
            "en °C·jour : moyenne du mois sur les années complètes de la "
            "période de référence."
        ),
    )
    djfr = Column(
        Float,
        nullable=False,
        comment=(
            "Calculé. Degrés-jours de refroidissement normaux du mois (base "
            "18 °C), en °C·jour : moyenne du mois sur les années complètes de "
            "la période de référence."
        ),
    )
    periode_reference = Column(
        String(9),
        nullable=False,
        comment="Années sur lesquelles la moyenne est calculée (2001-2020).",
    )
    nombre_annees = Column(
        Integer,
        nullable=False,
        comment=(
            "Nombre d'années complètes de la période de référence utilisées "
            "pour la moyenne (20 au plus)."
        ),
    )
    calculee_at = Column(
        DateTime(timezone=True),
        nullable=False,
        comment="Date et heure du calcul ou du chargement de la normale.",
    )

    station = relationship("StationMeteo", back_populates="normales")
