"""feat(demandes-acces): split the referent contact name into first and last name

Add to demande_acces:
- contact_prenom: first name of the referent contact. contact_nom is kept and
  now holds the last name only.

Backfill: the legacy single field ("Marie Martin") is split on whitespace.
- exactly two words: first word -> contact_prenom, second -> contact_nom;
- anything else is a best-effort split, logged for a manual check by the CSM:
  - one word (or empty): contact_prenom = '', contact_nom = the value;
  - three words or more: first word -> contact_prenom, the rest -> contact_nom;
  - two words with an all-uppercase first word and a second one that is not
    (probable "NOM Prénom" order): split as usual.

The rows to check are logged with the ``IS-2147 contact to check`` prefix so
they can be collected from the migration output of each environment.

Revision ID: 2026_11_23_1000
Revises: 2026_11_18_1044
Create Date: 2026-11-23 10:00:00.000000+01:00

"""

from collections.abc import Sequence
import logging

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_11_23_1000"
down_revision: str | None = "2026_11_18_1044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

LOG_PREFIX = "IS-2147 contact to check"


def _split_contact_name(value: str | None) -> tuple[str, str, bool]:
    """Split a legacy full name into (first name, last name, is_doubtful)."""
    words = (value or "").split()
    if len(words) == 2:
        first, last = words
        probable_last_name_first = first.isupper() and not last.isupper()
        return first, last, probable_last_name_first
    if len(words) <= 1:
        return "", " ".join(words), True
    return words[0], " ".join(words[1:]), True


def upgrade() -> None:
    op.add_column(
        "demande_acces",
        sa.Column("contact_prenom", sa.String(length=255), nullable=True),
    )

    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT id, contact_nom FROM demande_acces ORDER BY created_at, id")
    ).fetchall()
    doubtful_count = 0
    for row in rows:
        prenom, nom, is_doubtful = _split_contact_name(row.contact_nom)
        bind.execute(
            sa.text(
                "UPDATE demande_acces SET contact_prenom = :prenom, contact_nom = :nom "
                "WHERE id = :id"
            ),
            {"prenom": prenom, "nom": nom, "id": row.id},
        )
        if is_doubtful:
            doubtful_count += 1
            logger.warning(
                "%s: demande_id=%s original=%r -> contact_prenom=%r contact_nom=%r",
                LOG_PREFIX,
                row.id,
                row.contact_nom,
                prenom,
                nom,
            )
    logger.info(
        "%s: %d of %d contact(s) need a manual check",
        LOG_PREFIX,
        doubtful_count,
        len(rows),
    )

    op.alter_column("demande_acces", "contact_prenom", nullable=False)


def downgrade() -> None:
    op.execute(
        """
        UPDATE demande_acces
        SET contact_nom = trim(contact_prenom || ' ' || contact_nom)
        """
    )
    op.drop_column("demande_acces", "contact_prenom")
