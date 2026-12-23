from geoalchemy2 import Geometry
from sqlalchemy import (
    ARRAY,
    DOUBLE_PRECISION,
    CheckConstraint,
    Column,
    ForeignKey,
    String,
    Text,
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import relationship

from app.constants.geo import SRID_WGS_84
from app.db.base import Base
from app.enums.diagram_group import DiagramGroup
from app.enums.organisme_public_source import OrganismePublicSourceEnum
from app.enums.type_op import TypeOpEnum


class OrganismePublicParent(Base):
    """Association model for organisme public hierarchy (many-to-many self-referential).

    This model represents the parent-child relationships between organismes publics,
    allowing for hierarchical organization structures.
    """

    __tablename__ = "organisme_public_parents"
    __table_args__ = {
        "extend_existing": True,
        "comment": (
            "Hiérarchie des organismes publics : une ligne par lien parent → "
            "enfant direct (par exemple une communauté de communes et l'une de "
            "ses communes). Un organisme peut avoir plusieurs parents. Le "
            "périmètre d'un organisme est l'ensemble de ses descendants."
        ),
    }
    __table_group__ = DiagramGroup.organisation

    child_id = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
        comment="SIREN de l'organisme enfant (organisme_public.id).",
    )
    parent_id = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
        comment="SIREN de l'organisme parent (organisme_public.id).",
    )


class OrganismePublic(Base):
    __tablename__ = "organisme_public"
    __table_args__ = (
        CheckConstraint(
            "bbox IS NULL OR cardinality(bbox) = 4",
            name="bbox_has_4_elements",
        ),
        {
            "extend_existing": True,
            "comment": (
                "Organismes publics (collectivités, EPCI, syndicats, services de "
                "l'État…) identifiés par leur SIREN. Chaque site, PDL et "
                "consommation est rattaché à un organisme ; la hiérarchie est "
                "dans organisme_public_parents."
            ),
        },
    )
    __table_group__ = DiagramGroup.organisation

    id = Column(
        String(9), primary_key=True, comment="SIREN de l'organisme public (9 chiffres)."
    )
    nom = Column(Text, nullable=False, comment="Nom (raison sociale) de l'organisme.")
    # Values of TypeOpEnum, validated in Python (no PostgreSQL enum type).
    type_op = Column(
        String(50),
        nullable=False,
        comment=(
            "Type d'organisme public. "
            f"Valeurs : {', '.join(e.value for e in TypeOpEnum)}."
        ),
    )
    # Business origin of the row (see OrganismePublicSourceEnum). NULL for
    # rows referenced by the data team (no backfill); open vocabulary, no
    # CHECK constraint, never client-writable.
    source = Column(
        String(32),
        nullable=True,
        comment=(
            "Origine de la ligne : demande_utilisateur (créée à l'acceptation "
            "d'une demande_creation_op) ; NULL pour les organismes chargés par "
            "l'équipe data. "
            f"Valeurs : {', '.join(e.value for e in OrganismePublicSourceEnum)}."
        ),
    )

    # Geographic footprint of the OP and its bounding box
    # as [min_longitude, min_latitude, max_longitude, max_latitude]. Populated
    # by the data team (not exposed nor editable through the API/UI); the
    # front uses the bbox to center the sites map on the OP.
    emprise = Column(
        Geometry("MULTIPOLYGON", srid=SRID_WGS_84),
        nullable=True,
        comment=(
            "Territoire de l'organisme (MULTIPOLYGON, WGS 84 / EPSG:4326), "
            "renseigné par l'équipe data."
        ),
    )
    bbox = Column(
        ARRAY(DOUBLE_PRECISION),
        nullable=True,
        comment=(
            "Rectangle englobant de l'emprise : [longitude min, latitude min, "
            "longitude max, latitude max]. Sert à centrer la carte des sites."
        ),
    )

    @hybrid_property
    def siren(self) -> str:
        """Alias for id - the SIREN is now stored in the id column."""
        return self.id

    pdls = relationship("PDL", back_populates="op", passive_deletes=True)
    user_roles = relationship(
        "UserRole", back_populates="organisme_public", passive_deletes=True
    )
    consommations_vehicules = relationship(
        "ConsommationVehicule",
        back_populates="op",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    consommations_eclairage_public = relationship(
        "ConsommationEclairagePublic",
        back_populates="op",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    # Hierarchy relationships
    parents = relationship(
        "OrganismePublic",
        secondary="organisme_public_parents",
        primaryjoin="OrganismePublic.id == organisme_public_parents.c.child_id",
        secondaryjoin="OrganismePublic.id == organisme_public_parents.c.parent_id",
        back_populates="children",
    )
    children = relationship(
        "OrganismePublic",
        secondary="organisme_public_parents",
        primaryjoin="OrganismePublic.id == organisme_public_parents.c.parent_id",
        secondaryjoin="OrganismePublic.id == organisme_public_parents.c.child_id",
        back_populates="parents",
    )

    user_favorites = relationship(
        "UserOpFavorite",
        back_populates="organisme_public",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    demandes_acces = relationship(
        "DemandeAcces",
        back_populates="organisme_public",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    consentements_collecte = relationship(
        "ConsentementCollecte",
        back_populates="organisme_public",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    partner_scopes = relationship(
        "PartnerScope",
        back_populates="organisme_public",
        passive_deletes=True,
    )
