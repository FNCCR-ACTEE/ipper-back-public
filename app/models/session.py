from datetime import UTC, datetime
import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import INET, UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class SessionUser(Base):
    __tablename__ = "sessions"
    __table_group__ = DiagramGroup.utilisateur
    __table_args__ = {
        "comment": (
            "Sessions de connexion des utilisateurs : une ligne par connexion "
            "réussie, avec l'appareil et le navigateur utilisés. Une nouvelle "
            "connexion ferme les sessions précédentes de l'utilisateur. Contient "
            "des jetons : ne pas exporter."
        )
    }

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de la session (UUID).",
    )
    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="Utilisateur connecté (users.id).",
    )

    app_token = Column(
        Text,
        nullable=False,
        comment=(
            "Jeton d'accès à l'API IPPER émis pour la session. Technique, "
            "sensible : ne pas exporter."
        ),
    )
    proconnect_id_token = Column(
        Text,
        nullable=True,
        comment=(
            "Jeton d'identité ProConnect de la session ; NULL pour une connexion "
            "par lien magique. Technique, sensible : ne pas exporter."
        ),
    )
    # Indexed: period range scans of the partner usage statistics
    issued_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        index=True,
        comment="Date et heure de la connexion (ouverture de la session).",
    )
    expires_at = Column(
        DateTime(timezone=True),
        nullable=False,
        comment="Date d'expiration du jeton d'accès courant.",
    )

    # Refresh token fields (added for 12h session support)
    refresh_token_hash = Column(
        Text,
        nullable=True,
        index=True,
        comment=(
            "Empreinte du jeton de renouvellement de la session. Technique, "
            "sensible : ne pas exporter."
        ),
    )
    refresh_expires_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment=(
            "Date d'expiration du jeton de renouvellement, c'est-à-dire fin "
            "maximale de la session."
        ),
    )
    proconnect_refresh_token = Column(
        Text,
        nullable=True,
        comment=(
            "Jeton de renouvellement ProConnect ; NULL pour une connexion par "
            "lien magique. Technique, sensible : ne pas exporter."
        ),
    )

    # INET: the database itself rejects anything that is not an IP address
    ip = Column(
        INET,
        nullable=True,
        comment="Adresse IP du client à la connexion. Donnée personnelle.",
    )
    user_agent = Column(
        Text,
        nullable=True,
        comment="En-tête User-Agent brut du navigateur. Donnée personnelle.",
    )
    device = Column(
        String,
        comment=("Type d'appareil déduit du User-Agent : Mobile, Tablet, PC ou Other."),
    )
    os = Column(
        String,
        comment="Système d'exploitation et version, déduits du User-Agent.",
    )
    browser = Column(
        String,
        comment="Navigateur et version, déduits du User-Agent.",
    )
    is_active = Column(
        Boolean,
        default=True,
        comment=(
            "TRUE = session ouverte ; FALSE = session fermée (déconnexion ou "
            "nouvelle connexion de l'utilisateur)."
        ),
    )

    user = relationship("User", back_populates="session")
