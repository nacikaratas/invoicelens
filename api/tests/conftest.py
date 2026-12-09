from __future__ import annotations

import os
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient
from testcontainers.postgres import PostgresContainer

from invoicelens.application.service import InvoiceService
from invoicelens.composition import build_pipeline
from invoicelens.config import Settings
from invoicelens.infrastructure.migrate import migrate
from invoicelens.infrastructure.pg import PgInvoiceRepository
from invoicelens.interface.api import create_app
from tests.helpers import TODAY

# Ryuk (the reaper sidecar) cannot publish its port on some Docker Desktop setups; fixtures stop their own container.
os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")


@pytest.fixture(scope="session")
def dsn() -> Iterator[str]:
    """A real PostgreSQL 16 migrated with the exact SQL files the application ships."""
    with PostgresContainer("postgres:16-alpine", username="postgres", password="postgres", dbname="invoicelens") as pg:
        url = pg.get_connection_url().replace("postgresql+psycopg2://", "postgresql://")
        migrate(url)
        yield url


@pytest.fixture(autouse=True)
def _clean(request: pytest.FixtureRequest) -> None:
    if "dsn" not in request.fixturenames:
        return
    url: str = request.getfixturevalue("dsn")
    with psycopg.connect(url, autocommit=True) as conn:
        # TRUNCATE bypasses the row-level append-only/frozen triggers on purpose: test isolation only.
        conn.execute("TRUNCATE invoice_events, invoices, documents, vendors RESTART IDENTITY CASCADE")


@pytest.fixture
def repo(dsn: str) -> Iterator[PgInvoiceRepository]:
    r = PgInvoiceRepository(dsn)
    yield r
    r.close()


@pytest.fixture
def service(repo: PgInvoiceRepository) -> InvoiceService:
    return InvoiceService(repo, build_pipeline(Settings()), today=lambda: TODAY)


@pytest.fixture
def client(service: InvoiceService, repo: PgInvoiceRepository) -> TestClient:
    return TestClient(create_app(service, repo, ["http://localhost:3002"]))
