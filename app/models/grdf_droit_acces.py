import uuid

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup
from app.enums.grdf_droit_acces_etat import ETATS_NON_TERMINAUX
from app.enums.grdf_statut_controle_preuve import GrdfStatutControlePreuveEnum


def _sql_in(values) -> str:
    return ", ".join(f"'{value}'" for value in sorted(v.value for v in values))


class GrdfDroitAcces(Base):
    """GRDF ADICT access right declared on one gas PDL (PCE) under a consent.

    One row per declaration attempt. ``etat`` mirrors GRDF's
    ``etat_droit_acces`` and is ``NULL`` when the declaration did not go
    through (conflict, unknown PCE, missing postal code...): the reason is
    then kept in ``last_code_statut`` / ``last_message``. Its values are those
    of ``GrdfDroitAccesEtatEnum``, validated in Python only (no CHECK). At
    most one non-terminal right per PDL (partial unique index).
    """

    __tablename__ = "grdf_droit_acces"
    __table_group__ = DiagramGroup.energie

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de la déclaration de droit d'accès (UUID).",
    )
    pdl_id = Column(
        UUID(as_uuid=True),
        ForeignKey("pdl.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="PDL gaz naturel (PCE) concerné (pdl.id).",
    )
    consentement_id = Column(
        UUID(as_uuid=True),
        ForeignKey("consentement_collecte.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment=(
            "Consentement de collecte GRDF de l'organisme sous lequel le droit "
            "est déclaré (consentement_collecte.id)."
        ),
    )
    id_droit_acces = Column(
        String(36),
        nullable=True,
        index=True,
        comment="Identifiant du droit chez GRDF (NULL si la déclaration a échoué)",
    )
    etat = Column(
        String(16),
        nullable=True,
        comment="Etat GRDF du droit (NULL si la déclaration n'a pas abouti)",
    )
    role_tiers = Column(
        String(32),
        nullable=True,
        comment=(
            "Rôle d'IPPER déclaré à GRDF : AUTORISE_CONTRAT_FOURNITURE "
            "(l'organisme détient le contrat de fourniture, IPPER est le tiers "
            "qu'il autorise)."
        ),
    )
    code_postal = Column(
        String(5), nullable=True, comment="Code postal du PCE envoyé à GRDF"
    )
    statut_controle_preuve = Column(
        String(32),
        nullable=True,
        comment=(
            "Statut du contrôle par GRDF de la preuve du consentement. NULL si "
            "GRDF n'a demandé aucune preuve. "
            f"Valeurs : {', '.join(e.value for e in GrdfStatutControlePreuveEnum)}."
        ),
    )
    date_limite_transmission_preuve = Column(
        Date,
        nullable=True,
        comment="Date limite fixée par GRDF pour transmettre la preuve demandée.",
    )
    preuve_transmise_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment=(
            "Date et heure d'envoi de la preuve du consentement à GRDF. NULL si "
            "aucune preuve n'a été envoyée."
        ),
    )
    preuve_alertes = Column(
        JSONB,
        nullable=True,
        comment=(
            "Alertes de preuve déjà envoyées au CSM pour le contrôle en cours "
            "(motif -> horodatage) ; vidé quand le contrôle se referme"
        ),
    )
    date_debut = Column(
        Date,
        nullable=True,
        comment=(
            "Date de début de validité du droit d'accès (valeur demandée à la "
            "déclaration, puis celle renvoyée par GRDF)."
        ),
    )
    date_fin = Column(
        Date,
        nullable=True,
        comment=(
            "Date de fin de validité du droit d'accès (fin du consentement à la "
            "déclaration, puis valeur renvoyée par GRDF)."
        ),
    )
    date_debut_perimetre_conso = Column(
        Date,
        nullable=True,
        comment="Début de la période de consommations accessible avec ce droit.",
    )
    date_fin_perimetre_conso = Column(
        Date,
        nullable=True,
        comment="Fin de la période de consommations accessible avec ce droit.",
    )
    a_perimetre_contractuelles = Column(
        Boolean,
        nullable=True,
        comment=(
            "Vrai si le droit couvre les données contractuelles du PCE (CAR, "
            "profil, option tarifaire…). NULL si inconnu."
        ),
    )
    a_perimetre_techniques = Column(
        Boolean,
        nullable=True,
        comment=(
            "Vrai si le droit couvre les données techniques du PCE (compteur, "
            "fréquence de relève…). NULL si inconnu."
        ),
    )
    a_perimetre_informatives = Column(
        Boolean,
        nullable=True,
        comment=(
            "Vrai si le droit couvre les consommations informatives (données "
            "journalières des compteurs relevés mensuellement). NULL si inconnu."
        ),
    )
    a_perimetre_publiees = Column(
        Boolean,
        nullable=True,
        comment=(
            "Vrai si le droit couvre les consommations publiées (d'un relevé "
            "au suivant). NULL si inconnu."
        ),
    )
    last_code_statut = Column(
        String(10), nullable=True, comment="Dernier code de traitement GRDF"
    )
    last_message = Column(
        Text, nullable=True, comment="Dernier message de traitement GRDF"
    )
    source_revocation = Column(
        String(64),
        nullable=True,
        comment=(
            "Origine de la révocation du droit, telle que fournie par GRDF "
            "(« Tiers » quand IPPER l'a révoqué). NULL si non révoqué."
        ),
    )
    source_obsolescence = Column(
        String(64),
        nullable=True,
        comment=(
            "Motif du passage du droit à l'état obsolete, fourni par GRDF ou posé "
            "par IPPER (droit inconnu de GRDF, droit échu). NULL sinon."
        ),
    )
    source_refus = Column(
        String(64),
        nullable=True,
        comment="Motif du refus du droit par le titulaire, fourni par GRDF.",
    )
    declared_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date et heure de la déclaration du droit à GRDF.",
    )
    synced_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date et heure de la dernière synchronisation du droit avec GRDF.",
    )

    pdl = relationship("PDL", back_populates="grdf_droits")
    consentement = relationship("ConsentementCollecte")

    __table_args__ = (
        Index(
            "uq_grdf_droit_acces_pdl_non_terminal",
            "pdl_id",
            unique=True,
            postgresql_where=text(f"etat IN ({_sql_in(ETATS_NON_TERMINAUX)})"),
        ),
        {
            "comment": (
                "Droit d'accès GRDF (ADICT) déclaré par IPPER sur un PCE (PDL gaz "
                "naturel) sous le consentement de collecte de l'organisme : il "
                "permet de récupérer les données et consommations du compteur "
                "auprès de GRDF. Une ligne par tentative de déclaration ; au plus "
                "un droit vivant (a_valider, active, a_reverifier) par PDL."
            )
        },
    )
