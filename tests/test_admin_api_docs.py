"""Документация API в админ-панели: каталог методов и навигация."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.warehouse_permissions import filter_nav_for_user
from app.warehouse_users_repository import WarehouseUserRow
from app.web.api_catalog import build_api_docs, build_desktop_docs_app, collect_routes
from app.web.warehouse_admin_routes import register_warehouse_admin_routes


def _settings() -> Settings:
    return Settings(
        telegram_bot_token="t",
        db_url="postgresql+psycopg://x:x@127.0.0.1/x",
        movement_db_url="postgresql+psycopg://x:x@127.0.0.1/x",
        api_host="127.0.0.1",
        api_port=8766,
        warehouse_tasks_api_token="task-token",
    )


def _admin() -> WarehouseUserRow:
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


def test_admin_nav_includes_api_only_for_admin() -> None:
    admin_nav = filter_nav_for_user(is_admin=True, permissions={})
    admin_tab = next(section for section in admin_nav if section["id"] == "admin")
    assert any(item["id"] == "api" for item in admin_tab["items"])
    staff_nav = filter_nav_for_user(is_admin=False, permissions={"warehouse": ["stock"]})
    assert all(section["id"] != "admin" for section in staff_nav)


def test_desktop_docs_app_has_packer_and_task_routes() -> None:
    paths = {(row["method"], row["path"]) for row in collect_routes(build_desktop_docs_app(), source="desktop")}
    assert ("GET", "/api/v1/fbs-packing/my") in paths
    assert ("POST", "/api/v1/fbs-packing/jobs/{job_id}/scan-product") in paths
    assert ("GET", "/api/v1/tasks") in paths
    assert ("GET", "/api/v1/fbo-sheet-packing/my") in paths
    assert ("GET", "/api/v1/yandex-fbo-packing/my") in paths


def test_build_api_docs_lists_login_and_warehouse_session() -> None:
    app = FastAPI()

    @app.get("/api/warehouse/session")
    async def session() -> dict:
        """Текущий пользователь панели."""
        return {}

    docs = build_api_docs(app, _settings())
    pairs = {(row["method"], row["path"]) for group in docs["groups"] for row in group["items"]}
    assert ("POST", "/api/v1/login") in pairs
    assert ("GET", "/api/v1/fbs-packing/my") in pairs
    assert ("GET", "/api/warehouse/session") in pairs
    assert docs["desktop_base_url"] == "http://127.0.0.1:8766"
    assert docs["tasks_bearer_configured"] is True
    assert docs["stats"]["desktop"] >= 20
    assert docs["stats"]["total"] >= docs["stats"]["desktop"]


def test_admin_api_docs_http() -> None:
    app = FastAPI()

    @app.get("/api/warehouse/ping")
    async def ping() -> dict:
        """Проверка панели."""
        return {"ok": True}

    def require_admin() -> WarehouseUserRow:
        return _admin()

    register_warehouse_admin_routes(app, require_admin, _settings())
    client = TestClient(app)
    resp = client.get("/api/warehouse/admin/api-docs")
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    paths = [item["path"] for group in payload["groups"] for item in group["items"]]
    assert "/api/v1/login" in paths
    assert "/api/warehouse/ping" in paths
    assert "/api/warehouse/admin/api-docs" in paths
