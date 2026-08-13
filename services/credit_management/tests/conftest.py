"""Test isolation: every test runs inside an outer database transaction
that's rolled back when the test ends, no matter how many times a service
under test calls `session.commit()`.

Uses SQLAlchemy 2.0's `join_transaction_mode="create_savepoint"` — the
session's own commits become SAVEPOINTs nested inside one outer
transaction on a single checked-out connection, so nothing a test does is
ever actually persisted to the real database.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import engine, get_db
from app.main import app


@pytest.fixture
def db_session():
    connection = engine.connect()
    outer_transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")

    yield session

    session.close()
    outer_transaction.rollback()
    connection.close()


@pytest.fixture
def client(db_session):
    def _override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    yield TestClient(app)
    app.dependency_overrides.clear()
