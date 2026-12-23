"""add mcp_oauth_kv (Postgres store of the MCP OAuth proxy state) #IS-2141

Revision ID: 2026_11_16_1000
Revises: 2026_11_09_1000
Create Date: 2026-11-16 10:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "2026_11_16_1000"
down_revision: str | None = "2026_11_12_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "mcp_oauth_kv",
        sa.Column(
            "collection",
            sa.String(length=128),
            nullable=False,
            comment="Collection FastMCP (clients, transactions, jetons...)",
        ),
        sa.Column(
            "key",
            sa.String(length=512),
            nullable=False,
            comment="Clé de l'entrée dans la collection",
        ),
        sa.Column(
            "value",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            comment="Valeur chiffrée (Fernet) telle que fournie par le proxy OAuth",
        ),
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="Expiration de l'entrée, NULL si permanente",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("collection", "key", name="mcp_oauth_kv_pkey"),
    )
    op.create_index("ix_mcp_oauth_kv_expires_at", "mcp_oauth_kv", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_mcp_oauth_kv_expires_at", table_name="mcp_oauth_kv")
    op.drop_table("mcp_oauth_kv")
