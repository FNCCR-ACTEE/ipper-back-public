"""feat(audit): seed the LOGIN audit events from the sessions still in base

Data migration, no schema change. From this revision on, every successful
login writes a LOGIN row in audit_activity (see log_login_audit). The rows of
``sessions`` still present are turned into LOGIN events so the activity
reporting starts with the history that is left: one event per session, dated
at ``issued_at``, flagged ``new_values.amorce = true``.

Known bias: ``sessions`` is purged 30 days after expiry at the user's next
login, so the seeded history is partial and uneven across users (an inactive
user keeps old sessions longer than an active one). Nothing older than the
oldest session can be rebuilt. The seed is idempotent: a session whose LOGIN
event already exists (same user, same instant) is skipped. A live event is
dated at the audit write, a few milliseconds after the session's issued_at,
so a login served by the new code before this migration runs would get a
second, seeded row; the deployment applies the migration before the rollout
serves traffic, so this does not happen in practice.

Revision ID: 2026_12_03_1200
Revises: 2026_12_02_1200
Create Date: 2026-12-03 12:00:00.000000+01:00

"""

from collections.abc import Sequence
import logging

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2026_12_03_1200"
down_revision: str | None = "2026_12_02_1200"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

# Mirrors log_login_audit: the name as user_display_name builds it (first and
# last name when both are set, else the e-mail), the method from the presence
# of the ProConnect id token, the client details copied from the session row.
INSERT_LOGIN_EVENTS_SQL = """
INSERT INTO audit_activity (
    id, user_id, user_name, source, action, entity_type, entity_id, entity_name,
    description, new_values, created_at
)
SELECT
    gen_random_uuid(),
    s.user_id,
    n.nom,
    'ui',
    'LOGIN',
    'user',
    s.user_id,
    n.nom,
    'Connexion de ''' || n.nom || ''' ('
        || CASE WHEN s.proconnect_id_token IS NULL THEN 'lien magique'
                ELSE 'ProConnect' END
        || ')',
    jsonb_build_object(
        'amorce', true,
        'methode', CASE WHEN s.proconnect_id_token IS NULL THEN 'magic_link'
                        ELSE 'proconnect' END,
        'ip', host(s.ip),
        'user_agent', s.user_agent,
        'device', s.device
    ),
    s.issued_at
FROM sessions s
JOIN (
    SELECT id,
           CASE WHEN coalesce(prenom, '') <> '' AND coalesce(nom, '') <> ''
                THEN prenom || ' ' || nom
                ELSE email END AS nom
    FROM users
) n ON n.id = s.user_id
WHERE NOT EXISTS (
    SELECT 1 FROM audit_activity a
    WHERE a.action = 'LOGIN'
      AND a.user_id = s.user_id
      AND a.created_at = s.issued_at
)
"""

DELETE_SEEDED_LOGIN_EVENTS_SQL = """
DELETE FROM audit_activity
WHERE action = 'LOGIN' AND new_values ->> 'amorce' = 'true'
"""


def upgrade() -> None:
    result = op.get_bind().execute(sa.text(INSERT_LOGIN_EVENTS_SQL))
    logger.info("IS-2225: %s LOGIN events seeded from sessions", result.rowcount)


def downgrade() -> None:
    result = op.get_bind().execute(sa.text(DELETE_SEEDED_LOGIN_EVENTS_SQL))
    logger.info("IS-2225: %s seeded LOGIN events removed", result.rowcount)
