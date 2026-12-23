from geoalchemy2 import Geometry
from sqlalchemy import Column, Integer, String, Text
from sqlalchemy.orm import relationship

from app.constants.geo import SRID_WGS_84
from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class Adresse(Base):
    __tablename__ = "adresse"
    __table_group__ = DiagramGroup.patrimoine
    __table_args__ = {
        "comment": (
            "Adresses de la Base Adresse Nationale (BAN) retenues comme adresse "
            "principale d'un site, d'un bâtiment ou d'une armoire d'éclairage."
        )
    }

    cle_interop_ban = Column(
        String(30),
        primary_key=True,
        comment="Clé d'interopérabilité BAN de l'adresse (identifiant national).",
    )
    numero = Column(Integer, nullable=True, comment="Numéro dans la voie.")
    rep = Column(
        Text,
        nullable=True,
        comment="Indice de répétition du numéro (bis, ter…).",
    )
    nom_voie = Column(Text, nullable=True, comment="Nom de la voie.")
    code_postal = Column(Text, nullable=False, comment="Code postal.")
    code_insee = Column(Text, nullable=False, comment="Code INSEE de la commune.")
    nom_commune = Column(Text, nullable=False, comment="Nom de la commune.")
    nom_ld = Column(Text, nullable=True, comment="Nom du lieu-dit.")
    position = Column(
        Geometry(geometry_type="POINT", srid=SRID_WGS_84),
        nullable=True,
        comment="Position de l'adresse (POINT, WGS 84 / EPSG:4326).",
    )

    batiments = relationship(
        "Batiment", back_populates="adresse_principale", passive_deletes=True
    )
    armoires = relationship(
        "ArmoireEclairage", back_populates="adresse_principale", passive_deletes=True
    )
    # Relation Many-to-Many avec Site
    sites = relationship(
        "Site",
        back_populates="adresse_principale",
        passive_deletes=True,
    )
