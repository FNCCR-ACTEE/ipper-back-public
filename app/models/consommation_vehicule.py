"""Vehicle consumption model - Wide table design.

Vehicle consumption model with all 4 energy types in a single row.

Design rationale:
- One row per (op_id, year) with 4 columns per energy type
- All fields NOT NULL DEFAULT 0 to ensure data availability for charts
- Single API call to create/update all energy types atomically
"""

import uuid

from sqlalchemy import (
    UUID,
    CheckConstraint,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    desc,
)
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup
from app.enums.unite_consommation import UniteConsommationEnum


class ConsommationVehicule(Base):
    """Vehicle consumption model - Wide table with all 4 energy types.

    Stores consumption data for all vehicle energy types in a single row.
    All fields have default values (0) to ensure data availability for charts.

    Structure: 1 row per (op_id, year) with 4 columns per energy type.
    Each energy has: valeur, unit, nombre_vehicules, kwh (calculated).

    Energy types:
    - essence (gasoline)
    - diesel
    - gaz (non-road gas - GNR)
    - electrique (electric)
    """

    __tablename__ = "consommation_vehicule"
    __table_group__ = DiagramGroup.energie
    __table_args__ = (
        UniqueConstraint(
            "op_id",
            "annee",
            name="uq_consommation_vehicule_op_annee",
        ),
        CheckConstraint(
            "annee >= 2021",
            name="ck_consommation_vehicule_annee_min",
        ),
        # Positive values
        CheckConstraint(
            "essence_valeur >= 0",
            name="ck_consommation_vehicule_essence_valeur_positive",
        ),
        CheckConstraint(
            "diesel_valeur >= 0",
            name="ck_consommation_vehicule_diesel_valeur_positive",
        ),
        CheckConstraint(
            "gaz_valeur >= 0",
            name="ck_consommation_vehicule_gaz_valeur_positive",
        ),
        CheckConstraint(
            "electrique_valeur >= 0",
            name="ck_consommation_vehicule_electrique_valeur_positive",
        ),
        # Positive vehicle counts
        CheckConstraint(
            "essence_nombre_vehicules >= 0",
            name="ck_consommation_vehicule_essence_nb_positive",
        ),
        CheckConstraint(
            "diesel_nombre_vehicules >= 0",
            name="ck_consommation_vehicule_diesel_nb_positive",
        ),
        CheckConstraint(
            "gaz_nombre_vehicules >= 0",
            name="ck_consommation_vehicule_gaz_nb_positive",
        ),
        CheckConstraint(
            "electrique_nombre_vehicules >= 0",
            name="ck_consommation_vehicule_electrique_nb_positive",
        ),
        # Electric consumption cannot be in litres
        CheckConstraint(
            "electrique_unit != 'litre'",
            name="ck_consommation_vehicule_electrique_pas_litre",
        ),
        Index(
            "ix_consommation_vehicule_op_id_annee",
            "op_id",
            "annee",
        ),
        Index("ix_consommation_vehicule_created_at", desc("created_at")),
        {
            "comment": (
                "Consommation annuelle de la flotte de véhicules d'un organisme "
                "public : une ligne par organisme et par année (≥ 2021), quatre "
                "groupes de colonnes par énergie (essence, diesel, gaz = gaz non "
                "routier, electrique), saisie par l'utilisateur. Les valeurs non "
                "saisies valent 0 ; les colonnes *_kwh sont calculées à "
                "l'enregistrement."
            )
        },
    )

    # Identification
    id: uuid.UUID = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de la ligne annuelle (UUID).",
    )
    op_id: str = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="SIREN de l'organisme public (organisme_public.id).",
    )
    annee: int = Column(
        Integer, nullable=False, comment="Année de la consommation (≥ 2021)."
    )

    # ===== ESSENCE =====
    essence_valeur: float = Column(
        Float,
        nullable=False,
        server_default="0",
        comment=(
            "Consommation annuelle des véhicules essence, dans l'unité de essence_unit."
        ),
    )
    essence_unit: UniteConsommationEnum = Column(
        String(10),
        nullable=False,
        server_default="litre",
        comment=(
            "Unité de essence_valeur. "
            f"Valeurs : {', '.join(e.value for e in UniteConsommationEnum)}."
        ),
    )
    essence_nombre_vehicules: int = Column(
        Integer,
        nullable=False,
        server_default="0",
        comment="Nombre de véhicules essence de la flotte.",
    )
    essence_kwh: float = Column(
        Float,
        nullable=False,
        server_default="0",
        comment=(
            "Calculé. essence_valeur convertie en kWh (facteur ADEME par litre, "
            "sans conversion si l'unité est kwh)."
        ),
    )

    # ===== DIESEL =====
    diesel_valeur: float = Column(
        Float,
        nullable=False,
        server_default="0",
        comment=(
            "Consommation annuelle des véhicules diesel, dans l'unité de diesel_unit."
        ),
    )
    diesel_unit: UniteConsommationEnum = Column(
        String(10),
        nullable=False,
        server_default="litre",
        comment=(
            "Unité de diesel_valeur. "
            f"Valeurs : {', '.join(e.value for e in UniteConsommationEnum)}."
        ),
    )
    diesel_nombre_vehicules: int = Column(
        Integer,
        nullable=False,
        server_default="0",
        comment="Nombre de véhicules diesel de la flotte.",
    )
    diesel_kwh: float = Column(
        Float,
        nullable=False,
        server_default="0",
        comment=(
            "Calculé. diesel_valeur convertie en kWh (facteur ADEME par litre, "
            "sans conversion si l'unité est kwh)."
        ),
    )

    # ===== GAZ NON-ROUTIER =====
    gaz_valeur: float = Column(
        Float,
        nullable=False,
        server_default="0",
        comment=(
            "Consommation annuelle des véhicules au gaz non routier (GNR), "
            "dans l'unité de gaz_unit."
        ),
    )
    gaz_unit: UniteConsommationEnum = Column(
        String(10),
        nullable=False,
        server_default="litre",
        comment=(
            "Unité de gaz_valeur. "
            f"Valeurs : {', '.join(e.value for e in UniteConsommationEnum)}."
        ),
    )
    gaz_nombre_vehicules: int = Column(
        Integer,
        nullable=False,
        server_default="0",
        comment="Nombre de véhicules au gaz non routier (GNR) de la flotte.",
    )
    gaz_kwh: float = Column(
        Float,
        nullable=False,
        server_default="0",
        comment=(
            "Calculé. gaz_valeur convertie en kWh (facteur ADEME par litre, "
            "sans conversion si l'unité est kwh)."
        ),
    )

    # ===== ÉLECTRIQUE =====
    electrique_valeur: float = Column(
        Float,
        nullable=False,
        server_default="0",
        comment=(
            "Consommation annuelle des véhicules électriques, dans l'unité de "
            "electrique_unit."
        ),
    )
    electrique_unit: UniteConsommationEnum = Column(
        String(10),
        nullable=False,
        server_default="kwh",
        comment=(
            "Unité de electrique_valeur (litre interdit). "
            f"Valeurs : {', '.join(e.value for e in UniteConsommationEnum)}."
        ),
    )
    electrique_nombre_vehicules: int = Column(
        Integer,
        nullable=False,
        server_default="0",
        comment="Nombre de véhicules électriques de la flotte.",
    )
    electrique_kwh: float = Column(
        Float,
        nullable=False,
        server_default="0",
        comment="Calculé. electrique_valeur en kWh (identique si saisi en kWh).",
    )

    # ===== TOTAL kWh (calculated) =====
    consommation_kwh_totale: float = Column(
        Float,
        nullable=False,
        server_default="0",
        comment="Calculé. Somme des quatre colonnes *_kwh, en kWh.",
    )

    # Relationship
    op = relationship("OrganismePublic", back_populates="consommations_vehicules")
