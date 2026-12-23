"""add user_mcp_authorization and audit_mcp_call.oauth_client_id #IS-2069

Revision ID: 2026_11_04_1500
Revises: 2026_11_02_1200
Create Date: 2026-11-04 15:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "2026_11_04_1500"
down_revision: str | None = "2026_11_02_1200"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_mcp_authorization",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("client_id", sa.Text(), nullable=False),
        sa.Column("client_name", sa.Text(), nullable=True),
        sa.Column("scopes", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("revoked_by_user_id", sa.UUID(), nullable=True),
        sa.Column("last_authorized_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reauthorized_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.ForeignKeyConstraint(
            ["revoked_by_user_id"],
            ["users.id"],
            name=op.f("user_mcp_authorization_revoked_by_user_id_fkey"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("user_mcp_authorization_user_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("user_mcp_authorization_pkey")),
        sa.UniqueConstraint(
            "user_id",
            "client_id",
            name="user_mcp_authorization_user_id_client_id_key",
        ),
    )
    op.create_index(
        op.f("ix_user_mcp_authorization_client_id"),
        "user_mcp_authorization",
        ["client_id"],
        unique=False,
    )
    op.add_column(
        "audit_mcp_call",
        sa.Column(
            "oauth_client_id",
            sa.Text(),
            nullable=True,
            comment=(
                "Client OAuth (assistant) utilisé pour l'appel, "
                "cf. user_mcp_authorization"
            ),
        ),
    )
    op.create_index(
        op.f("ix_audit_mcp_call_oauth_client_id"),
        "audit_mcp_call",
        ["oauth_client_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_audit_mcp_call_oauth_client_id"), table_name="audit_mcp_call"
    )
    op.drop_column("audit_mcp_call", "oauth_client_id")
    op.drop_index(
        op.f("ix_user_mcp_authorization_client_id"),
        table_name="user_mcp_authorization",
    )
    op.drop_table("user_mcp_authorization")
