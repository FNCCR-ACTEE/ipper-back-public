"""ConsommationPDL model for network PDLs.

Tracks energy consumption data for PDLs connected to a network
(electricity, natural gas, RCU/RFU). Not applicable to off-network PDLs.
"""

from datetime import datetime
import uuid

from sqlalchemy import (
    UUID,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.consommation_motif import ConsommationMotifEnum
from app.enums.diagram_group import DiagramGroup
from app.enums.periodicite_consommation import PeriodiciteConsommationEnum


class ConsommationPDL(Base):
    """Monthly energy consumption entry for network PDLs.

    Records energy consumption data for a given year and month, with
    consumption amount and cost. Only applicable to PDLs with energy_class
    in (electricite, gaz_naturel, rcu_rfu). A PDL can only have one
    consumption entry per (annee, mois): that single row merges the
    manually entered value and the API-retrieved value.

    Source priority rule: when both values are present, the manual value
    (consommation) takes precedence over the API value (consommation_api)
    in KPIs and aggregates, unless the user explicitly selected a source
    via source_retenue ('manuelle' or 'api').

    A row always holds at least one value (consommation or
    consommation_api, check constraint au_moins_une_valeur): months without
    data are never stored, the front-end derives the missing months of its
    36-month window from the rows actually present. Zero is a legitimate
    value (unoccupied building, no consumption on the month).

    Note for API write jobs (T4): if consommation_api is cleared, both
    api_* fields and source_retenue must be reset to NULL, otherwise the
    DB check constraints will reject the row.

    Attributes:
        id: Unique identifier (UUID)
        pdl_id: Reference to the parent PDL
        annee: Year of the consumption month (>= 2020)
        mois: Month of the consumption (1-12)
        consommation: Manually entered consumption, in the PDL's unit (kWh,
            or m3 for network gas; >= 0, nullable)
        cout: Manually entered cost in euros (>= 0, nullable)
        consommation_api: API-retrieved consumption in kWh (>= 0, nullable)
        api_provider: Source provider (ConsentementProviderEnum values)
        api_updated_at: Timestamp of the last API retrieval
        api_nature: Measure nature ('B' = réel, 'E' = estimé)
        source_retenue: User-selected source ('manuelle' | 'api', NULL = none)
        motif: Reason for the source selection (ConsommationMotifEnum values)
        motif_precision: Free-text detail, only when motif = 'autre'
        saisie_user_id: User who last entered/corrected the manual value
        saisie_user_name: Denormalized name of that user (survives deletion)
        saisie_at: Timestamp of the last manual entry/correction
        selection_user_id: User who selected the retained source
        selection_user_name: Denormalized name of that user (survives deletion)
        selection_at: Timestamp of the source selection
        periodicite: PeriodiciteConsommationEnum, 'mensuelle' (default) or
            'annuelle' for an imported yearly total stored on mois = 1
        created_at: Record creation timestamp
        updated_at: Record last update timestamp
    """

    __tablename__ = "consommation_pdl"
    __table_group__ = DiagramGroup.energie
    __table_args__ = (
        CheckConstraint(
            "consommation IS NULL OR consommation >= 0",
            name="consommation_positive",
        ),
        CheckConstraint(
            "cout IS NULL OR cout >= 0",
            name="cout_positif",
        ),
        CheckConstraint(
            "annee >= 2020",
            name="annee_min",
        ),
        CheckConstraint(
            "mois BETWEEN 1 AND 12",
            name="mois_valide",
        ),
        CheckConstraint(
            "consommation_api IS NULL OR consommation_api >= 0",
            name="consommation_api_positive",
        ),
        CheckConstraint(
            "consommation IS NOT NULL OR consommation_api IS NOT NULL",
            name="au_moins_une_valeur",
        ),
        CheckConstraint(
            "consommation_api IS NULL"
            " OR (api_provider IS NOT NULL AND api_updated_at IS NOT NULL)",
            name="api_coherence",
        ),
        CheckConstraint(
            "source_retenue IS NULL OR source_retenue IN ('manuelle', 'api')",
            name="source_retenue_valide",
        ),
        CheckConstraint(
            "source_retenue IS NULL"
            " OR (source_retenue = 'manuelle' AND consommation IS NOT NULL)"
            " OR (source_retenue = 'api' AND consommation_api IS NOT NULL)",
            name="source_retenue_coherente",
        ),
        CheckConstraint(
            "motif IS NULL OR motif IN"
            " ('erreur_compteur', 'compteur_defaillant', 'compteur_remplace',"
            " 'ecart_releve_physique', 'incoherence_historique',"
            " 'saisie_manuelle_selectionnee', 'telereleve_selectionne', 'autre')",
            name="motif_valide",
        ),
        CheckConstraint(
            "motif IS NULL OR source_retenue IS NOT NULL",
            name="motif_coherent",
        ),
        CheckConstraint(
            "motif_precision IS NULL OR motif = 'autre'",
            name="motif_precision_coherente",
        ),
        CheckConstraint(
            "periodicite IN ('mensuelle', 'annuelle')",
            name="periodicite_valide",
        ),
        CheckConstraint(
            "periodicite = 'mensuelle' OR mois = 1",
            name="periodicite_annuelle_sur_janvier",
        ),
        UniqueConstraint(
            "pdl_id",
            "annee",
            "mois",
            name="uq_consommation_pdl_pdl_id_annee_mois",
        ),
        {
            "comment": (
                "Consommation mensuelle d'un PDL réseau (électricité, gaz naturel, "
                "réseau de chaleur ou de froid) : une ligne par PDL et par mois, "
                "qui réunit la valeur saisie (consommation) et la valeur récupérée "
                "auprès d'Enedis ou GRDF (consommation_api). Valeur à retenir : "
                "celle de source_retenue si renseignée, sinon la saisie, sinon "
                "l'API. Un mois sans donnée n'a pas de ligne. Les totaux annuels "
                "OPERAT sont stockés sur mois = 1 avec periodicite = annuelle."
            )
        },
    )

    id: uuid.UUID = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de la ligne de consommation (UUID).",
    )
    pdl_id: uuid.UUID = Column(
        UUID(as_uuid=True),
        ForeignKey("pdl.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="PDL concerné (pdl.id).",
    )
    annee: int = Column(
        Integer, nullable=False, comment="Année de la consommation (≥ 2020)."
    )
    mois: int = Column(
        Integer,
        nullable=False,
        comment=(
            "Mois de la consommation (1 à 12). Vaut 1 pour un total annuel "
            "(periodicite = annuelle) : ne pas le lire comme janvier."
        ),
    )
    # Manual entry (kWh / euros)
    consommation: float | None = Column(
        Float,
        nullable=True,
        comment=(
            "Consommation saisie ou importée (dont les totaux OPERAT), dans "
            "l'unité du PDL (pdl.unit : kWh, ou m³ pour un PDL gaz naturel en "
            "m³). NULL si seule la valeur API existe."
        ),
    )
    cout: float | None = Column(
        Float,
        nullable=True,
        comment="Coût du mois saisi par l'utilisateur, en euros. NULL si non saisi.",
    )
    # API-retrieved value (kWh) and its traceability
    consommation_api: float | None = Column(
        Float,
        nullable=True,
        comment=(
            "Consommation récupérée automatiquement auprès du distributeur "
            "(api_provider), en kWh (kWh PCS bruts pour GRDF). NULL si aucune "
            "donnée API."
        ),
    )
    api_provider: str | None = Column(
        String(16),
        nullable=True,
        comment=(
            "Distributeur ayant fourni consommation_api. "
            f"Valeurs : {', '.join(e.value for e in ConsentementProviderEnum)}."
        ),
    )
    api_updated_at: datetime | None = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date et heure de la dernière récupération de consommation_api.",
    )
    api_nature: str | None = Column(
        String(1),
        nullable=True,
        comment="Nature de consommation_api : B = mesurée, E = estimée.",
    )
    # User-selected source when both values are present ('manuelle' | 'api')
    source_retenue: str | None = Column(
        String(8),
        nullable=True,
        comment=(
            "Source choisie par l'utilisateur quand la saisie et l'API sont "
            "toutes deux présentes : manuelle (consommation) ou api "
            "(consommation_api). NULL si aucun choix : la saisie prime alors."
        ),
    )
    # Reason for the source selection (ConsommationMotifEnum values);
    # motif_precision carries the free-text detail when motif = 'autre'
    motif: str | None = Column(
        String(32),
        nullable=True,
        comment=(
            "Motif du choix de source_retenue, obligatoire quand une source est "
            "choisie. "
            f"Valeurs : {', '.join(e.value for e in ConsommationMotifEnum)}."
        ),
    )
    motif_precision: str | None = Column(
        Text,
        nullable=True,
        comment="Précision libre du motif, renseignée seulement si motif = autre.",
    )
    # Denormalized author/date of the last manual entry or correction,
    # so list views never need to read the audit log
    saisie_user_id: uuid.UUID | None = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        comment=(
            "Utilisateur ayant saisi ou corrigé en dernier la consommation "
            "(users.id). NULL sans saisie ou si l'utilisateur a été supprimé."
        ),
    )
    saisie_user_name: str | None = Column(
        Text,
        nullable=True,
        comment=(
            "Nom de l'auteur de la dernière saisie, recopié pour survivre à la "
            "suppression de l'utilisateur. Technique."
        ),
    )
    saisie_at: datetime | None = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date et heure de la dernière saisie ou correction de consommation.",
    )
    # Denormalized author/date of the source selection (conflict arbitration)
    selection_user_id: uuid.UUID | None = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        comment=(
            "Utilisateur ayant choisi source_retenue (users.id). NULL sans choix "
            "ou si l'utilisateur a été supprimé."
        ),
    )
    selection_user_name: str | None = Column(
        Text,
        nullable=True,
        comment=(
            "Nom de l'auteur du choix de source, recopié pour survivre à la "
            "suppression de l'utilisateur. Technique."
        ),
    )
    selection_at: datetime | None = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date et heure du choix de source_retenue.",
    )
    # Period covered by the row (PeriodiciteConsommationEnum): a yearly
    # total is stored on mois = 1 and must never be read as January
    periodicite: str = Column(
        String(10),
        nullable=False,
        server_default="mensuelle",
        comment=(
            "Période couverte par la ligne : mensuelle (le mois indiqué) ou "
            "annuelle (total de l'année importé d'OPERAT, stocké sur mois = 1). "
            f"Valeurs : {', '.join(e.value for e in PeriodiciteConsommationEnum)}."
        ),
    )

    # Relationships
    pdl = relationship("PDL", back_populates="consommations_pdl")
