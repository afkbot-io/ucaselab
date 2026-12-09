"""Проверки общего входа с сохранением локальных прав."""

from urllib.parse import parse_qs, urlsplit

from app import keycloak_routes
from app.config import settings
from pydantic import SecretStr


def test_keycloak_links_existing_user_and_preserves_project_access(client, owner, project, monkeypatch):
    cfg = settings()
    monkeypatch.setattr(cfg, "keycloak_issuer", "https://id.example.test/auth/realms/gitmora")
    monkeypatch.setattr(cfg, "keycloak_client_id", "ucaselab")
    monkeypatch.setattr(cfg, "keycloak_client_secret", SecretStr("fixture-secret"))
    monkeypatch.setattr(keycloak_routes, "subject_for_code", lambda *args: "keycloak-user-42")
    origin = {"Origin": cfg.public_url}
    assert client.get("/api/auth/config").json()["keycloak_enabled"] is True

    def begin():
        started = client.get("/api/auth/keycloak/login", params={"returnTo": f"/p/{project}/"},
                             follow_redirects=False)
        assert started.status_code == 303
        params = parse_qs(urlsplit(started.headers["Location"]).query)
        assert params["code_challenge_method"] == ["S256"]
        return {"code": "fixture", "state": params["state"][0]}

    query = begin()
    assert client.get("/api/auth/keycloak/callback", params=query, follow_redirects=False).headers[
        "Location"
    ] == "/auth/login?keycloak=link"
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/auth/keycloak/callback", params=query, follow_redirects=False).headers[
        "Location"
    ] == "/auth/login?keycloak=failed"
    local = {"email": owner.user.email, "password": "password-12345", "link_keycloak": True}
    assert client.post("/api/auth/login", json=local).status_code == 403
    response = client.post("/api/auth/login", json=local, headers=origin)
    assert response.status_code == 200
    assert response.json()["user"]["id"] == owner.user.id
    client.cookies.clear()
    response = client.get("/api/auth/keycloak/callback", params=begin(), follow_redirects=False)
    assert response.headers["Location"] == f"/p/{project}/"
    assert client.get("/api/auth/me").json()["user"]["id"] == owner.user.id
