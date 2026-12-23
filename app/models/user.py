import uuid

from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.api_entreprise_statut import ApiEntrepriseStatutEnum
from app.enums.diagram_group import DiagramGroup
from app.models.user_role import UserRole


class User(Base):
    __tablename__ = "users"
    __table_group__ = DiagramGroup.utilisateur
    __table_args__ = {
        "comment": (
            "Comptes utilisateurs d'IPPER (agents d'organismes publics ou de "
            "structures privées), créés à la première connexion ProConnect. Les "
            "droits sur les organismes sont dans user_op_role. Données "
            "personnelles."
        )
    }
    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de l'utilisateur (UUID).",
    )
    nom = Column(
        Text,
        nullable=True,
        comment="Nom de famille, issu de ProConnect. Donnée personnelle.",
    )
    prenom = Column(
        Text,
        nullable=True,
        comment="Prénom, issu de ProConnect. Donnée personnelle.",
    )
    email = Column(
        String(100),
        nullable=False,
        unique=True,
        comment="Adresse électronique, unique par compte. Donnée personnelle.",
    )
    proconnect_siret = Column(
        Text,
        nullable=True,
        comment=(
            "SIRET de la structure de l'utilisateur, transmis par ProConnect ; "
            "ses 9 premiers chiffres donnent le SIREN de l'organisme."
        ),
    )
    # SIREN resolution snapshot, taken once at account creation (see
    # resolve_siren_entity_type). The nom is only filled from the external
    # API (private_entity / public_op_external): for a known_op,
    # organisme_public.nom is authoritative and the column stays NULL.
    api_entreprise_nom = Column(
        Text,
        nullable=True,
        comment=(
            "Nom de la structure (SIREN du SIRET) selon l'API Recherche "
            "Entreprises, relevé une fois à la création du compte ; NULL si "
            "l'organisme est déjà connu d'IPPER ou si la recherche a échoué."
        ),
    )
    api_entreprise_statut = Column(
        String(50),
        nullable=True,
        comment=(
            "Résultat de l'identification du SIREN à la création du compte : "
            "known_op (organisme connu d'IPPER), public_op_external (organisme "
            "public inconnu d'IPPER), private_entity (structure privée), "
            "not_found (SIREN introuvable) ; NULL si non déterminé. "
            f"Valeurs : {', '.join(e.value for e in ApiEntrepriseStatutEnum)}."
        ),
    )
    is_active = Column(
        Boolean,
        nullable=False,
        default=False,
        comment=(
            "Compte activé : FALSE à la création, TRUE une fois le compte validé "
            "(rôle choisi, demande d'accès acceptée ou activation manuelle)."
        ),
    )
    is_pending = Column(
        Boolean,
        nullable=False,
        default=True,
        comment=(
            "Compte en attente de validation : TRUE à la création, FALSE dès "
            "qu'un accès à un organisme est accordé ou que le compte est activé "
            "manuellement."
        ),
    )
    cgu_accepted_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment=(
            "Date d'acceptation des conditions générales d'utilisation ; "
            "NULL = non acceptées."
        ),
    )
    # Persistent login counter: unlike sessions, it is never purged.
    nombre_connexions = Column(
        Integer,
        nullable=False,
        server_default="0",
        comment=(
            "Calculé. Nombre total de connexions réussies depuis la création du "
            "compte (le renouvellement de session n'est pas compté)."
        ),
    )
    # Display preferences owned by the front (tutorials seen, panels hidden...):
    # a flat {key: bool} bag the backend stores and returns but never reads. A
    # preference the backend must act on becomes a real column instead.
    preferences = Column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
        comment=(
            "Préférences d'affichage de l'interface (tutoriels vus, panneaux "
            "masqués…), objet clé → booléen. Technique."
        ),
    )
    roles = relationship(
        UserRole,
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    session = relationship("SessionUser", back_populates="user", passive_deletes=True)
    favorite_ops = relationship(
        "UserOpFavorite",
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    filtered_views = relationship(
        "UserViewFilter",
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    demandes_acces = relationship(
        "DemandeAcces",
        foreign_keys="DemandeAcces.user_id",
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    mcp_keys = relationship(
        "UserMcpKey",
        foreign_keys="UserMcpKey.user_id",
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    mcp_authorizations = relationship(
        "UserMcpAuthorization",
        foreign_keys="UserMcpAuthorization.user_id",
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    consentements_collecte_granted = relationship(
        "ConsentementCollecte",
        foreign_keys="ConsentementCollecte.granted_by_id",
        back_populates="granted_by",
        passive_deletes=True,
    )
    consentements_collecte_revoked = relationship(
        "ConsentementCollecte",
        foreign_keys="ConsentementCollecte.revoked_by_id",
        back_populates="revoked_by",
        passive_deletes=True,
    )
    consentements_collecte_revoke_requested = relationship(
        "ConsentementCollecte",
        foreign_keys="ConsentementCollecte.revoke_requested_by_id",
        back_populates="revoke_requested_by",
        passive_deletes=True,
    )
