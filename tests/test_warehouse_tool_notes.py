"""Заметки в доп. инструментах: сохранение и порядок полей."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.catalog_repository import CatalogRepository
from app.crm_repository import CrmRepository
from app.warehouse_permissions import full_access_permissions, normalize_permissions
from app.warehouse_users_repository import WarehouseUserRow
from app.web.warehouse_tools_routes import register_warehouse_tools_routes


def _repo(db_url: str) -> CatalogRepository:
    CrmRepository(db_url).init_schema()
    repo = CatalogRepository(db_url)
    repo.init_schema()
    return repo


def _user() -> WarehouseUserRow:
    return WarehouseUserRow(
        id=1,
        login="admin",
        display_name="Admin",
        group_id=None,
        group_name="",
        telegram_nick="",
        is_admin=True,
        is_active=True,
        permissions={},
        created_at_ts=0,
        updated_at_ts=0,
    )


def _client(db_url: str) -> TestClient:
    app = FastAPI()
    repo = _repo(db_url)

    def require_warehouse_user() -> WarehouseUserRow:
        return _user()

    register_warehouse_tools_routes(app, catalog_repo=repo, require_warehouse_user=require_warehouse_user)
    return TestClient(app)


def test_notes_nav_is_granted_with_other_tools() -> None:
    perms = normalize_permissions({"tools": ["scanner"]})
    assert "notes" in (perms.get("tools") or [])
    assert "notes" in full_access_permissions()["tools"]


def test_tool_notes_save_and_reorder(db_url: str) -> None:
    client = _client(db_url)
    empty = client.get("/api/warehouse/tools/notes")
    assert empty.status_code == 200
    assert empty.json()["items"] == []

    created = client.put(
        "/api/warehouse/tools/notes",
        json={"items": [{"body": "Вторая"}, {"body": "Первая"}]},
    )
    assert created.status_code == 200, created.text
    items = created.json()["items"]
    assert [row["body"] for row in items] == ["Вторая", "Первая"]
    first_id, second_id = items[0]["id"], items[1]["id"]

    reordered = client.put(
        "/api/warehouse/tools/notes",
        json={"items": [{"id": second_id, "body": "Первая"}, {"id": first_id, "body": "Вторая"}]},
    )
    assert reordered.status_code == 200
    bodies = [row["body"] for row in reordered.json()["items"]]
    assert bodies == ["Первая", "Вторая"]
    assert [row["id"] for row in reordered.json()["items"]] == [second_id, first_id]

    listed = client.get("/api/warehouse/tools/notes")
    assert [row["body"] for row in listed.json()["items"]] == ["Первая", "Вторая"]
