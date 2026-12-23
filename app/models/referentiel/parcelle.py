"""Cadastral parcels.

Holds a copy of the cadastral parcel rows the app reads, and that the external
``data_diff`` applier writes. ``site_parcelle`` keeps the cadastral reference as
a plain string and declares no foreign key to this table, so that the dataset
can be replaced as a whole.

``emprise`` is nullable: a parcel without a known outline still exists in the
cadastre and keeps its row.
"""

from geoalchemy2 import Geometry
from sqlalchemy import Column, String

from app.constants.geo import SRID_WGS_84
from app.db.base import ReferentielBase
from app.enums.diagram_group import DiagramGroup


class ReferentielParcelle(ReferentielBase):
    """One cadastral parcel, identified by its cadastral reference."""

    __tablename__ = "referentiel_parcelle"
    __table_group__ = DiagramGroup.referentiel
    __table_args__ = {
        "comment": (
            "Copie des parcelles du cadastre, données nationales chargées hors "
            "de l'application et mises à jour par l'équipe data. Les parcelles "
            "d'un site (site_parcelle) y renvoient par leur référence "
            "cadastrale, sans clé étrangère."
        )
    }

    reference_cadastrale = Column(
        String(255),
        primary_key=True,
        comment="Référence cadastrale de la parcelle (identifiant cadastral).",
    )
    # GeoAlchemy2 declares the GiST index itself, already canonical
    # (``idx_referentiel_parcelle_emprise``).
    emprise = Column(
        Geometry(geometry_type="MULTIPOLYGON", srid=SRID_WGS_84),
        comment=(
            "Contour de la parcelle (MULTIPOLYGON, WGS 84 / EPSG:4326) ; NULL "
            "si le contour n'est pas connu."
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<ReferentielParcelle(reference_cadastrale={self.reference_cadastrale})>"
        )
