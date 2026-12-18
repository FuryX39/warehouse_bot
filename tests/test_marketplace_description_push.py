"""Отправка описания карточки на маркетплейсы."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.adapters.wildberries import wb_card_description_payload
from app.catalog_repository import CatalogRepository
from app.crm_repository import CrmRepository
from app.marketplace_card_description import push_description
from app.warehouse_users_repository import WarehouseUserRow
from app.web.warehouse_catalog_routes import register_warehouse_catalog_routes


class _Adapter:
    def __init__(self, *, configured: bool = True, detail: str = "Описание обновлено", fail: str = "") -> None:
        self.configured = configured
        self.detail = detail
        self.fail = fail
        self.calls: list[tuple[str, str]] = []

    def is_configured(self) -> bool:
        return self.configured

    def update_card_description(self, sku: str, description: str) -> str:
        self.calls.append((sku, description))
        if self.fail:
            raise ValueError(self.fail)
        return self.detail

    def update_offer_description(self, sku: str, description: str) -> str:
        return self.update_card_description(sku, description)


def test_wb_payload_keeps_card_and_replaces_description() -> None:
    payload = wb_card_description_payload(
        {
            "nmID": 10,
            "vendorCode": "SS1",
            "brand": "Shine",
            "title": "Шампунь",
            "description": "старое",
            "photos": ["http://img"],
            "video": "http://video",
            "dimensions": {"length": 10, "width": 5, "height": 3, "weightBrutto": 0.4, "isValid": True},
            "characteristics": [{"id": 7, "name": "Цвет", "value": ["синий"]}],
            "sizes": [{"chrtID": 3, "techSize": "0", "wbSize": "", "skus": ["460"], "price": 100}],
            "documents": [{"name": "cert"}],
        },
        "новое описание",
    )
    assert payload["description"] == "новое описание"
    assert payload["nmID"] == 10
    assert payload["title"] == "Шампунь"
    assert payload["dimensions"] == {"length": 10, "width": 5, "height": 3, "weightBrutto": 0.4}
    assert payload["characteristics"] == [{"id": 7, "value": ["синий"]}]
    assert payload["sizes"] == [{"techSize": "0", "wbSize": "", "skus": ["460"], "chrtID": 3}]
    assert payload["documents"] == [{"name": "cert"}]
    assert "photos" not in payload
    assert "price" not in payload["sizes"][0]


def test_wb_payload_refuses_card_without_sizes() -> None:
    try:
        wb_card_description_payload({"nmID": 1, "vendorCode": "SS1", "sizes": []}, "текст")
    except ValueError as exc:
        assert "размеров" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_push_reports_each_marketplace() -> None:
    wb = _Adapter()
    ozon = _Adapter(fail="Карточка Ozon с артикулом SS1 не найдена")
    ym = _Adapter(configured=False)
    results = push_description(
        sku="SS1",
        description="текст",
        marketplaces=["wildberries", "ozon", "yandex"],
        adapters={"wildberries": wb, "ozon": ozon, "yandex": ym},
    )
    assert [item["ok"] for item in results] == [True, False, False]
    assert wb.calls == [("SS1", "текст")]
    assert "не найдена" in results[1]["detail"]
    assert "не настроен" in results[2]["detail"]


def _client(db_url: str, adapters: dict) -> tuple[TestClient, CatalogRepository]:
    crm = CrmRepository(db_url)
    crm.init_schema()
    repo = CatalogRepository(db_url)
    repo.init_schema()
    app = FastAPI()

    def require_warehouse_user() -> WarehouseUserRow:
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

    register_warehouse_catalog_routes(
        app,
        repo,
        require_warehouse_user,
        marketplace_adapters=adapters,
    )
    return TestClient(app), repo


def test_push_route_saves_description_and_calls_marketplaces(db_url: str) -> None:
    wb = _Adapter()
    ozon = _Adapter(detail="Задание принято")
    client, repo = _client(db_url, {"wildberries": wb, "ozon": ozon, "yandex": _Adapter()})
    product = repo.create_product(
        {
            "name": "Шампунь",
            "sku": "SS1",
            "code": "10001",
            "description": "было",
            "is_kit": False,
        }
    )
    response = client.post(
        f"/api/warehouse/catalog/products/{product.id}/description/push",
        json={"marketplaces": ["wildberries", "ozon"], "description": "  новое описание  "},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert [item["marketplace"] for item in body["results"]] == ["wildberries", "ozon"]
    assert wb.calls == [("SS1", "новое описание")]
    saved = repo.get_product(product.id)
    assert saved is not None
    assert saved.description == "новое описание"
    assert saved.name == "Шампунь"
    assert saved.sku == "SS1"


def test_push_route_rejects_empty_description(db_url: str) -> None:
    client, repo = _client(db_url, {})
    product = repo.create_product(
        {"name": "Шампунь", "sku": "SS1", "code": "10001", "description": "было", "is_kit": False}
    )
    response = client.post(
        f"/api/warehouse/catalog/products/{product.id}/description/push",
        json={"marketplaces": "all", "description": "   "},
    )
    assert response.status_code == 400
    saved = repo.get_product(product.id)
    assert saved is not None
    assert saved.description == "было"
