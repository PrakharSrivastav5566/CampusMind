"""Tests for JWT authentication, RBAC admin enforcement, and student ownership isolation."""

import uuid


def test_register_login_and_rbac(client, db_session):
    email = f"student_{uuid.uuid4().hex[:8]}@campusmind.test"
    reg = client.post(
        "/auth/register",
        json={"email": email, "full_name": "Priya Patel", "password": "StrongPassword123"},
    )
    assert reg.status_code == 201
    token = reg.json()["access_token"]
    assert reg.json()["user"]["role"] == "student"

    login = client.post("/auth/login", json={"email": email, "password": "StrongPassword123"})
    assert login.status_code == 200

    me = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["email"] == email

    # Student cannot access admin-only company creation
    forbidden = client.post(
        "/companies",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": f"UnauthorizedCo_{uuid.uuid4().hex[:6]}"},
    )
    assert forbidden.status_code == 403

    # Clean up created user
    from app.db.models import User
    u = db_session.get(User, uuid.UUID(reg.json()["user"]["id"]))
    if u:
        db_session.delete(u)
        db_session.commit()


def test_student_resource_isolation(client, created_user_factory):
    _, headers_a = created_user_factory(name="Student A")
    _, headers_b = created_user_factory(name="Student B")

    conv = client.post("/conversations", headers=headers_a, json={"title": "Private Chat"})
    assert conv.status_code == 201
    conv_id = conv.json()["id"]

    # Student B cannot view or delete Student A's conversation
    assert client.get(f"/conversations/{conv_id}", headers=headers_b).status_code == 404
    assert client.delete(f"/conversations/{conv_id}", headers=headers_b).status_code == 404
