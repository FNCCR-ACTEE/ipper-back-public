"""Addresses of the national address database (BAN).

Holds a copy of the BAN rows the app reads, and that the external ``data_diff``
applier writes. This is **not** the app-owned ``adresse`` cache
(``app/models/adresse.py``): that one holds the few addresses the sites and
buildings point at, carries audit columns and has its own foreign keys. This
table holds the whole reference dataset, and the address suggestions are
computed from it.

``position`` is nullable: some BAN entries carry no coordinate.
"""

from geoalchemy2 import Geometry
from sqlalchemy import Column, Integer, String, Text

from app.constants.geo import SRID_WGS_84
from app.db.base import ReferentielBase
from app.enums.diagram_group import DiagramGroup


class ReferentielAdresse(ReferentielBase):
    """One address of the BAN, identified by its interoperability key."""

    __tablename__ = "referentiel_adresse"
    __table_group__ = DiagramGroup.referentiel
    __table_args__ = {
        "comment": (
            "Copie complète de la Base Adresse Nationale (BAN), données "
            "nationales chargées hors de l'application et mises à jour par "
            "l'équipe data ; sert aux suggestions d'adresse. À ne pas confondre "
            "avec la table adresse, qui ne contient que les adresses retenues "
            "pour un site, un bâtiment ou une armoire d'éclairage."
        )
    }

    cle_interop_ban = Column(
        String(30),
        primary_key=True,
        comment=(
            "Clé d'interopérabilité BAN de l'adresse (code INSEE, code de voie, "
            "numéro et suffixe)."
        ),
    )
    numero = Column(
        Integer,
        comment="Numéro dans la voie ; NULL pour une adresse sans numéro.",
    )
    rep = Column(
        Text,
        comment="Indice de répétition du numéro (bis, ter, a, b…) ; NULL sinon.",
    )
    nom_voie = Column(Text, comment="Nom de la voie.")
    code_postal = Column(Text, nullable=False, comment="Code postal.")
    code_insee = Column(Text, nullable=False, comment="Code INSEE de la commune.")
    nom_commune = Column(Text, nullable=False, comment="Nom de la commune.")
    nom_ld = Column(Text, comment="Nom du lieu-dit ; NULL si aucun.")
    # GeoAlchemy2 declares the GiST index itself, already canonical
    # (``idx_referentiel_adresse_position``).
    position = Column(
        Geometry(geometry_type="POINT", srid=SRID_WGS_84),
        comment=(
            "Position de l'adresse (POINT, WGS 84 / EPSG:4326) ; NULL quand la "
            "BAN n'en fournit pas."
        ),
    )

    def __repr__(self) -> str:
        return f"<ReferentielAdresse(cle_interop_ban={self.cle_interop_ban})>"
