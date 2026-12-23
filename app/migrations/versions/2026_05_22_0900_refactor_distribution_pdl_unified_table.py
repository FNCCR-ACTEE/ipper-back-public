"""refactor distribution_pdl unified table

Replaces the legacy ``pdl_distribution_batiments`` table by a single
``distribution_pdl`` table that supports both modes (per-batiment and
per-site) through a nullable ``batiment_id`` column. ``site_id`` is always
populated. The composite FK ``(batiment_id, site_id) -> batiment(id, site_id)``
guarantees that a building belongs to its declared site.

The denormalized ``pdl.site_id`` column is dropped: every association now
flows through ``distribution_pdl``. Existing per-batiment rows are migrated
with ``site_id`` derived from ``batiment.site_id``. Legacy "minimal" PDLs
that only had ``pdl.site_id`` (no distribution row) are migrated to a single
``distribution_pdl`` row in **sites mode** at 100% on their original site,
preserving their site association under the canonical model.

Revision ID: 2026_05_22_0900
Revises: 2026_05_21_1252
Create Date: 2026-05-20 09:00:00+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_05_22_0900"
down_revision: str | None = "2026_05_21_1252"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Add the unique constraint on batiment(id, site_id). Required as a
    #    target for the composite FK from distribution_pdl.
    op.create_unique_constraint("uq_batiment_id_site_id", "batiment", ["id", "site_id"])

    # 2. Create the unified distribution_pdl table.
    op.create_table(
        "distribution_pdl",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("pdl_id", sa.UUID(), nullable=False),
        sa.Column("site_id", sa.UUID(), nullable=False),
        sa.Column("batiment_id", sa.UUID(), nullable=True),
        sa.Column("percentage", sa.Float(), nullable=False),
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
        sa.CheckConstraint(
            "percentage BETWEEN 0 AND 100",
            name=op.f("ck_distribution_pdl_0_100"),
        ),
        sa.ForeignKeyConstraint(
            ["batiment_id", "site_id"],
            ["batiment.id", "batiment.site_id"],
            name="distribution_pdl_batiment_site_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["pdl_id"],
            ["pdl.id"],
            name=op.f("distribution_pdl_pdl_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["site_id"],
            ["site.id"],
            name=op.f("distribution_pdl_site_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("distribution_pdl_pkey")),
    )
    op.create_index(
        op.f("ix_distribution_pdl_batiment_id"),
        "distribution_pdl",
        ["batiment_id"],
        unique=False,
    )
    op.create_index(
        "ix_distribution_pdl_pdl_batiment_unique",
        "distribution_pdl",
        ["pdl_id", "batiment_id"],
        unique=True,
        postgresql_where="batiment_id IS NOT NULL",
    )
    op.create_index(
        op.f("ix_distribution_pdl_pdl_id"),
        "distribution_pdl",
        ["pdl_id"],
        unique=False,
    )
    op.create_index(
        "ix_distribution_pdl_pdl_site_unique",
        "distribution_pdl",
        ["pdl_id", "site_id"],
        unique=True,
        postgresql_where="batiment_id IS NULL",
    )
    op.create_index(
        op.f("ix_distribution_pdl_site_id"),
        "distribution_pdl",
        ["site_id"],
        unique=False,
    )

    # 3. Backfill existing per-batiment rows with site_id derived from the
    #    batiment's parent site. A fresh UUID is synthesized for each row.
    op.execute(
        """
        INSERT INTO distribution_pdl (id, pdl_id, site_id, batiment_id, percentage,
                                      created_at, updated_at)
        SELECT gen_random_uuid(), pdb.pdl_id, b.site_id, pdb.batiment_id,
               pdb.percentage, pdb.created_at, pdb.updated_at
        FROM pdl_distribution_batiments pdb
        JOIN batiment b ON b.id = pdb.batiment_id
        """
    )

    # 4. Drop the old per-batiment-only table.
    op.drop_index(
        op.f("ix_pdl_distribution_batiments_batiment_id"),
        table_name="pdl_distribution_batiments",
    )
    op.drop_index(
        op.f("ix_pdl_distribution_batiments_pdl_id"),
        table_name="pdl_distribution_batiments",
    )
    op.drop_table("pdl_distribution_batiments")

    # 5. Backfill orphan PDLs (those that only had pdl.site_id, with no
    #    distribution row) as a single sites-mode row at 100% on their
    #    original site. Preserves the site association under the new model.
    #    The NOT EXISTS guard skips PDLs that already have batiments-mode rows
    #    inserted in step 3 (legacy hybrid case): the more precise rows win.
    op.execute(
        """
        INSERT INTO distribution_pdl (id, pdl_id, site_id, batiment_id, percentage,
                                      created_at, updated_at)
        SELECT gen_random_uuid(), p.id, p.site_id, NULL, 100,
               p.created_at, p.updated_at
        FROM pdl p
        WHERE p.site_id IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM distribution_pdl pd WHERE pd.pdl_id = p.id
          )
        """
    )

    # 6. Drop the denormalized pdl.site_id FK. Every association now flows
    #    through distribution_pdl.
    op.drop_index(op.f("ix_pdl_site_id"), table_name="pdl")
    op.drop_constraint(op.f("pdl_site_id_fkey"), "pdl", type_="foreignkey")
    op.drop_column("pdl", "site_id")


def downgrade() -> None:
    # Restore pdl.site_id (nullable, no backfill — best-effort downgrade).
    op.add_column(
        "pdl", sa.Column("site_id", sa.UUID(), autoincrement=False, nullable=True)
    )
    op.create_foreign_key(
        op.f("pdl_site_id_fkey"),
        "pdl",
        "site",
        ["site_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(op.f("ix_pdl_site_id"), "pdl", ["site_id"], unique=False)

    # Recreate the old per-batiment-only table.
    op.create_table(
        "pdl_distribution_batiments",
        sa.Column("pdl_id", sa.UUID(), autoincrement=False, nullable=False),
        sa.Column("batiment_id", sa.UUID(), autoincrement=False, nullable=False),
        sa.Column("percentage", sa.Float(), autoincrement=False, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            autoincrement=False,
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            autoincrement=False,
            nullable=False,
        ),
        sa.CheckConstraint(
            "percentage BETWEEN 0 AND 100",
            name=op.f("ck_pdl_distribution_batiments_0_100"),
        ),
        sa.ForeignKeyConstraint(
            ["batiment_id"],
            ["batiment.id"],
            name=op.f("pdl_distribution_batiments_batiment_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["pdl_id"],
            ["pdl.id"],
            name=op.f("pdl_distribution_batiments_pdl_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "pdl_id", "batiment_id", name=op.f("pdl_distribution_batiments_pkey")
        ),
    )
    op.create_index(
        op.f("ix_pdl_distribution_batiments_pdl_id"),
        "pdl_distribution_batiments",
        ["pdl_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_pdl_distribution_batiments_batiment_id"),
        "pdl_distribution_batiments",
        ["batiment_id"],
        unique=False,
    )

    # Best-effort backfill of legacy table.
    op.execute(
        """
        INSERT INTO pdl_distribution_batiments (pdl_id, batiment_id, percentage,
                                                created_at, updated_at)
        SELECT pdl_id, batiment_id, percentage, created_at, updated_at
        FROM distribution_pdl
        WHERE batiment_id IS NOT NULL
        """
    )

    op.drop_index(op.f("ix_distribution_pdl_site_id"), table_name="distribution_pdl")
    op.drop_index(
        "ix_distribution_pdl_pdl_site_unique",
        table_name="distribution_pdl",
        postgresql_where="batiment_id IS NULL",
    )
    op.drop_index(op.f("ix_distribution_pdl_pdl_id"), table_name="distribution_pdl")
    op.drop_index(
        "ix_distribution_pdl_pdl_batiment_unique",
        table_name="distribution_pdl",
        postgresql_where="batiment_id IS NOT NULL",
    )
    op.drop_index(
        op.f("ix_distribution_pdl_batiment_id"), table_name="distribution_pdl"
    )
    op.drop_table("distribution_pdl")

    op.drop_constraint("uq_batiment_id_site_id", "batiment", type_="unique")
