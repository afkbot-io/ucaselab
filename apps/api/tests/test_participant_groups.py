"""Групповые роли ограничиваются выбранным проектом и обновляются без нового входа."""

from app import models as m
from app.operations import dispatch
from app.security import password_hasher


def test_participant_group_tracks_reusable_access(client, db, owner, project):
    login = client.post("/api/auth/login", json={"email": owner.user.email, "password": "password-12345"})
    headers = {"X-CSRF-Token": login.json()["csrf"]}
    admin_cookie = client.cookies.get("tc_session")
    user = m.User(
        email=f"{m.uid()}@example.com",
        name="Тестировщик",
        verified=True,
        password_hash=password_hasher.hash("password-12345"),
    )
    db.add(user)
    db.flush()
    other = dispatch(db, owner, "create_project", arguments={"name": "Второй проект", "key": "QB"})["id"]
    root = f"/api/projects/{project}/groups"
    response = client.post(root, headers=headers, json={"name": "QA"})
    assert response.status_code == 201, response.text
    group = response.json()["id"]
    assert (
        client.put(
            f"{root}/{group}/members", headers=headers, json={"email": user.email, "role": "tester"}
        ).status_code
        == 200
    )
    assert client.put(f"{root}/{group}", headers=headers, json={"role": "tester"}).status_code == 200
    assert (
        client.put(
            f"/api/projects/{other}/groups/{group}", headers=headers, json={"role": "developer"}
        ).status_code
        == 200
    )
    assert client.put(f"{root}/{group}", headers=headers, json={"role": "owner"}).status_code == 422

    login = client.post("/api/auth/login", json={"email": user.email, "password": "password-12345"})
    user_cookie = client.cookies.get("tc_session")
    assert login.status_code == 200
    assert client.get(root).status_code == 403
    listed = client.post(
        "/api/actions/list_projects", headers={"X-CSRF-Token": login.json()["csrf"]}, json={}
    ).json()
    assert {item["id"]: item["role"] for item in listed["items"]} == {project: "tester", other: "developer"}
    assert all(not item["can_read_secrets"] for item in listed["items"])
    issued = client.post(
        "/api/tokens",
        headers={"X-CSRF-Token": login.json()["csrf"]},
        json={"name": "Проверка групп", "scopes": ["projects:read"], "project_access": "all", "project_ids": []},
    )
    assert issued.status_code == 200
    bearer = {"Authorization": "Bearer " + issued.json()["token"]}
    client.cookies.clear()
    assert client.get(root, headers=bearer).status_code == 403
    projects = client.post("/api/actions/list_projects", headers=bearer, json={}).json()
    assert {item["id"] for item in projects["items"]} == {project, other}

    client.cookies.set("tc_session", admin_cookie)
    assert client.delete(f"{root}/{group}/members/{user.id}", headers=headers).status_code == 204
    client.cookies.clear()
    assert client.post("/api/actions/list_projects", headers=bearer, json={}).json()["items"] == []
    client.cookies.set("tc_session", user_cookie)
    assert (
        client.post(
            "/api/actions/list_projects", headers={"X-CSRF-Token": login.json()["csrf"]}, json={}
        ).json()["items"]
        == []
    )
