"""Integration tests of the LOGIN audit events against the database.

A login is audited on the user but is not an action: the activity statistics
leave it out of every action counter, the activities list hides it unless
asked, and the seed migration rebuilds the history from ``sessions`` without
ever duplicating an event.
"""

from datetime import UTC, datetime, timedelta
import importlib.util
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from app.constants.audit import ACTION_CREATE, ACTION_LOGIN, ENTITY_SITE, ENTITY_USER
from app.enums.role import RoleEnum
from app.models.audit.activity import AuditActivity
from app.models.session import SessionUser
from app.models.user import User
from app.models.user_role import UserRole
from app.schemas.stat_activite import StatsActiviteParams
from app.schemas.stat_compte import StatsComptesParams
from app.schemas.stat_organisme import StatsOrganismesParams
from app.services.audit.activity import get_activities
from app.services.stat import get_partner_stats
from app.services.stat_activite import get_partner_stats_activite
from app.services.stat_compte import get_partner_stats_comptes
from app.services.stat_organisme import get_partner_stats_organismes
from app.utils.stat_periode import today_paris

from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.user import UserFactory


MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "app/migrations/versions/2026_12_03_1200_is_2225_seed_login_audit.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("seed_login_audit", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _activity(user: User, action: str, entity_type: str, when: datetime, op=None):
    return AuditActivity(
        id=uuid4(),
        user_id=user.id,
        user_name=f"{user.prenom} {user.nom}",
        action=action,
        entity_type=entity_type,
        entity_id=user.id if entity_type == ENTITY_USER else uuid4(),
        entity_name="x",
        description="x",
        op_id=op.id if op else None,
        op_name=op.nom if op else None,
        created_at=when,
    )


def _session(user: User, issued_at: datetime, proconnect: bool = True):
    return SessionUser(
        id=uuid4(),
        user_id=user.id,
        app_token=f"token-{uuid4()}",
        proconnect_id_token="id-token" if proconnect else None,
        is_active=True,
        issued_at=issued_at,
        expires_at=issued_at + timedelta(hours=1),
        ip="10.0.0.1",
        user_agent="UA",
        device="Desktop",
    )


async def _count_logins(db) -> int:
    return await db.scalar(
        select(func.count())
        .select_from(AuditActivity)
        .where(AuditActivity.action == ACTION_LOGIN)
    )


@pytest.mark.asyncio
class TestLoginIsNotAnAction:
    async def test_stats_leave_logins_out_of_every_action_counter(
        self, integration_db_session
    ):
        """GIVEN an old account that only logged in during the period and a
        contributor who created a site
        WHEN the activity statistics are computed over the last 30 days
        THEN the login-only account is dormant and absent from the actions,
        which count the single CREATE
        """
        db = integration_db_session
        now = datetime.now(UTC)
        dormant = await UserFactory.create(
            db,
            prenom="Léa",
            nom="Login",
            is_active=True,
            is_pending=False,
            nombre_connexions=3,
            created_at=now - timedelta(days=200),
        )
        contributor = await UserFactory.create(
            db,
            prenom="Marc",
            nom="Site",
            is_active=True,
            is_pending=False,
            nombre_connexions=1,
            created_at=now - timedelta(days=200),
        )
        db.add_all(
            [
                _activity(dormant, ACTION_LOGIN, ENTITY_USER, now - timedelta(days=2)),
                _activity(dormant, ACTION_LOGIN, ENTITY_USER, now - timedelta(days=1)),
                _activity(
                    contributor, ACTION_LOGIN, ENTITY_USER, now - timedelta(days=3)
                ),
                _activity(
                    contributor, ACTION_CREATE, ENTITY_SITE, now - timedelta(days=3)
                ),
            ]
        )
        await db.commit()

        fin = today_paris()
        stats = await get_partner_stats_activite(
            db, StatsActiviteParams(date_debut=fin - timedelta(days=29), date_fin=fin)
        )

        assert stats.actions.total == 1
        assert stats.actions.utilisateurs_contributeurs == 1
        assert [u.nom for u in stats.actions.par_utilisateur] == ["Marc Site"]
        assert [
            (e.entity_type, e.action) for e in stats.actions.par_entite_et_action
        ] == [(ENTITY_SITE, ACTION_CREATE)]
        assert stats.comptes.sans_action_90j == 1

    async def test_activities_list_hides_logins_unless_asked(
        self, integration_db_session
    ):
        """GIVEN a user with a LOGIN event and a CREATE event
        WHEN the activities are listed by default, with include_logins, and
        with action=LOGIN
        THEN the default hides the login, include_logins shows both and the
        explicit action filter returns the login alone
        """
        db = integration_db_session
        user = await UserFactory.create(db, prenom="Zoé", nom="Liste", is_active=True)
        now = datetime.now(UTC)
        db.add_all(
            [
                _activity(user, ACTION_LOGIN, ENTITY_USER, now - timedelta(minutes=2)),
                _activity(user, ACTION_CREATE, ENTITY_SITE, now - timedelta(minutes=1)),
            ]
        )
        await db.commit()

        default, total_default = await get_activities(db, user_id=user.id)
        with_logins, total_with = await get_activities(
            db, user_id=user.id, include_logins=True
        )
        only_logins, total_only = await get_activities(
            db, user_id=user.id, action="login"
        )

        assert (total_default, [a.action for a in default]) == (1, [ACTION_CREATE])
        assert (total_with, [a.action for a in with_logins]) == (
            2,
            [ACTION_CREATE, ACTION_LOGIN],
        )
        assert (total_only, [a.action for a in only_logins]) == (1, [ACTION_LOGIN])


@pytest.mark.asyncio
class TestSeedMigration:
    async def test_seed_is_idempotent_and_mirrors_the_live_event(
        self, integration_db_session
    ):
        """GIVEN two sessions of a user whose name holds an apostrophe
        (ProConnect and magic link) and an already audited login at one of
        those instants
        WHEN the seed statement runs twice
        THEN only the session without an event gets one, flagged as seeded
        with the method and client details, and the second run adds nothing
        """
        db = integration_db_session
        user = await UserFactory.create(db, prenom="Ana", nom="D'Arc", is_active=True)
        t1 = datetime.now(UTC) - timedelta(days=10)
        t2 = datetime.now(UTC) - timedelta(days=5)
        db.add_all(
            [
                _session(user, t1, proconnect=True),
                _session(user, t2, proconnect=False),
                _activity(user, ACTION_LOGIN, ENTITY_USER, t1),  # live event
            ]
        )
        await db.commit()
        migration = _load_migration()

        await db.execute(text(migration.INSERT_LOGIN_EVENTS_SQL))
        await db.commit()
        after_first = await _count_logins(db)
        await db.execute(text(migration.INSERT_LOGIN_EVENTS_SQL))
        await db.commit()
        after_second = await _count_logins(db)

        assert after_first == 2
        assert after_second == 2
        seeded = (
            await db.execute(
                select(AuditActivity).where(
                    AuditActivity.action == ACTION_LOGIN,
                    AuditActivity.created_at == t2,
                )
            )
        ).scalar_one()
        assert seeded.user_id == user.id
        assert seeded.entity_id == user.id
        assert seeded.entity_type == ENTITY_USER
        assert seeded.source == "ui"
        assert seeded.user_name == "Ana D'Arc"
        assert seeded.description == "Connexion de 'Ana D'Arc' (lien magique)"
        assert seeded.new_values == {
            "amorce": True,
            "methode": "magic_link",
            "ip": "10.0.0.1",
            "user_agent": "UA",
            "device": "Desktop",
        }

        await db.execute(text(migration.DELETE_SEEDED_LOGIN_EVENTS_SQL))
        await db.commit()

        assert await _count_logins(db) == 1


@pytest.mark.asyncio
class TestEveryCounterIgnoresLogins:
    async def test_global_account_and_organisme_counters(self, integration_db_session):
        """GIVEN an OP whose only account logged in this week without acting,
        and another OP whose account created a site
        WHEN the global, per-account and per-organisme statistics are computed
        THEN the login counts nowhere: no interaction, no action day, no first
        or last action for its OP, while the real action is counted once
        """
        db = integration_db_session
        now = datetime.now(UTC)
        op_login = await OrganismePublicFactory.create(db, id="400000031", nom="Login")
        op_action = await OrganismePublicFactory.create(
            db, id="400000032", nom="Action"
        )
        dormant = await UserFactory.create(
            db, prenom="Léa", nom="Login", is_active=True
        )
        contributor = await UserFactory.create(
            db, prenom="Marc", nom="Site", is_active=True
        )
        db.add_all(
            [
                UserRole(user_id=dormant.id, op_id=op_login.id, role=RoleEnum.admin),
                UserRole(
                    user_id=contributor.id, op_id=op_action.id, role=RoleEnum.admin
                ),
                _activity(
                    dormant,
                    ACTION_LOGIN,
                    ENTITY_USER,
                    now - timedelta(days=1),
                    op=op_login,
                ),
                _activity(
                    contributor,
                    ACTION_LOGIN,
                    ENTITY_USER,
                    now - timedelta(days=2),
                    op=op_action,
                ),
                _activity(
                    contributor,
                    ACTION_CREATE,
                    ENTITY_SITE,
                    now - timedelta(days=2),
                    op=op_action,
                ),
            ]
        )
        await db.commit()

        globales = await get_partner_stats(db)
        comptes = await get_partner_stats_comptes(db, StatsComptesParams())
        organismes = await get_partner_stats_organismes(db, StatsOrganismesParams())

        assert globales.activite.interactions_7j == 1
        jours = {c.nom: c.jours_action for c in comptes.comptes}
        assert jours["Léa Login"] == []
        assert len(jours["Marc Site"]) == 1
        par_op = {o.op_id: o for o in organismes.organismes}
        assert (
            par_op[op_login.id].premiere_action,
            par_op[op_login.id].derniere_action,
        ) == (None, None)
        assert par_op[op_action.id].premiere_action is not None
        assert (
            par_op[op_action.id].derniere_action == par_op[op_action.id].premiere_action
        )
