"""Climatic adjustment factor of a site, per month or per year.

The row carries a factor, never a consumption: the raw values stay in
``consommation_pdl`` and ``livraison_pdl``, and the adjusted consumption is
read as ``brute × facteur``. One row per (site, annee, mois); ``mois`` is
NULL for a yearly factor (Operat import, whose consumptions are yearly).

The factor is::

    facteur = 1 + part_surface_chauffee × part_chauffage × ecart_chauffage
                + part_surface_refroidie × part_refroidissement × ecart_refroidissement

where ``ecart_*`` is the bounded relative gap between the normal and the
actual degree-days, ``part_chauffage`` the heating share of the consumption
estimated by the decree from the usage category and the station's normal, and
``part_surface_*`` the share of the site's floor area that is heated or
cooled. Every input is stored so the row can be read and replayed.
"""

import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.ajustement_methode import AjustementMethodeEnum
from app.enums.diagram_group import DiagramGroup


class AjustementClimatique(Base):
    """Adjustment factor of one period of a site.

    Attributes:
        id: Unique identifier (UUID)
        site_id: adjusted site
        annee: year
        mois: month 1-12, NULL for the whole year
        station_meteo_id: station used for the degree-days (NULL for an
            imported factor)
        djch_reel / djfr_reel: actual degree-days of the period
        djch_normale / djfr_normale: normal degree-days of the period
        ecart_chauffage / ecart_refroidissement: bounded gap
            max(-0.5, min((normale - reel) / reel, 1))
        part_chauffage / part_refroidissement: estimated share of the
            consumption, min(1, coefficient × normale annuelle)
        part_surface_chauffee / part_surface_refroidie: share of the floor
            area of the site that is heated / cooled (1 when unknown)
        facteur: multiplier applied to the raw consumption
        methode: AjustementMethodeEnum (calcul_dju or operat_import)
        est_complet: the period is closed and all its degree-days are complete
        version_coefficients: decree version of the category coefficients
        calcule_at: when the factor was computed
    """

    __tablename__ = "ajustement_climatique"
    __table_group__ = DiagramGroup.energie
    __table_args__ = (
        CheckConstraint(
            "mois IS NULL OR mois BETWEEN 1 AND 12",
            name="mois_valide",
        ),
        CheckConstraint(
            "methode IN ('calcul_dju', 'operat_import')",
            name="methode_valide",
        ),
        CheckConstraint("facteur > 0", name="facteur_positif"),
        # One row per period and method: an imported Operat factor and the
        # computed one coexist, the readers prefer the imported one.
        UniqueConstraint(
            "site_id",
            "annee",
            "mois",
            "methode",
            name="uq_ajustement_climatique_site_id_annee_mois_methode",
            postgresql_nulls_not_distinct=True,
        ),
        {
            "comment": (
                "Facteur d'ajustement climatique d'un site pour un mois ou une "
                "année (mois NULL) : consommation ajustée = consommation brute × "
                "facteur. Calculé par IPPER à partir des degrés-jours de la "
                "station Météo-France du site (methode = calcul_dju), ou importé "
                "d'OPERAT (operat_import, annuel). Lignes produites seulement pour "
                "les années où le site a une consommation ou une livraison ; les "
                "consommations elles-mêmes ne sont jamais modifiées."
            )
        },
    )

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique du facteur d'ajustement (UUID).",
    )
    site_id = Column(
        UUID(as_uuid=True),
        ForeignKey("site.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="Site concerné (site.id).",
    )
    annee = Column(Integer, nullable=False, comment="Année de la période.")
    mois = Column(
        Integer,
        nullable=True,
        comment="Mois de la période (1 à 12) ; NULL pour l'année entière.",
    )
    station_meteo_id = Column(
        String(8),
        ForeignKey("station_meteo.numero_poste", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment=(
            "Station Météo-France affectée au site lors du calcul "
            "(station_meteo.numero_poste). NULL pour un facteur importé d'OPERAT."
        ),
    )
    djch_reel = Column(
        Float,
        nullable=True,
        comment=(
            "Degrés-jours de chauffage réels de la période (base 18 °C), en "
            "°C·jour. NULL pour un facteur importé d'OPERAT."
        ),
    )
    djch_normale = Column(
        Float,
        nullable=True,
        comment=(
            "Degrés-jours de chauffage normaux de la période (moyenne 2001-2020 "
            "de la station), en °C·jour. NULL pour un facteur importé d'OPERAT."
        ),
    )
    djfr_reel = Column(
        Float,
        nullable=True,
        comment=(
            "Degrés-jours de refroidissement réels de la période (base 18 °C), "
            "en °C·jour. NULL pour un facteur importé d'OPERAT."
        ),
    )
    djfr_normale = Column(
        Float,
        nullable=True,
        comment=(
            "Degrés-jours de refroidissement normaux de la période (moyenne "
            "2001-2020 de la station), en °C·jour. NULL pour un facteur importé "
            "d'OPERAT."
        ),
    )
    ecart_chauffage = Column(
        Float,
        nullable=True,
        comment=(
            "Calculé. Écart relatif borné entre degrés-jours de chauffage normaux "
            "et réels : max(-0,5 ; min((normale - réel) / réel ; 1))."
        ),
    )
    ecart_refroidissement = Column(
        Float,
        nullable=True,
        comment=(
            "Calculé. Écart relatif borné entre degrés-jours de refroidissement "
            "normaux et réels : max(-0,5 ; min((normale - réel) / réel ; 1))."
        ),
    )
    part_chauffage = Column(
        Float,
        nullable=True,
        comment=(
            "Calculé. Part estimée de la consommation due au chauffage (0 à 1) : "
            "coefficient OPERAT de la catégorie d'usage du site × degrés-jours "
            "de chauffage normaux annuels de la station, plafonné à 1."
        ),
    )
    part_refroidissement = Column(
        Float,
        nullable=True,
        comment=(
            "Calculé. Part estimée de la consommation due au refroidissement "
            "(0 à 1) : coefficient OPERAT de la catégorie d'usage du site × "
            "degrés-jours de refroidissement normaux annuels, plafonné à 1."
        ),
    )
    part_surface_chauffee = Column(
        Float,
        nullable=True,
        comment=(
            "Calculé. Part de la surface plancher du site qui est chauffée "
            "(0 à 1), d'après ses bâtiments ; 1 si aucun bâtiment n'a de "
            "surface plancher."
        ),
    )
    part_surface_refroidie = Column(
        Float,
        nullable=True,
        comment=(
            "Calculé. Part de la surface plancher du site qui est refroidie "
            "(0 à 1) ; la surface chauffée est prise quand la surface refroidie "
            "d'un bâtiment n'est pas renseignée."
        ),
    )
    facteur = Column(
        Float,
        nullable=False,
        comment=(
            "Calculé. Multiplicateur appliqué à la consommation brute : 1 + "
            "part_surface_chauffee × part_chauffage × ecart_chauffage + "
            "part_surface_refroidie × part_refroidissement × "
            "ecart_refroidissement. Pour un import OPERAT, rapport consommation "
            "ajustée / consommation de l'export."
        ),
    )
    methode = Column(
        String(16),
        nullable=False,
        comment=(
            "Origine du facteur : calcul_dju (calculé par IPPER) ou "
            "operat_import (importé d'OPERAT, ligne annuelle). Pour une même "
            "période, le facteur importé prime. "
            f"Valeurs : {', '.join(e.value for e in AjustementMethodeEnum)}."
        ),
    )
    est_complet = Column(
        Boolean,
        nullable=False,
        comment=(
            "Vrai si la période est close et tous ses degrés-jours publiés (pour "
            "une année : douze mois complets). Faux = facteur provisoire, non "
            "appliqué."
        ),
    )
    version_coefficients = Column(
        String(32),
        nullable=True,
        comment=(
            "Version de l'arrêté fournissant les coefficients OPERAT utilisés "
            "(ex. ATDL2430864A-2025-08-01)."
        ),
    )
    calcule_at = Column(
        DateTime(timezone=True),
        nullable=False,
        comment="Date et heure du calcul ou de l'import du facteur.",
    )

    site = relationship("Site", back_populates="ajustements_climatiques")
    station = relationship("StationMeteo")
