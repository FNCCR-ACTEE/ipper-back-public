"""feat(consentement): unify consent table and add GRDF provider

Renames `consentement_collecte_enedis` to `consentement_collecte` and adds a
`provider` column (enedis | grdf) so the same table serves both Enedis and
GRDF data-collection consents. The uniqueness invariant becomes "one active
consent per (op_id, provider)" instead of "one active consent per op_id".

Existing rows are backfilled with provider='enedis'.

Downgrade is destructive for GRDF rows: any consent row with provider='grdf'
is deleted before the column is dropped (this is unavoidable since the prior
schema had no place to store the provider distinction). Run `pg_dump
consentement_collecte` before downgrading in any environment where GRDF
consents may exist.

Revision ID: 2026_05_12_1451
Revises: 2026_04_28_1002
Create Date: 2026-05-12 14:51:27+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_05_12_1451"
down_revision: str | None = "2026_04_28_1002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Rename the table itself (metadata-only).
    op.rename_table("consentement_collecte_enedis", "consentement_collecte")

    # 2. Rename PK + 4 FK + CHECK constraints.
    op.execute(
        "ALTER TABLE consentement_collecte "
        "RENAME CONSTRAINT consentement_collecte_enedis_pkey "
        "TO consentement_collecte_pkey"
    )
    op.execute(
        "ALTER TABLE consentement_collecte "
        "RENAME CONSTRAINT consentement_collecte_enedis_op_id_fkey "
        "TO consentement_collecte_op_id_fkey"
    )
    op.execute(
        "ALTER TABLE consentement_collecte "
        "RENAME CONSTRAINT consentement_collecte_enedis_granted_by_id_fkey "
        "TO consentement_collecte_granted_by_id_fkey"
    )
    op.execute(
        "ALTER TABLE consentement_collecte "
        "RENAME CONSTRAINT consentement_collecte_enedis_revoked_by_id_fkey "
        "TO consentement_collecte_revoked_by_id_fkey"
    )
    op.execute(
        "ALTER TABLE consentement_collecte "
        "RENAME CONSTRAINT consentement_collecte_enedis_revoke_requested_by_id_fkey "
        "TO consentement_collecte_revoke_requested_by_id_fkey"
    )
    op.execute(
        "ALTER TABLE consentement_collecte "
        "RENAME CONSTRAINT ck_consentement_collecte_enedis_status "
        "TO ck_consentement_collecte_status"
    )

    # 3. Rename the 3 FK b-tree indexes.
    op.execute(
        "ALTER INDEX ix_consentement_collecte_enedis_op_id "
        "RENAME TO ix_consentement_collecte_op_id"
    )
    op.execute(
        "ALTER INDEX ix_consentement_collecte_enedis_granted_by_id "
        "RENAME TO ix_consentement_collecte_granted_by_id"
    )
    op.execute(
        "ALTER INDEX ix_consentement_collecte_enedis_revoke_requested_by_id "
        "RENAME TO ix_consentement_collecte_revoke_requested_by_id"
    )

    # 4. Drop the old partial unique index scoped to (op_id) only.
    op.drop_index(
        "uq_consentement_collecte_enedis_op_active",
        table_name="consentement_collecte",
        postgresql_where=sa.text("status = 'active'"),
    )

    # 5. Add provider column nullable (no table rewrite), backfill, then NOT NULL.
    op.add_column(
        "consentement_collecte",
        sa.Column("provider", sa.String(length=16), nullable=True),
    )
    op.execute(
        "UPDATE consentement_collecte SET provider = 'enedis' WHERE provider IS NULL"
    )
    # Safety net: abort the transaction if any row escaped backfill.
    op.execute(
        "DO $$ BEGIN "
        "IF EXISTS (SELECT 1 FROM consentement_collecte WHERE provider IS NULL) "
        "THEN RAISE EXCEPTION 'consentement_collecte backfill incomplete'; "
        "END IF; END $$;"
    )
    op.alter_column("consentement_collecte", "provider", nullable=False)

    # 6. New per-provider partial unique index + helper index for filtering.
    op.create_index(
        "uq_consentement_collecte_op_provider_active",
        "consentement_collecte",
        ["op_id", "provider"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index(
        op.f("ix_consentement_collecte_provider"),
        "consentement_collecte",
        ["provider"],
        unique=False,
    )


def downgrade() -> None:
    # Destructive: GRDF rows cannot survive a downgrade.
    op.execute("DELETE FROM consentement_collecte WHERE provider = 'grdf'")

    op.drop_index(
        op.f("ix_consentement_collecte_provider"),
        table_name="consentement_collecte",
    )
    op.drop_index(
        "uq_consentement_collecte_op_provider_active",
        table_name="consentement_collecte",
        postgresql_where=sa.text("status = 'active'"),
    )
    op.drop_column("consentement_collecte", "provider")

    op.create_index(
        "uq_consentement_collecte_enedis_op_active",
        "consentement_collecte",
        ["op_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    op.execute(
        "ALTER INDEX ix_consentement_collecte_revoke_requested_by_id "
        "RENAME TO ix_consentement_collecte_enedis_revoke_requested_by_id"
    )
    op.execute(
        "ALTER INDEX ix_consentement_collecte_granted_by_id "
        "RENAME TO ix_consentement_collecte_enedis_granted_by_id"
    )
    op.execute(
        "ALTER INDEX ix_consentement_collecte_op_id "
        "RENAME TO ix_consentement_collecte_enedis_op_id"
    )

    op.execute(
        "ALTER TABLE consentement_collecte "
        "RENAME CONSTRAINT ck_consentement_collecte_status "
        "TO ck_consentement_collecte_enedis_status"
    )
    op.execute(
        "ALTER TABLE consentement_collecte "
        "RENAME CONSTRAINT consentement_collecte_revoke_requested_by_id_fkey "
        "TO consentement_collecte_enedis_revoke_requested_by_id_fkey"
    )
    op.execute(
        "ALTER TABLE consentement_collecte "
        "RENAME CONSTRAINT consentement_collecte_revoked_by_id_fkey "
        "TO consentement_collecte_enedis_revoked_by_id_fkey"
    )
    op.execute(
        "ALTER TABLE consentement_collecte "
        "RENAME CONSTRAINT consentement_collecte_granted_by_id_fkey "
        "TO consentement_collecte_enedis_granted_by_id_fkey"
    )
    op.execute(
        "ALTER TABLE consentement_collecte "
        "RENAME CONSTRAINT consentement_collecte_op_id_fkey "
        "TO consentement_collecte_enedis_op_id_fkey"
    )
    op.execute(
        "ALTER TABLE consentement_collecte "
        "RENAME CONSTRAINT consentement_collecte_pkey "
        "TO consentement_collecte_enedis_pkey"
    )

    op.rename_table("consentement_collecte", "consentement_collecte_enedis")
