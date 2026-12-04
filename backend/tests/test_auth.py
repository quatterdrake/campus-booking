"""Auth: hashing, JWT, registration, login, RBAC."""
from datetime import timedelta

import jwt
import pytest

from app import clock, security
from app.config import settings
from tests.conftest import NOW


def test_password_hash_roundtrip():
    h = security.hash_password("Secret123")
    assert h != "Secret123"
    assert security.verify_password("Secret123", h)
    assert not security.verify_password("secret123", h)


def test_token_roundtrip_and_expiry(monkeypatch):
    monkeypatch.setattr(settings, "jwt_ttl_minutes", 60)
    token = security.create_token(7, "admin")
    claims = security.decode_token(token)
    assert claims["sub"] == "7" and claims["role"] == "admin"
    monkeypatch.setattr(clock, "now", lambda: NOW - timedelta(hours=2))
    expired = security.create_token(7, "user")  # issued 2h ago, TTL 1h
    monkeypatch.setattr(clock, "now", lambda: NOW)
    with pytest.raises(jwt.ExpiredSignatureError):
        security.decode_token(expired)


def test_register_login_me(client):
    r = client.post("/auth/register", json={"email": "Aigerim@Campus.kz", "password": "Passw0rd!", "full_name": "Aigerim"})
    assert r.status_code == 201
    assert r.json()["email"] == "aigerim@campus.kz" and r.json()["role"] == "user"

    r = client.post("/auth/login", json={"email": "AIGERIM@campus.kz", "password": "Passw0rd!"})
    assert r.status_code == 200
    token = r.json()["access_token"]

    r = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json()["full_name"] == "Aigerim"


def test_register_duplicate_email_case_insensitive(client):
    body = {"email": "dup@campus.kz", "password": "Passw0rd!", "full_name": "Dup"}
    assert client.post("/auth/register", json=body).status_code == 201
    r = client.post("/auth/register", json={**body, "email": "DUP@campus.kz"})
    assert r.status_code == 409 and r.json()["code"] == "EMAIL_TAKEN"


@pytest.mark.parametrize(
    "body",
    [
        {"email": "not-an-email", "password": "Passw0rd!", "full_name": "X Y"},
        {"email": "a@campus.kz", "password": "short1", "full_name": "X Y"},
        {"email": "a@campus.kz", "password": "onlyletters", "full_name": "X Y"},
        {"email": "a@campus.kz", "password": "Passw0rd!", "full_name": "X Y", "role": "admin"},  # no self-promotion
    ],
)
def test_register_validation(client, body):
    assert client.post("/auth/register", json=body).status_code == 422


def test_login_wrong_password_and_unknown_email_look_the_same(client):
    client.post("/auth/register", json={"email": "u@campus.kz", "password": "Passw0rd!", "full_name": "U U"})
    a = client.post("/auth/login", json={"email": "u@campus.kz", "password": "wrong"})
    b = client.post("/auth/login", json={"email": "nobody@campus.kz", "password": "wrong"})
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()


@pytest.mark.parametrize("header", [None, "Bearer garbage", "Bearer " + jwt.encode({"sub": "1", "exp": 9999999999}, "wrong-secret")])
def test_protected_endpoint_rejects_bad_tokens(client, header):
    headers = {"Authorization": header} if header else {}
    assert client.get("/auth/me", headers=headers).status_code == 401


def test_me_for_deleted_user_is_404(client):
    token = security.create_token(999, "user")
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 404


def test_admin_endpoints_require_admin_role(client, user, admin):
    body = {"code": "NEW", "name": "New Building"}
    assert client.post("/admin/buildings", json=body, headers=user["headers"]).status_code == 403
    assert client.post("/admin/buildings", json=body, headers=admin["headers"]).status_code == 201
