"""Weather stations of the Operat climatic adjustment (annexe III).

One row per Météo-France station followed by IPPER: the stations listed in
annexe III of the decree, plus the fallback stations chosen for a closed
annexe station. The primary key is the Météo-France ``NUM_POSTE`` (INSEE
code of the commune followed by three digits), the only stable identifier
across the open-data files.
"""

from geoalchemy2 import Geometry
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import relationship

from app.constants.geo import SRID_WGS_84
from app.db.base import Base
from app.enums.diagram_group import DiagramGroup
from app.enums.station_meteo_origine import StationMeteoOrigineEnum
from app.enums.statut_normale import StatutNormaleEnum


class StationMeteo(Base):
    """A Météo-France station used to compute degree-days.

    Attributes:
        numero_poste: Météo-France NUM_POSTE (8 digits), primary key
        departements: ``StationMeteoDepartement`` rows, the départements
            (01..95, 2A, 2B, 971..976) the station serves; Montsouris and
            Orly serve two each
        nom_annexe: name as printed in annexe III
        nom_meteo_france: NOM_USUEL of the open-data files
        zone_climatique: H1a..H3 or DROM
        com_part: geomorphological part of annexe III (Littoral, Altitude...),
            empty when the station is the only one of its département
        altitude_m: altitude of annexe III (metres)
        position: station location (WGS 84)
        version_arrete: decree version that listed the station
        origine: StationMeteoOrigineEnum (annexe_iii or repli)
        date_active_depuis: first day of data in the open-data files
        date_active_jusqua: last day of data when the station is closed
        est_remplacee: the station is closed and its actuals come from
            ``remplacee_par_id`` (front-end flag)
        remplacee_par_id: NUM_POSTE of the fallback station
        statut_normale: StatutNormaleEnum (front-end flag)
        verifiee_at: last liveness check against the open-data files
    """

    __tablename__ = "station_meteo"
    __table_group__ = DiagramGroup.referentiel
    __table_args__ = (
        CheckConstraint(
            "origine IN ('annexe_iii', 'repli')",
            name="origine_valide",
        ),
        CheckConstraint(
            "statut_normale IN ('complete', 'partielle', 'insuffisante')",
            name="statut_normale_valide",
        ),
        CheckConstraint(
            "NOT est_remplacee OR remplacee_par_id IS NOT NULL",
            name="remplacement_coherent",
        ),
        {
            "comment": (
                "Stations Météo-France utilisées pour l'ajustement climatique "
                "des consommations : stations de l'annexe III de l'arrêté OPERAT "
                "et stations de repli choisies pour une station fermée. Chargées "
                "depuis le classeur de référence des stations ; "
                "chaque site est rattaché à une station (site.station_meteo_id)."
            )
        },
    )

    numero_poste = Column(
        String(8),
        primary_key=True,
        comment=(
            "Numéro de poste Météo-France (NUM_POSTE, 8 chiffres : code INSEE "
            "de la commune suivi de trois chiffres)."
        ),
    )
    nom_annexe = Column(
        Text,
        nullable=False,
        comment="Nom de la station tel qu'écrit dans l'annexe III de l'arrêté.",
    )
    nom_meteo_france = Column(
        Text,
        nullable=True,
        comment="Nom usuel de la station dans les fichiers Météo-France (NOM_USUEL).",
    )
    zone_climatique = Column(
        String(16),
        nullable=False,
        comment="Zone climatique de l'annexe III (H1a à H3, ou DROM).",
    )
    com_part = Column(
        String(32),
        nullable=True,
        comment=(
            "Précision géographique de l'annexe III (Littoral, Altitude, "
            "Intérieur…) qui distingue les stations d'un même département ; "
            "vide quand la station est la seule de son département."
        ),
    )
    altitude_m = Column(
        Integer,
        nullable=True,
        comment=(
            "Altitude de la station en mètres, d'après l'annexe III ; sert à "
            "choisir la station la plus proche en altitude d'un site."
        ),
    )
    position = Column(
        Geometry("POINT", srid=SRID_WGS_84),
        nullable=True,
        comment=(
            "Localisation de la station d'après Météo-France (POINT, WGS 84 / "
            "EPSG:4326)."
        ),
    )
    version_arrete = Column(
        Text,
        nullable=False,
        comment="Version de l'arrêté (annexe III) dont la ligne découle.",
    )
    origine = Column(
        String(16),
        nullable=False,
        comment=(
            "Raison de la présence de la station : annexe_iii (listée dans "
            "l'annexe III) ou repli (station de remplacement choisie par IPPER "
            "pour une station fermée). "
            f"Valeurs : {', '.join(e.value for e in StationMeteoOrigineEnum)}."
        ),
    )
    date_active_depuis = Column(
        Date,
        nullable=True,
        comment=(
            "Premier jour de données de la station dans les fichiers "
            "Météo-France. Non alimentée à ce jour."
        ),
    )
    date_active_jusqua = Column(
        Date,
        nullable=True,
        comment=(
            "Dernier jour de données d'une station fermée ; NULL si la station "
            "est active."
        ),
    )
    est_remplacee = Column(
        Boolean,
        nullable=False,
        server_default="FALSE",
        comment=(
            "Vrai si la station est fermée et que ses degrés-jours réels "
            "viennent de la station de repli (remplacee_par_id) ; sa normale "
            "reste la sienne."
        ),
    )
    remplacee_par_id = Column(
        String(8),
        ForeignKey("station_meteo.numero_poste", ondelete="SET NULL"),
        nullable=True,
        comment=(
            "Station de repli qui fournit les degrés-jours réels "
            "(station_meteo.numero_poste) ; NULL si la station n'est pas "
            "remplacée."
        ),
    )
    statut_normale = Column(
        String(16),
        nullable=False,
        comment=(
            "Fiabilité de la normale 2001-2020 : complete (20 années "
            "complètes), partielle (10 à 19, normale calculée et signalée), "
            "insuffisante (moins de 10, pas de normale donc pas d'ajustement). "
            f"Valeurs : {', '.join(e.value for e in StatutNormaleEnum)}."
        ),
    )
    verifiee_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment=(
            "Date et heure du dernier contrôle trouvant la station dans les "
            "fichiers Météo-France (chargement ou rafraîchissement mensuel) ; "
            "NULL pour une station fermée."
        ),
    )

    remplacee_par = relationship(
        "StationMeteo", remote_side=[numero_poste], foreign_keys=[remplacee_par_id]
    )
    departements = relationship(
        "StationMeteoDepartement", back_populates="station", passive_deletes=True
    )
    normales = relationship(
        "DjuNormale", back_populates="station", passive_deletes=True
    )
    mensuels = relationship(
        "DjuMensuel", back_populates="station", passive_deletes=True
    )

    @property
    def numero_poste_effectif(self) -> str:
        """Station whose actual degree-days apply: the fallback when replaced."""
        if self.est_remplacee and self.remplacee_par_id:
            return self.remplacee_par_id
        return self.numero_poste


class StationMeteoDepartement(Base):
    """A département served by a station (annexe III lists Montsouris for
    Paris and the Hauts-de-Seine, Orly for the Essonne and the
    Val-de-Marne)."""

    __tablename__ = "station_meteo_departement"
    __table_group__ = DiagramGroup.referentiel
    __table_args__ = {
        "comment": (
            "Départements desservis par chaque station Météo-France, d'après "
            "l'annexe III de l'arrêté OPERAT. Une station peut en desservir "
            "plusieurs (Paris-Montsouris pour 75 et 92, Orly pour 91 et 94)."
        )
    }

    station_meteo_id = Column(
        String(8),
        ForeignKey("station_meteo.numero_poste", ondelete="CASCADE"),
        primary_key=True,
        comment="Station Météo-France (station_meteo.numero_poste).",
    )
    departement = Column(
        String(3),
        primary_key=True,
        index=True,
        comment="Code du département desservi (01 à 95, 2A, 2B, 971 à 976).",
    )

    station = relationship("StationMeteo", back_populates="departements")
