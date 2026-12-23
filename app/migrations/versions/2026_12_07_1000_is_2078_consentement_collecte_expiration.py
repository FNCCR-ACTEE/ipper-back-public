"""expired status and expiry reminder stamp on consentement_collecte #IS-2078

Revision ID: 2026_12_07_1000
Revises: 2026_12_04_1000
Create Date: 2026-12-07 10:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_12_07_1000"
down_revision: str | None = "2026_12_04_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CONSTRAINT = "ck_consentement_collecte_status"


def upgrade() -> None:
    op.add_column(
        "consentement_collecte",
        sa.Column(
            "expiry_reminder_sent_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="Envoi du rappel avant échéance (jamais renvoyé une fois posé)",
        ),
    )
    op.drop_constraint(CONSTRAINT, "consentement_collecte", type_="check")
    op.create_check_constraint(
        CONSTRAINT,
        "consentement_collecte",
        "status IN ('active', 'revoked', 'expired')",
    )


def downgrade() -> None:
    # An expired consent has no equivalent in the former model: it is kept
    # as history under the closest status.
    op.execute(
        "UPDATE consentement_collecte SET status = 'revoked' WHERE status = 'expired'"
    )
    op.drop_constraint(CONSTRAINT, "consentement_collecte", type_="check")
    op.create_check_constraint(
        CONSTRAINT,
        "consentement_collecte",
        "status IN ('active', 'revoked')",
    )
    op.drop_column("consentement_collecte", "expiry_reminder_sent_at")
