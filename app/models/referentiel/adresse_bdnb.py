"""Addresses of the national building database (BDNB).

Holds a copy of the BDNB ``adresse`` table, pre-normalized and projected to
WGS 84. It is a **source** table: the sync job replaces it as a whole (shadow
schema, then an atomic swap), and the app never serves it directly — the
address suggestions read ``referentiel_adresse``, which the BAN × BDNB merge
fills.

Coordinates live in two ``double precision`` columns instead of a PostGIS
point: the merge compares them numerically against the BAN rows, and nothing
queries this table spatially, so it carries no GiST index.
"""

from sqlalchemy import Column, Float, Integer, String, Text

from app.db.base import ReferentielBase
from app.enums.diagram_group import DiagramGroup


class ReferentielAdresseBdnb(ReferentielBase):
    """One BDNB address, identified by its interoperability key."""

    __tablename__ = "referentiel_adresse_bdnb"
    __table_group__ = DiagramGroup.referentiel
    __table_args__ = {
        "comment": (
            "Copie de la table adresse de la Base de Données Nationale des "
            "Bâtiments (BDNB), normalisée et projetée en WGS 84. Sert de "
            "source à la fusion BAN × BDNB qui remplit referentiel_adresse : "
            "rechargée en bloc à chaque millésime BDNB, jamais lue directement "
            "par l'application."
        )
    }

    cle_interop_ban = Column(
        String(30),
        primary_key=True,
        comment=(
            "Clé d'interopérabilité de l'adresse dans la BDNB "
            "(cle_interop_adr du fichier source)."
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
    nom_voie = Column(
        Text,
        comment=(
            "Nom de la voie, précédé du type de voie (type_voie) quand la "
            "BDNB en fournit un."
        ),
    )
    code_postal = Column(
        Text,
        nullable=False,
        comment=(
            "Code postal, à défaut le code INSEE de la commune quand la BDNB "
            "ne fournit pas de code postal."
        ),
    )
    code_insee = Column(Text, nullable=False, comment="Code INSEE de la commune.")
    nom_commune = Column(Text, nullable=False, comment="Nom de la commune.")
    nom_ld = Column(
        Text,
        comment=(
            "Nom du lieu-dit ; la BDNB n'en fournit pas, ses lignes portent donc "
            "la chaîne vide, comme dans referentiel_adresse."
        ),
    )
    lon = Column(
        Float,
        comment=(
            "Longitude de l'adresse (WGS 84 / EPSG:4326, degrés décimaux) ; "
            "NULL quand la BDNB n'a pas de coordonnée exploitable."
        ),
    )
    lat = Column(
        Float,
        comment=(
            "Latitude de l'adresse (WGS 84 / EPSG:4326, degrés décimaux) ; "
            "NULL quand la BDNB n'a pas de coordonnée exploitable."
        ),
    )

    def __repr__(self) -> str:
        return f"<ReferentielAdresseBdnb(cle_interop_ban={self.cle_interop_ban})>"
