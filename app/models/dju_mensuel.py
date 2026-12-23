"""Actual monthly degree-days of a weather station, from January 2021.

Rows are upserted by the loading command and later by the monthly refresh:
Météo-France revises its files a posteriori, so the last months of a station
are recomputed each time. A month is usable for an adjustment only when
``est_complet`` is true.
"""

from sqlalchemy import (
    Boolean,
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


class DjuMensuel(Base):
    """Heating and cooling degree-days of one month of a station.

    Attributes:
        station_meteo_id: station (NUM_POSTE)
        annee: year (>= 2021)
        mois: month 1-12
        djch: heating degree-days of the month
        djfr: cooling degree-days of the month
        nombre_jours: days of the month with both Tmin and Tmax
        est_complet: every day of the month has a value
        source_fichier: Météo-France file the values come from
            (``previous-1950-2024`` or ``latest-2025-2026``)
        calcule_at: when the values were computed
    """

    __tablename__ = "dju_mensuel"
    __table_group__ = DiagramGroup.referentiel
    __table_args__ = (
        CheckConstraint("mois BETWEEN 1 AND 12", name="mois_valide"),
        CheckConstraint("annee >= 2021", name="annee_min"),
        CheckConstraint("djch >= 0 AND djfr >= 0", name="dju_positifs"),
        {
            "comment": (
                "Degrés-jours réels d'une station Météo-France pour un mois, "
                "depuis janvier 2021 (base 18 °C, méthode « professionnels de "
                "l'énergie » de l'arrêté OPERAT). Calculés à partir des "
                "températures quotidiennes Tmin / Tmax des fichiers Météo-France "
                "et recalculés chaque mois, Météo-France révisant ses fichiers a "
                "posteriori. Comparés à dju_normale pour l'ajustement climatique."
            )
        },
    )

    station_meteo_id = Column(
        String(8),
        ForeignKey("station_meteo.numero_poste", ondelete="CASCADE"),
        primary_key=True,
        comment="Station Météo-France (station_meteo.numero_poste).",
    )
    annee = Column(Integer, primary_key=True, comment="Année (2021 ou après).")
    mois = Column(Integer, primary_key=True, comment="Mois (1 à 12).")
    djch = Column(
        Float,
        nullable=False,
        comment=(
            "Calculé. Degrés-jours de chauffage du mois (base 18 °C), en "
            "°C·jour : somme des degrés-jours des jours mesurés."
        ),
    )
    djfr = Column(
        Float,
        nullable=False,
        comment=(
            "Calculé. Degrés-jours de refroidissement du mois (base 18 °C), en "
            "°C·jour : somme des degrés-jours des jours mesurés."
        ),
    )
    nombre_jours = Column(
        Integer,
        nullable=False,
        comment=(
            "Nombre de jours du mois ayant à la fois une température minimale "
            "et maximale dans les fichiers Météo-France."
        ),
    )
    est_complet = Column(
        Boolean,
        nullable=False,
        comment=(
            "Vrai si tous les jours du mois ont une mesure. Faux = mois "
            "incomplet (en cours ou trous de mesure), non utilisé pour "
            "l'ajustement climatique."
        ),
    )
    source_fichier = Column(
        String(64),
        nullable=False,
        comment=(
            "Fichier Météo-France dont viennent les valeurs : historique "
            "consolidé (ex. previous-1950-2024) ou fichier courant mis à jour "
            "quotidiennement (ex. latest-2025-2026). Technique."
        ),
    )
    calcule_at = Column(
        DateTime(timezone=True),
        nullable=False,
        comment="Date et heure du dernier calcul des valeurs du mois.",
    )

    station = relationship("StationMeteo", back_populates="mensuels")
