"""convert sessions.ip from text to inet

Revision ID: 2026_10_29_1100
Revises: 2026_10_26_1917
Create Date: 2026-10-29 11:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "2026_10_29_1100"
down_revision: str | None = "2026_10_26_1917"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Reduce the stored values to a single IP address, then convert the column.

    The column used to hold the raw ``X-Forwarded-For`` header, so most rows
    are a whole proxy chain such as ``185.167.252.52, 162.158.13.132`` (the
    client, then Cloudflare), and a few are the ``unknown`` sentinel the
    application wrote when no address was available.

    The leftmost element of the chain is kept: that is the originating client,
    every entry after it being a proxy that appended itself. Rows whose first
    element is still not a valid address (``unknown`` and the like) are set to
    NULL — the column is already nullable, and a value that is not an address
    has no forensic use.

    Validity is tested by an actual cast rather than a regular expression:
    values like ``1.2.3.4.5`` pass a character-class pattern and would still
    break the ALTER. The cast runs inside a PL/pgSQL block catching the error,
    rather than through ``pg_input_is_valid``, which only exists from
    PostgreSQL 16 onwards.
    """
    op.execute(
        """
        DO $$
        DECLARE
            row_id uuid;
            value text;
            candidate text;
        BEGIN
            FOR row_id, value IN SELECT id, ip FROM sessions WHERE ip IS NOT NULL
            LOOP
                candidate := trim(split_part(value, ',', 1));
                BEGIN
                    PERFORM candidate::inet;
                    IF candidate <> value THEN
                        UPDATE sessions SET ip = candidate WHERE id = row_id;
                    END IF;
                EXCEPTION
                    WHEN others THEN
                        UPDATE sessions SET ip = NULL WHERE id = row_id;
                        RAISE NOTICE 'sessions.ip cleared on % (was %)', row_id, value;
                END;
            END LOOP;
        END $$;
        """
    )
    op.alter_column(
        "sessions",
        "ip",
        existing_type=sa.Text(),
        type_=postgresql.INET(),
        existing_nullable=True,
        postgresql_using="ip::inet",
    )


def downgrade() -> None:
    """Back to text. Always possible: every inet renders as a string."""
    op.alter_column(
        "sessions",
        "ip",
        existing_type=postgresql.INET(),
        type_=sa.Text(),
        existing_nullable=True,
        postgresql_using="host(ip)",
    )
