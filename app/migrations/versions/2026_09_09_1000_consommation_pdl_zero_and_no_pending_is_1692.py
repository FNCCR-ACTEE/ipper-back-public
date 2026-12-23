"""consommation_pdl: allow zero values, drop pending rows

- Zero is a legitimate consumption/cost (unoccupied building): the
  ``> 0`` check constraints on consommation, cout and consommation_api
  become ``>= 0``.
- Months without any value are no longer stored ("en attente" status
  removed): residual value-less rows are deleted and a check constraint
  guarantees every row holds a manual or an API value. The front-end derives
  the missing months of its display window from the rows present.

Revision ID: 2026_09_09_1000
Revises: 2026_09_02_1625
Create Date: 2026-09-09 10:00:00.000000+02:00

"""

from collections.abc import Sequence

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "2026_09_09_1000"
down_revision: str | None = "2026_09_02_1625"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_POSITIVE_CHECKS = (
    ("ck_consommation_pdl_consommation_positive", "consommation"),
    ("ck_consommation_pdl_cout_positif", "cout"),
    ("ck_consommation_pdl_consommation_api_positive", "consommation_api"),
)


def upgrade() -> None:
    op.execute(
        """
        DO $$
        DECLARE deleted_count integer;
        BEGIN
            DELETE FROM consommation_pdl
            WHERE consommation IS NULL AND consommation_api IS NULL;
            GET DIAGNOSTICS deleted_count = ROW_COUNT;
            RAISE NOTICE 'consommation_pdl: % value-less row(s) deleted', deleted_count;
        END $$;
        """
    )

    # op.f(): names are final, the naming convention must not re-prefix them.
    for name, column in _POSITIVE_CHECKS:
        op.drop_constraint(op.f(name), "consommation_pdl", type_="check")
        op.create_check_constraint(
            op.f(name), "consommation_pdl", f"{column} IS NULL OR {column} >= 0"
        )

    op.create_check_constraint(
        op.f("ck_consommation_pdl_au_moins_une_valeur"),
        "consommation_pdl",
        "consommation IS NOT NULL OR consommation_api IS NOT NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_consommation_pdl_au_moins_une_valeur"),
        "consommation_pdl",
        type_="check",
    )
    # Rows at zero would violate the restored constraints. Releasing the value
    # also means releasing the selection that points at it: source_retenue
    # 'manuelle' with a NULL consommation violates source_retenue_coherente,
    # and a motif without a source_retenue violates motif_coherent.
    op.execute(
        "UPDATE consommation_pdl SET source_retenue = NULL, motif = NULL,"
        " motif_precision = NULL, selection_user_id = NULL,"
        " selection_user_name = NULL, selection_at = NULL"
        " WHERE consommation = 0 AND source_retenue = 'manuelle'"
    )
    op.execute("UPDATE consommation_pdl SET consommation = NULL WHERE consommation = 0")
    op.execute("UPDATE consommation_pdl SET cout = NULL WHERE cout = 0")
    op.execute(
        "UPDATE consommation_pdl SET source_retenue = NULL, motif = NULL,"
        " motif_precision = NULL, selection_user_id = NULL,"
        " selection_user_name = NULL, selection_at = NULL"
        " WHERE consommation_api = 0 AND source_retenue = 'api'"
    )
    op.execute(
        "UPDATE consommation_pdl SET consommation_api = NULL, api_provider = NULL,"
        " api_updated_at = NULL, api_nature = NULL WHERE consommation_api = 0"
    )
    for name, column in _POSITIVE_CHECKS:
        op.drop_constraint(op.f(name), "consommation_pdl", type_="check")
        op.create_check_constraint(
            op.f(name), "consommation_pdl", f"{column} IS NULL OR {column} > 0"
        )
