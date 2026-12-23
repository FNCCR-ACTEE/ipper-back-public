"""add holder, period and proof trace columns to consentement_collecte #IS-2135

Revision ID: 2026_11_12_1000
Revises: 2026_11_09_1000
Create Date: 2026-11-12 10:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "2026_11_12_1000"
down_revision: str | None = "2026_11_09_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_COLUMNS: tuple[tuple[str, sa.types.TypeEngine, str], ...] = (
    (
        "titulaire_raison_sociale",
        sa.String(length=255),
        "Raison sociale du titulaire du contrat (déclarée au distributeur)",
    ),
    (
        "titulaire_courriel",
        sa.String(length=255),
        "Courriel du titulaire, informé par le distributeur de chaque droit d'accès",
    ),
    (
        "titulaire_telephone",
        sa.String(length=20),
        "Téléphone mobile du titulaire (optionnel)",
    ),
    ("date_debut", sa.Date(), "Début de validité du consentement"),
    ("date_fin", sa.Date(), "Fin de validité du consentement"),
    (
        "granted_ip",
        postgresql.INET(),
        "Adresse IP de l'utilisateur au moment du consentement (preuve)",
    ),
    (
        "granted_user_agent",
        sa.Text(),
        "User-agent du navigateur au moment du consentement (preuve)",
    ),
    (
        "texte_consentement_version",
        sa.String(length=16),
        "Version du texte de consentement accepté",
    ),
)


def upgrade() -> None:
    for name, type_, comment in _COLUMNS:
        op.add_column(
            "consentement_collecte",
            sa.Column(name, type_, nullable=True, comment=comment),
        )


def downgrade() -> None:
    for name, _, _ in reversed(_COLUMNS):
        op.drop_column("consentement_collecte", name)
