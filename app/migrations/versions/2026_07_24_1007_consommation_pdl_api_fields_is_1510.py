"""add API-retrieved consumption fields and arbitration to consommation_pdl #is-1510

Adds dedicated columns for API-retrieved values (consommation_api,
api_provider, api_updated_at, api_nature), the user-selected source
(source_retenue), the arbitration reason (motif + motif_precision) and
the denormalized author/date of the last manual entry (saisie_*) and of
the source selection (selection_*) on consommation_pdl, so list views
never need to read the audit log.

The manual column consommation becomes nullable so a row can be 100%
API, and a row with no value at all represents a month awaiting API
data ("en attente Enedis"). Its check constraint is adjusted
accordingly and new coherence checks are added. cout is already
nullable since 2026_07_23_1000 (IS-1565) and is not touched here.

Existing rows are untouched (new columns stay NULL, manual values
remain).

WARNING: the downgrade is destructive — rows holding no manual value
(consommation IS NULL) are deleted before restoring the NOT NULL
constraint.

Revision ID: 2026_07_24_1007
Revises: 2026_07_23_1000
Create Date: 2026-07-24 10:07:10.898508+02:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_07_24_1007"
down_revision: str | None = "2026_07_23_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "consommation_pdl", sa.Column("consommation_api", sa.Float(), nullable=True)
    )
    op.add_column(
        "consommation_pdl",
        sa.Column("api_provider", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "consommation_pdl",
        sa.Column("api_updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "consommation_pdl", sa.Column("api_nature", sa.String(length=1), nullable=True)
    )
    op.add_column(
        "consommation_pdl",
        sa.Column("source_retenue", sa.String(length=8), nullable=True),
    )
    op.add_column(
        "consommation_pdl", sa.Column("motif", sa.String(length=32), nullable=True)
    )
    op.add_column(
        "consommation_pdl", sa.Column("motif_precision", sa.Text(), nullable=True)
    )
    op.add_column(
        "consommation_pdl", sa.Column("saisie_user_id", sa.UUID(), nullable=True)
    )
    op.add_column(
        "consommation_pdl", sa.Column("saisie_user_name", sa.Text(), nullable=True)
    )
    op.add_column(
        "consommation_pdl",
        sa.Column("saisie_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "consommation_pdl", sa.Column("selection_user_id", sa.UUID(), nullable=True)
    )
    op.add_column(
        "consommation_pdl", sa.Column("selection_user_name", sa.Text(), nullable=True)
    )
    op.add_column(
        "consommation_pdl",
        sa.Column("selection_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.alter_column(
        "consommation_pdl",
        "consommation",
        existing_type=sa.DOUBLE_PRECISION(precision=53),
        nullable=True,
    )

    op.create_foreign_key(
        op.f("consommation_pdl_saisie_user_id_fkey"),
        "consommation_pdl",
        "users",
        ["saisie_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        op.f("consommation_pdl_selection_user_id_fkey"),
        "consommation_pdl",
        "users",
        ["selection_user_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # Relax the strict positivity check to tolerate a NULL manual value
    # (cout was already relaxed by 2026_07_23_1000)
    op.drop_constraint(
        op.f("ck_consommation_pdl_consommation_positive"),
        "consommation_pdl",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_consommation_pdl_consommation_positive"),
        "consommation_pdl",
        "consommation IS NULL OR consommation > 0",
    )

    # No au_moins_une_valeur constraint: a value-less row is a valid
    # "en attente" (pending API data) month
    op.create_check_constraint(
        op.f("ck_consommation_pdl_consommation_api_positive"),
        "consommation_pdl",
        "consommation_api IS NULL OR consommation_api > 0",
    )
    op.create_check_constraint(
        op.f("ck_consommation_pdl_api_coherence"),
        "consommation_pdl",
        "consommation_api IS NULL"
        " OR (api_provider IS NOT NULL AND api_updated_at IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_consommation_pdl_source_retenue_valide"),
        "consommation_pdl",
        "source_retenue IS NULL OR source_retenue IN ('manuelle', 'api')",
    )
    op.create_check_constraint(
        op.f("ck_consommation_pdl_source_retenue_coherente"),
        "consommation_pdl",
        "source_retenue IS NULL"
        " OR (source_retenue = 'manuelle' AND consommation IS NOT NULL)"
        " OR (source_retenue = 'api' AND consommation_api IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_consommation_pdl_motif_valide"),
        "consommation_pdl",
        "motif IS NULL OR motif IN"
        " ('erreur_compteur', 'saisie_manuelle_selectionnee', 'autre')",
    )
    op.create_check_constraint(
        op.f("ck_consommation_pdl_motif_coherent"),
        "consommation_pdl",
        "motif IS NULL OR source_retenue IS NOT NULL",
    )
    op.create_check_constraint(
        op.f("ck_consommation_pdl_motif_precision_coherente"),
        "consommation_pdl",
        "motif_precision IS NULL OR motif = 'autre'",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_consommation_pdl_motif_precision_coherente"),
        "consommation_pdl",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_consommation_pdl_motif_coherent"),
        "consommation_pdl",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_consommation_pdl_motif_valide"),
        "consommation_pdl",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_consommation_pdl_source_retenue_coherente"),
        "consommation_pdl",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_consommation_pdl_source_retenue_valide"),
        "consommation_pdl",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_consommation_pdl_api_coherence"), "consommation_pdl", type_="check"
    )
    op.drop_constraint(
        op.f("ck_consommation_pdl_consommation_api_positive"),
        "consommation_pdl",
        type_="check",
    )

    # Destructive: API-only and pending rows cannot satisfy the restored
    # NOT NULL column
    op.execute("DELETE FROM consommation_pdl WHERE consommation IS NULL")

    op.alter_column(
        "consommation_pdl",
        "consommation",
        existing_type=sa.DOUBLE_PRECISION(precision=53),
        nullable=False,
    )

    op.drop_constraint(
        op.f("ck_consommation_pdl_consommation_positive"),
        "consommation_pdl",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_consommation_pdl_consommation_positive"),
        "consommation_pdl",
        "consommation > 0",
    )

    op.drop_constraint(
        op.f("consommation_pdl_selection_user_id_fkey"),
        "consommation_pdl",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("consommation_pdl_saisie_user_id_fkey"),
        "consommation_pdl",
        type_="foreignkey",
    )

    op.drop_column("consommation_pdl", "selection_at")
    op.drop_column("consommation_pdl", "selection_user_name")
    op.drop_column("consommation_pdl", "selection_user_id")
    op.drop_column("consommation_pdl", "saisie_at")
    op.drop_column("consommation_pdl", "saisie_user_name")
    op.drop_column("consommation_pdl", "saisie_user_id")
    op.drop_column("consommation_pdl", "motif_precision")
    op.drop_column("consommation_pdl", "motif")
    op.drop_column("consommation_pdl", "source_retenue")
    op.drop_column("consommation_pdl", "api_nature")
    op.drop_column("consommation_pdl", "api_updated_at")
    op.drop_column("consommation_pdl", "api_provider")
    op.drop_column("consommation_pdl", "consommation_api")
