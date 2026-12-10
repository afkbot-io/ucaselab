from urllib.parse import parse_qs, urlsplit

from app.config import settings
from app.models import Membership
from sqlalchemy import select


def test_keycloak_links_existing_user_and_preserves_password_login(client, db, owner, project, monkeypatch):
    cfg = settings()
    assert client.get("/api/auth/config").json().get("keycloak_enabled", False) is False
    monkeypatch.setattr(cfg, "keycloak_issuer", "https://id.example.test/auth/realms/team")
    monkeypatch.setattr(cfg, "keycloak_client_id", "ucaselab")
    monkeypatch.setattr(cfg, "keycloak_access_role", "access")
    from pydantic import SecretStr

    monkeypatch.setattr(cfg, "keycloak_client_secret", SecretStr("synthetic-secret"))
    monkeypatch.setattr("app.keycloak_routes.subject_for_code", lambda *args: "existing-subject")
    origin = {"Origin": cfg.public_url}

    def start():
        response = client.get("/api/auth/keycloak/login", follow_redirects=False)
        assert response.status_code == 303
        url = urlsplit(response.headers["location"])
        assert url.netloc == "id.example.test"
        query = parse_qs(url.query)
        assert query["code_challenge_method"] == ["S256"]
        assert query["redirect_uri"] == [cfg.public_url + "/api/auth/keycloak/callback"]
        return query["state"][0]

    assert client.get("/api/auth/config").json()["keycloak_enabled"] is True
    payload = {"email": owner.user.email, "password": "password-12345"}
    assert client.post("/api/auth/login", headers=origin, json=payload).status_code == 200
    client.cookies.clear()
    response = client.get(
        "/api/auth/keycloak/callback", params={"state": start(), "code": "fixture"}, follow_redirects=False
    )
    assert response.headers["location"] == "/auth/login?keycloak=link"
    assert client.get("/api/auth/me").status_code == 401
    assert (
        client.post("/api/auth/login", headers=origin, json={**payload, "keycloak_link": True}).status_code
        == 200
    )
    client.cookies.clear()
    state = start()
    response = client.get(
        "/api/auth/keycloak/callback", params={"state": state, "code": "fixture"}, follow_redirects=False
    )
    assert response.headers["location"] == "/"
    assert client.get("/api/auth/me").json()["user"]["id"] == owner.user.id
    assert db.scalar(
        select(Membership).where(Membership.project_id == project, Membership.user_id == owner.user.id)
    )
    client.cookies.clear()
    repeated = client.get(
        "/api/auth/keycloak/callback", params={"state": state, "code": "fixture"}, follow_redirects=False
    )
    assert repeated.headers["location"] == "/auth/login?keycloak=failed"
    assert client.get("/api/auth/me").status_code == 401
