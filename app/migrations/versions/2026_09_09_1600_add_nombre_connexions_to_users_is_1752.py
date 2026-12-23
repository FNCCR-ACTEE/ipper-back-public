"""is-1752 add nombre_connexions to users

Add a persistent per-user login counter, incremented on every successful
login. The ``sessions`` table cannot serve as a login count: a login
invalidates the user's previous sessions and ``cleanup_expired_user_sessions``
deletes inactive ones older than 30 days.

Existing rows are backfilled from the sessions still present. That purge is
opportunistic — it only runs for the user who logs back in, and no periodic
job sweeps the table — so a large share of the history survives (on dev:
759 sessions across 213 users, up to 80 for a single user).

The backfilled value is a lower bound, not an exact history: active users
trigger their own purge and have already lost sessions older than 30 days.

Revision ID: 2026_09_09_1600
Revises: 2026_09_09_1000
Create Date: 2026-09-09 16:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_09_09_1600"
down_revision: str | None = "2026_09_09_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "nombre_connexions", sa.Integer(), server_default="0", nullable=False
        ),
    )
    # Users with no remaining session keep the server default of 0.
    op.execute(
        """
        UPDATE users u
        SET nombre_connexions = s.nb
        FROM (
            SELECT user_id, count(*) AS nb
            FROM sessions
            GROUP BY user_id
        ) s
        WHERE s.user_id = u.id
        """
    )


def downgrade() -> None:
    op.drop_column("users", "nombre_connexions")
