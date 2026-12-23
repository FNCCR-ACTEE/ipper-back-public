"""is-2016 add verification on declaration_op_enfant

Revision ID: 2026_10_19_1535
Revises: 2026_10_14_1500
Create Date: 2026-10-19 15:35:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_10_19_1535"
down_revision: str | None = "2026_10_14_1500"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # CSM verification request carried by the declaration itself (IS-2016):
    # NULL = nothing to verify. Existing rows stay NULL (no retroactive request).
    op.add_column(
        "declaration_op_enfant",
        sa.Column("verification_status", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "declaration_op_enfant",
        sa.Column("verified_by_id", sa.UUID(), nullable=True),
    )
    op.add_column(
        "declaration_op_enfant",
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_foreign_key(
        op.f("declaration_op_enfant_verified_by_id_fkey"),
        "declaration_op_enfant",
        "users",
        ["verified_by_id"],
        ["id"],
        ondelete="SET NULL",
    )
    # Imports are repeatable: several pending declarations per OP are now
    # allowed. The "one pending Banatic declaration per OP" rule lives in the
    # service (declaration_op_enfant.create_declaration).
    op.drop_index(
        "uq_declaration_op_enfant_op_pending",
        table_name="declaration_op_enfant",
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    # Re-creating the partial unique index fails when an OP holds several
    # pending declarations (possible since imports became repeatable).
    # Deduplicate by hand first, keeping the latest pending row per OP:
    # declarations are legal proof and must never be deleted automatically.
    op.create_index(
        "uq_declaration_op_enfant_op_pending",
        "declaration_op_enfant",
        ["op_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.drop_constraint(
        op.f("declaration_op_enfant_verified_by_id_fkey"),
        "declaration_op_enfant",
        type_="foreignkey",
    )
    op.drop_column("declaration_op_enfant", "verified_at")
    op.drop_column("declaration_op_enfant", "verified_by_id")
    op.drop_column("declaration_op_enfant", "verification_status")
