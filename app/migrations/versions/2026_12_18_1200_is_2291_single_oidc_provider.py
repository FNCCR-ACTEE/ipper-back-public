"""single OIDC identity provider: drop users.proconnect_id, LOGIN methode oidc

The identity provider is now one OpenID Connect configuration (OIDC_*),
ProConnect being one provider among others. Two consequences on the data:

- ``users.proconnect_id`` is dropped: it was written at account creation and
  never read (accounts are matched by e-mail).
- the LOGIN audit events written with ``methode = 'proconnect'`` take the
  shape of the new ones: ``methode = 'oidc'`` and ``fournisseur =
  'ProConnect'``. Their description is left as written.

Revision ID: 2026_12_18_1200
Revises: 2026_12_14_1700
Create Date: 2026-12-18 12:00:00.000000+01:00

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_12_18_1200"
down_revision: str | None = "2026_12_14_1700"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("users", "proconnect_id")
    op.execute(
        """
        UPDATE audit_activity
        SET new_values = new_values
            || '{"methode": "oidc", "fournisseur": "ProConnect"}'::jsonb
        WHERE action = 'LOGIN'
          AND new_values ->> 'methode' = 'proconnect'
        """
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE audit_activity
        SET new_values = (new_values - 'fournisseur')
            || '{"methode": "proconnect"}'::jsonb
        WHERE action = 'LOGIN'
          AND new_values ->> 'methode' = 'oidc'
          AND new_values ->> 'fournisseur' = 'ProConnect'
        """
    )
    # Existing accounts get an empty identifier: the original values are gone.
    op.add_column(
        "users",
        sa.Column(
            "proconnect_id",
            sa.String(),
            nullable=False,
            server_default="",
            comment="Identifiant de l'utilisateur chez ProConnect (uid). Technique.",
        ),
    )
    op.alter_column("users", "proconnect_id", server_default=None)
