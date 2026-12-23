import uuid

from sqlalchemy import Column, DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.declaration_op_enfant_source import DeclarationOpEnfantSourceEnum
from app.enums.declaration_op_enfant_status import DeclarationOpEnfantStatusEnum
from app.enums.declaration_op_enfant_verification_status import (
    DeclarationOpEnfantVerificationStatusEnum,
)
from app.enums.diagram_group import DiagramGroup


class DeclarationOpEnfant(Base):
    """Honor declaration of a change to an OP's direct children (perimeter).

    During the ProConnect connection flow, a manager of an organisme public may
    declare a set of child OPs that differs from the one currently stored in
    ``organisme_public_parents``. The declaration captures, as legal proof, WHO
    declared it, WHEN, for WHICH OP, plus the current and target children lists.

    There is no team review (IS-1625): whatever the ``source`` (Banatic
    confirmation or ``import_utilisateur``, IS-1923), ``enfants_cibles`` has
    already replaced the perimeter stored in ``organisme_public_parents`` at
    declaration time. The row is created ``accepted`` with
    ``processed_by_id`` / ``processed_at`` set to the declarant and the
    declaration time, which record who replaced the perimeter and when.
    Declarations are repeatable (IS-2016 dropped the former partial unique
    index). ``status = pending`` only remains on the Banatic rows recorded
    before IS-1625, which were never applied; ``refused`` is never set.

    IS-2016 / IS-1625: every declaration made by an OP member in their flow is
    also the "demande de vérification" for the CSM: ``verification_status`` is
    ``a_verifier`` (then ``verifie`` once ``verified_by_id`` / ``verified_at``
    are set by a global admin, without touching the perimeter). It is NULL
    only on the rows recorded before the verification queue existed, which
    stay out of it.

    IS-2005: when ``source`` is ``import_ipper_hors_plateforme``, the file was
    received outside the platform and imported by an IPPER global admin on
    behalf of the OP: ``declared_by_id`` / ``processed_by_id`` are the admin,
    the row is ``verifie`` by that same admin at once (``verified_by_id`` /
    ``verified_at``) so it shows up in the back-office queue with nothing left
    to check, and the row also records who sent the file (``expediteur``, free text), a
    free ``commentaire``, the ``fichier_nom`` and the ``controle_fichier``
    result (counts, ignored lines with their motif, duplicates). These four
    columns are NULL for the other sources.
    """

    __tablename__ = "declaration_op_enfant"
    __table_group__ = DiagramGroup.organisation
    __table_args__ = {
        "comment": (
            "Déclarations sur l'honneur du périmètre d'un organisme public (ses "
            "organismes enfants directs), faites par un de ses gestionnaires ou "
            "importées par l'équipe IPPER. La liste déclarée remplace aussitôt "
            "le périmètre dans organisme_public_parents ; la ligne en garde la "
            "preuve (qui, quand, avant / après) et sert de demande de "
            "vérification à l'équipe IPPER."
        )
    }

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de la déclaration (UUID).",
    )
    op_id = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="SIREN de l'organisme dont le périmètre est déclaré (organisme_public).",
    )
    enfants_actuels = Column(
        JSONB,
        nullable=False,
        comment="Liste des enfants directs avant la déclaration (JSON).",
    )
    enfants_cibles = Column(
        JSONB,
        nullable=False,
        comment="Liste des enfants directs déclarés, appliquée au périmètre (JSON).",
    )
    status = Column(
        String(20),
        nullable=False,
        default=DeclarationOpEnfantStatusEnum.accepted,
        comment=(
            "Statut de traitement : accepted pour toute déclaration actuelle ; "
            "pending ne subsiste que sur d'anciennes déclarations Banatic jamais "
            "appliquées ; refused n'est pas utilisé. "
            f"Valeurs : {', '.join(e.value for e in DeclarationOpEnfantStatusEnum)}."
        ),
    )
    # Origin of ``enfants_cibles`` (see DeclarationOpEnfantSourceEnum): open
    # vocabulary stored as a plain VARCHAR, like ``organisme_public.source``.
    # Whatever the source, the list replaced the OP perimeter at declaration
    # time and the row was created ``accepted`` (IS-1923, IS-1625).
    source = Column(
        String(32),
        nullable=False,
        default=DeclarationOpEnfantSourceEnum.banatic,
        server_default=DeclarationOpEnfantSourceEnum.banatic.value,
        comment=(
            "Origine de la liste déclarée : banatic (confirmation de la liste "
            "Banatic), import_utilisateur (fichier importé par l'organisme), "
            "import_ipper_hors_plateforme (fichier reçu hors plateforme, importé "
            "par l'équipe IPPER). "
            f"Valeurs : {', '.join(e.value for e in DeclarationOpEnfantSourceEnum)}."
        ),
    )
    declared_by_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="Utilisateur qui a fait la déclaration (users.id).",
    )
    declared_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        comment="Date et heure de la déclaration.",
    )
    processed_by_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        comment=(
            "Utilisateur qui a appliqué la déclaration au périmètre (le "
            "déclarant lui-même pour les déclarations actuelles) (users.id)."
        ),
    )
    processed_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date et heure d'application de la déclaration au périmètre.",
    )
    # CSM verification request (see DeclarationOpEnfantVerificationStatusEnum):
    # NULL = row recorded before the verification queue existed, out of it.
    # Open vocabulary stored as a plain VARCHAR.
    verification_status = Column(
        String(32),
        nullable=True,
        comment=(
            "Vérification par l'équipe IPPER : a_verifier puis verifie ; NULL "
            "pour les déclarations antérieures à la file de vérification. "
            "Valeurs : "
            f"{', '.join(e.value for e in DeclarationOpEnfantVerificationStatusEnum)}."
        ),
    )
    verified_by_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        comment="Administrateur IPPER qui a vérifié la déclaration (users.id).",
    )
    verified_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date et heure de la vérification.",
    )
    # Off-platform import by the IPPER team (IS-2005), NULL otherwise.
    expediteur = Column(
        Text,
        nullable=True,
        comment=(
            "Expéditeur du fichier reçu hors plateforme (texte libre) ; "
            "renseigné seulement pour import_ipper_hors_plateforme."
        ),
    )
    commentaire = Column(
        Text,
        nullable=True,
        comment=(
            "Commentaire libre de l'équipe IPPER ; renseigné seulement pour "
            "import_ipper_hors_plateforme."
        ),
    )
    fichier_nom = Column(
        Text,
        nullable=True,
        comment=(
            "Nom du fichier importé ; renseigné seulement pour "
            "import_ipper_hors_plateforme."
        ),
    )
    # Result of the IS-1922 file check: {nb_lignes_retenues, nb_lignes_ignorees,
    # lignes_ignorees: [{valeur, motif}], doublons}. The retained SIRENs are
    # ``enfants_cibles``.
    controle_fichier = Column(
        JSONB,
        nullable=True,
        comment=(
            "Résultat du contrôle du fichier importé (JSON) : lignes retenues, "
            "lignes ignorées avec leur motif, doublons. Renseigné seulement pour "
            "import_ipper_hors_plateforme."
        ),
    )

    organisme_public = relationship("OrganismePublic")
    declared_by = relationship("User", foreign_keys=[declared_by_id])
    processed_by_user = relationship("User", foreign_keys=[processed_by_id])
    verified_by = relationship("User", foreign_keys=[verified_by_id])
