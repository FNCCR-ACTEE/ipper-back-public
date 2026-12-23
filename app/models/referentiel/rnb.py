"""Buildings of the national building registry (RNB).

Holds a copy of the RNB rows the app reads, with no FK, no trigger and no audit
column. The external ``data_diff`` applier writes it, and the sample dataset of
a non-production environment is loaded by
``python -m app.cli.referentiel_sample refresh --from-fixtures
--load-into-app``.

``rnb_id`` is an **unbounded** ``varchar``: the reference dataset constrains
neither its length nor its content, while the app-side ``batiment_rnb.rnb_id``
keeps its own ``String(15)``.
"""

from geoalchemy2 import Geometry
from sqlalchemy import Column, Index, Integer, String
from sqlalchemy.dialects.postgresql import ARRAY, TEXT

from app.constants.geo import SRID_WGS_84
from app.db.base import ReferentielBase
from app.enums.diagram_group import DiagramGroup


class ReferentielRnb(ReferentielBase):
    """One building of the RNB, with its footprint and its BAN addresses."""

    __tablename__ = "referentiel_rnb"
    __table_group__ = DiagramGroup.referentiel
    __table_args__ = (
        # No column type declares this index, so the model does and the
        # migration creates it explicitly. ``include_object``
        # (app/db/alembic_filters.py) keeps the *GiST* indexes of geometry
        # tables out of autogenerate but compares this GIN one, so a missing or
        # renamed GIN index is reported by ``alembic check``.
        Index(
            "idx_referentiel_rnb_cle_interop_ban",
            "cle_interop_ban",
            postgresql_using="gin",
        ),
        {
            "comment": (
                "Copie du Référentiel National des Bâtiments (RNB), données "
                "nationales chargées hors de l'application et mises à jour par "
                "l'équipe data. Distincte des bâtiments du patrimoine (batiment), "
                "qui s'y rattachent par batiment_rnb.rnb_id, sans clé étrangère."
            )
        },
    )

    rnb_id = Column(
        String(),
        primary_key=True,
        comment="Identifiant RNB du bâtiment (ID-RNB).",
    )
    # GeoAlchemy2 declares the GiST indexes itself, already canonical
    # (``idx_referentiel_rnb_emprise``, ``idx_referentiel_rnb_position``).
    emprise = Column(
        Geometry(geometry_type="MULTIPOLYGON", srid=SRID_WGS_84),
        comment=(
            "Emprise géographique du bâtiment selon le RNB (MULTIPOLYGON, "
            "WGS 84 / EPSG:4326) ; NULL si le RNB n'en fournit pas."
        ),
    )
    position = Column(
        Geometry(geometry_type="POINT", srid=SRID_WGS_84),
        nullable=False,
        comment=(
            "Point représentatif du bâtiment selon le RNB (POINT, WGS 84 / EPSG:4326)."
        ),
    )
    # One building can be linked to several BAN addresses.
    cle_interop_ban = Column(
        ARRAY(TEXT),
        nullable=False,
        comment=(
            "Clés d'interopérabilité BAN des adresses du bâtiment "
            "(referentiel_adresse.cle_interop_ban, sans clé étrangère) ; un "
            "bâtiment peut avoir plusieurs adresses."
        ),
    )
    # The column name states no unit: this comment is what documents it, and
    # ``alembic check`` compares comments.
    hauteur = Column(Integer, comment="Hauteur du bâtiment, en centimètres.")

    def __repr__(self) -> str:
        return f"<ReferentielRnb(rnb_id={self.rnb_id})>"
