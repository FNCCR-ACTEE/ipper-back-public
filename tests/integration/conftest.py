from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from procrastinate.testing import InMemoryConnector
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from starlette.testclient import TestClient

from app.api import create_app
from app.core.settings import (
    get_cryptography_settings,
    get_postgres_settings,
)
from app.db.database import get_db
from app.db.database_util import async_insert_and_commit
from app.enums.type_op import TypeOpEnum
from app.models import User
from app.models.organisme_public import OrganismePublic, OrganismePublicParent
from app.utils.jwt import create_access_token
from app.worker.app import procrastinate_app

from tests.integration.database_util import (
    DatabaseConfig,
    _create_database,
    _drop_database,
    _enable_postgis,
    _run_migrations,
    patch_postgres_settings,
)


@pytest.fixture(autouse=True)
def procrastinate_in_memory():
    """Swap the Procrastinate connector for an in-memory one, on every test.

    The integration test lifespan never opens the real Postgres connector,
    so defers would fail without this. Autouse because every transactional
    email is now a defer: without the swap the queueing helper would log the
    failure and the route would still answer 2xx, hiding the email from the
    test. The in-memory connector enforces the queueing lock and backs
    ``job_manager`` reads; request it by name to inspect ``.jobs``.
    """
    connector = InMemoryConnector()
    with procrastinate_app.replace_connector(connector):
        yield connector


@pytest.fixture
def simulate_running_job(procrastinate_in_memory):
    """Return a callable making a deferred job look executing on a live worker.

    Setting the status to ``doing`` alone is not enough anymore: the
    running-job guard ignores stalled ``doing`` jobs (worker died mid-run,
    ``worker_id`` NULL or stale heartbeat), so a live worker with a fresh
    heartbeat must own the job for the 409 paths to trigger.
    """

    def _simulate(job_id: int) -> None:
        procrastinate_in_memory.workers[1] = datetime.now(UTC)
        job = procrastinate_in_memory.jobs[job_id]
        job["worker_id"] = 1
        job["status"] = "doing"

    return _simulate


@pytest.fixture(autouse=True)
def mock_lookup_siren_external():
    """Keep integration tests offline by stubbing the external SIREN lookup.

    By default returns a fake "public" OP for any caller, so any 9-digit SIREN
    that isn't in the test DB still passes the existence check. Tests that need
    to assert the not-found / unavailable branches should override this via
    their own ``patch`` context.
    """
    from app.schemas.organisme_public import (
        OrganismePublicExternalVerificationSchema,
    )

    fake = OrganismePublicExternalVerificationSchema(
        siren="000000000",
        nom_complet="Mocked External OP",
        type="public",
        nature_juridique=None,
        est_administration=True,
        etat_administratif=None,
    )

    with patch(
        "app.services.organisme_public.lookup_siren_external",
        AsyncMock(return_value=fake),
    ) as mock:
        yield mock


@pytest.fixture(scope="session")
def test_db_session_scope():
    """
    Session-scoped, synchronous admin fixture:
    - Creates a unique test database on the existing server
    - Runs Alembic migrations (from pyproject.toml)
    - Yields the (sync_url, async_url, db_name)
    - Drops the database at the end
    """
    dbname = f"test_{uuid.uuid4().hex[:16]}"

    postgres_settings = get_postgres_settings()

    dbconfig = DatabaseConfig(
        username=postgres_settings.database_user,
        password=postgres_settings.database_password,
        host=postgres_settings.database_host,
        port=postgres_settings.database_port,
        dbname=dbname,
    )

    _create_database(dbconfig)
    _enable_postgis(dbconfig)

    _run_migrations(dbconfig)

    try:
        with patch_postgres_settings(dbconfig=dbconfig):
            yield dbconfig
    finally:
        _drop_database(dbconfig)


@pytest.fixture
async def integration_engine(
    test_db_session_scope,
) -> AsyncGenerator[AsyncEngine, None]:
    engine = create_async_engine(test_db_session_scope.sync_url, future=True)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture(name="integration_app")
def get_integration_app() -> FastAPI:
    """
    Fixture qui fournit une instance de l'application FastAPI pour les tests.
    """
    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

    from app.db.database import db

    # Mock the database components for testing
    mock_engine = AsyncMock(spec=AsyncEngine)
    mock_session_factory = MagicMock()
    mock_session_factory.return_value = AsyncMock(spec=AsyncSession)

    # Initialize the mock database components
    db.engine = mock_engine
    db.session_factory = mock_session_factory

    # Use a simple lifespan for testing with asynccontextmanager
    @asynccontextmanager
    async def test_lifespan(app):
        yield

    return create_app(lifespan=test_lifespan)


@pytest.fixture
async def integration_db_session(
    integration_engine,
) -> AsyncGenerator[AsyncSession, None]:
    async with integration_engine.connect() as conn:
        # Outer transaction (per test)
        outer = await conn.begin()

        # Bind session to this connection. ``create_savepoint`` makes each
        # session transaction ride on its own SAVEPOINT: a service-level
        # rollback (e.g. a failed site create/update) only discards the
        # request's changes, leaving the test fixtures' data untouched.
        async_session_local = sessionmaker(
            bind=conn,
            expire_on_commit=False,
            class_=AsyncSession,
            join_transaction_mode="create_savepoint",
        )
        session = async_session_local()

        try:
            yield session
        finally:
            await session.close()
            await outer.rollback()


@pytest.fixture(name="async_integration_client")
async def get_async_integration_client(
    integration_app: FastAPI, integration_db_session: AsyncGenerator[AsyncSession, None]
) -> AsyncGenerator[AsyncClient, None]:
    """
    Fixture qui fournit un client de test HTTP asynchrone pour l'application FastAPI.
    Utile pour tester des routes utilisant des dépendances ou bases de données async.
    """

    async def _get_db_override():
        yield integration_db_session

    integration_app.dependency_overrides[get_db] = _get_db_override
    # Mounted sub-apps (e.g. the partner API at /api/partner) are separate FastAPI
    # instances with their own dependency_overrides — propagate the DB override.
    sub_apps = [
        route.app
        for route in integration_app.routes
        if isinstance(getattr(route, "app", None), FastAPI)
    ]
    for sub_app in sub_apps:
        sub_app.dependency_overrides[get_db] = _get_db_override

    async with AsyncClient(
        transport=ASGITransport(app=integration_app), base_url="http://test"
    ) as client:
        yield client
    integration_app.dependency_overrides.clear()
    for sub_app in sub_apps:
        sub_app.dependency_overrides.clear()


@pytest.fixture(name="client")
def get_integration_client(integration_app: FastAPI) -> TestClient:
    return TestClient(integration_app)


@pytest.fixture
def new_user():
    new_user: User = User(
        id=uuid.uuid4(),
        email="test@fnccr.asso.fr",
        is_active=True,
        created_at=datetime.now(UTC),
        proconnect_siret="00000000000000",
        prenom="Test",
        nom="User",
        is_pending=False,
    )

    return new_user


@pytest.fixture
async def user_token(new_user, integration_db_session):
    """
    Fixture qui insère un user en DB et génère un token JWT.
    Retourne un dict avec le user et le token.
    """
    user = await async_insert_and_commit(integration_db_session, new_user)
    access_token = create_access_token(user, get_cryptography_settings())

    return {
        "access_token": access_token,
        "user": user,
    }


@pytest.fixture
async def authenticated_async_client(user_token, async_integration_client):
    """
    Fixture qui retourne un client async avec headers d'authentification configurés.
    Utile pour les tests nécessitant un client authentifié avec accès au user.

    Usage:
        async def test_something(authenticated_async_client):
            response = await authenticated_async_client.get("/endpoint")
    """
    async_integration_client.headers["Authorization"] = (
        f"Bearer {user_token['access_token']}"
    )
    return async_integration_client


@pytest.fixture
def authenticated_client(integration_app: FastAPI, new_user: User) -> TestClient:
    """
    Fixture qui retourne un client sync avec authentification via dependency override.
    Bypass la vérification JWT pour des tests plus rapides.
    For admin-only endpoints, this fixture will return 403 (non-admin user).

    Usage:
        def test_something(authenticated_client: TestClient):
            response = authenticated_client.get("/endpoint")
    """
    from app.controllers.dependencies.authorization import current_user_dependency
    from app.schemas.user import UserResponse
    from app.services.user import build_roles_dict

    user_data = {
        field: getattr(new_user, field, None)
        for field in UserResponse.model_fields
        if field != "roles"
    }
    user_data["roles"] = build_roles_dict(new_user.roles)
    user_schema = UserResponse(**user_data)

    async def _get_current_user():
        yield user_schema

    integration_app.dependency_overrides[current_user_dependency] = _get_current_user
    access_token = create_access_token(new_user, get_cryptography_settings())
    client = TestClient(integration_app)
    client.headers["Authorization"] = f"Bearer {access_token}"

    return client


@pytest.fixture
def admin_user():
    """Admin user fixture for super admin tests."""
    admin_user: User = User(
        id=uuid.uuid4(),
        email="admin@fnccr.asso.fr",
        is_active=True,
        created_at=datetime.now(UTC),
        proconnect_siret="00000000000000",
        prenom="Admin",
        nom="User",
        is_pending=False,
    )

    return admin_user


@pytest.fixture
def admin_authenticated_client(
    integration_app: FastAPI, admin_user: User
) -> TestClient:
    """
    Fixture for admin-authenticated client that bypasses auth dependencies.

    Usage:
        def test_admin_endpoint(admin_authenticated_client: TestClient):
            response = admin_authenticated_client.post("/admin-only-endpoint")
    """
    from app.controllers.dependencies.authorization import current_user_dependency
    from app.enums.role import RoleEnum
    from app.schemas.user import UserResponse
    from app.schemas.user_role import UserRoleDetailResponse

    admin_schema = UserResponse(
        id=admin_user.id,
        email=admin_user.email,
        prenom=admin_user.prenom,
        nom=admin_user.nom,
        is_active=True,
        is_pending=False,
        proconnect_siret=admin_user.proconnect_siret,
        roles={
            "global": UserRoleDetailResponse(
                role=RoleEnum.ipper_admin,
                is_inherited=False,
                op_detail=None,
            )
        },
    )

    async def _get_current_user():
        yield admin_schema

    integration_app.dependency_overrides[current_user_dependency] = _get_current_user
    access_token = create_access_token(admin_user, get_cryptography_settings())
    client = TestClient(integration_app)
    client.headers["Authorization"] = f"Bearer {access_token}"

    return client


@pytest.fixture
async def op_hierarchy(integration_db_session: AsyncSession):
    """Create a 3-level OP hierarchy: parent → child → grandchild."""
    parent = OrganismePublic(id="300000001", nom="Parent OP", type_op=TypeOpEnum.cc)
    child = OrganismePublic(id="300000002", nom="Child OP", type_op=TypeOpEnum.commune)
    grandchild = OrganismePublic(
        id="300000003", nom="Grandchild OP", type_op=TypeOpEnum.commune
    )
    await async_insert_and_commit(integration_db_session, parent)
    await async_insert_and_commit(integration_db_session, child)
    await async_insert_and_commit(integration_db_session, grandchild)

    # parent → child
    integration_db_session.add(
        OrganismePublicParent(parent_id=parent.id, child_id=child.id)
    )
    # child → grandchild
    integration_db_session.add(
        OrganismePublicParent(parent_id=child.id, child_id=grandchild.id)
    )
    await integration_db_session.commit()

    return {"parent": parent, "child": child, "grandchild": grandchild}


@pytest.fixture
async def diamond_op_hierarchy(integration_db_session: AsyncSession):
    """Create a diamond-shaped OP DAG: P → A, P → B, A → D, B → D.

    The grandchild D is reachable through two distinct paths (P→A→D and
    P→B→D), which mirrors the real Île-de-France sub-graph where a commune
    is attached to several parents. It is the minimal reproduction of the
    multi-parent descendant that triggers the duplicate-insert 500.
    """
    parent = OrganismePublic(id="310000001", nom="Parent OP", type_op=TypeOpEnum.cc)
    child_a = OrganismePublic(id="310000002", nom="Child A", type_op=TypeOpEnum.cc)
    child_b = OrganismePublic(id="310000003", nom="Child B", type_op=TypeOpEnum.cc)
    grandchild = OrganismePublic(
        id="310000004", nom="Grandchild D", type_op=TypeOpEnum.commune
    )
    for op in (parent, child_a, child_b, grandchild):
        await async_insert_and_commit(integration_db_session, op)

    # P → A, P → B, A → D, B → D (D reachable via two paths = the diamond)
    integration_db_session.add(
        OrganismePublicParent(parent_id=parent.id, child_id=child_a.id)
    )
    integration_db_session.add(
        OrganismePublicParent(parent_id=parent.id, child_id=child_b.id)
    )
    integration_db_session.add(
        OrganismePublicParent(parent_id=child_a.id, child_id=grandchild.id)
    )
    integration_db_session.add(
        OrganismePublicParent(parent_id=child_b.id, child_id=grandchild.id)
    )
    await integration_db_session.commit()

    return {
        "parent": parent,
        "child_a": child_a,
        "child_b": child_b,
        "grandchild": grandchild,
    }
