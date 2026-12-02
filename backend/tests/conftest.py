"""Shared pytest fixtures for CampusMind integration tests."""

import uuid
import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import User
from app.db.session import SessionLocal
from app.main import app


@pytest.fixture()
def client() -> TestClient:
    """Return FastAPI TestClient."""
    return TestClient(app)


@pytest.fixture()
def db_session():
    """Yield a real PostgreSQL session and close it after test."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture()
def created_user_factory(db_session):
    """Create temporary student or admin users and clean up all cascade-owned rows."""
    created_ids: list[uuid.UUID] = []

    def _create(role: str = "student", name: str = "Test User") -> tuple[User, dict[str, str]]:
        uid = uuid.uuid4()
        user = User(
            id=uid,
            email=f"test_{uid.hex[:10]}@campusmind.test",
            full_name=name,
            password_hash=hash_password("TestPass123!"),
            role=role,
        )
        db_session.add(user)
        db_session.commit()
        db_session.refresh(user)
        created_ids.append(uid)

        token = create_access_token(str(uid), role, get_settings())
        return user, {"Authorization": f"Bearer {token}"}

    yield _create

    for uid in created_ids:
        u = db_session.get(User, uid)
        if u is not None:
            db_session.delete(u)
    db_session.commit()
