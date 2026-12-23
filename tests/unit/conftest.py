from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
import os
from unittest.mock import AsyncMock, MagicMock

from faker import Faker
from fastapi import FastAPI
from httpx import AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.testclient import TestClient

from tests.unit.settings_environment import (
    SETTINGS_ENVIRONMENT,
    isolated_settings_environment,
)


# Set test environment before any imports
os.environ.update(SETTINGS_ENVIRONMENT)

from app.api import create_app


@pytest.fixture(autouse=True)
def isolate_settings_environment() -> Iterator[None]:
    """Give every unit test the declared variables and a fresh settings cache."""
    with isolated_settings_environment():
        yield


@pytest.fixture()
def mock_db_session() -> AsyncMock:
    """
    Mocker la DB AsyncSession pour les tests unitaires.
    """
    return AsyncMock(spec=AsyncSession, name="async_db_session")


@pytest.fixture(name="faker")
def get_faker() -> Faker:
    """
    Fixture qui fournit une instance de Faker configurée pour la langue française (fr_FR),
    utile pour générer des données de test réalistes.
    """
    return Faker("fr_FR")


@pytest.fixture(name="app")
def get_app() -> FastAPI:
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


@pytest.fixture(name="client")
def get_test_client(app: FastAPI) -> TestClient:
    """
    Fixture qui fournit un client de test synchronisé pour l'application FastAPI,
    permettant de simuler des appels HTTP dans les tests.
    """
    return TestClient(app)


@pytest.fixture(name="async_client")
async def get_async_client(app: FastAPI) -> AsyncGenerator[AsyncClient, None]:
    """
    Fixture qui fournit un client de test HTTP asynchrone pour l'application FastAPI.
    Utile pour tester des routes utilisant des dépendances ou bases de données async.
    """
    async with AsyncClient(app=app, base_url="http://test") as client:
        yield client
