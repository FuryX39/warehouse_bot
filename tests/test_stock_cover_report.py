"""Срок остатка: количество из потребности и продажи за 30 дней."""

from __future__ import annotations

from datetime import date
from io import BytesIO

import pytest
from openpyxl import load_workbook

from app.catalog_repository import CatalogRepository
from app.crm_repository import CrmRepository
from app.product_demand_report import ProductDemandRow
from app.stock_by_warehouse_report import MISSING_NAME, WB_RF_WAREHOUSE
from app.stock_cover_report import (
    build_stock_cover_report,
    cover_days,
    cover_rows_from_demand,
    demand_units,
)


def _catalog(db_url: str) -> CatalogRepository:
    crm = CrmRepository(db_url)
    crm.init_schema()
    repo = CatalogRepository(db_url)
    repo.init_schema()
    return repo


def _raw_rows() -> list[dict]:
    return [
        {
            "vendorCode": "SS100",
            "warehouses": [
                {"warehouseName": "Коледино", "quantity": 40},
                {"warehouseName": WB_RF_WAREHOUSE, "quantity": 10},
            ],
        },
        {
            "vendorCode": "SS100",
            "techSize": "2",
            "warehouses": [{"warehouseName": WB_RF_WAREHOUSE, "quantity": 3}],
        },
        {
            "vendorCode": "NEW-SKU",
            "warehouses": [{"warehouseName": WB_RF_WAREHOUSE, "quantity": 7}],
        },
    ]


def test_demand_is_sixty_day_sales_minus_stock() -> None:
    assert demand_units(20, 13) == 7
    assert demand_units(0, 7) == -7
    assert demand_units(198, 0) == 198


def test_cover_days_uses_thirty_day_pace() -> None:
    assert cover_days(13, 10) == 39
    assert cover_days(0, 99) == 0
    assert cover_days(7, 0) is None
    assert cover_days(1, 31) == 0


def test_cover_rows_keep_zero_stock_and_sort_by_days() -> None:
    rows = cover_rows_from_demand(
        [
            ProductDemandRow("SS100", "Case", 13, 5, 18, 10, -8, 20, 2, 30, 12),
            ProductDemandRow("NEW-SKU", MISSING_NAME, 7, 0, 7, 0, -7, 0, -7, 0, -7),
            ProductDemandRow("ghost", MISSING_NAME, 0, 0, 0, 99, 99, 198, 198, 297, 297),
            ProductDemandRow("SS300", "CatalogOnly", 0, 0, 0, 0, 0, 0, 0, 0, 0),
        ],
        {"ss100": "https://img.example/ss100.jpg"},
    )
    assert [(row.sku, row.quantity, row.demand, row.days, row.image_url) for row in rows] == [
        ("ghost", 0, 198, 0, ""),
        ("SS300", 0, 0, 0, ""),
        ("SS100", 13, 7, 39, "https://img.example/ss100.jpg"),
        ("NEW-SKU", 7, -7, None, ""),
    ]


def test_stock_cover_report_wb(db_url: str) -> None:
    catalog = _catalog(db_url)
    catalog.create_product(
        {
            "name": "NanoGlass",
            "sku": "SS100",
            "code": "00100",
            "image_url": "https://img.example/ss100.jpg",
        }
    )
    catalog.create_product({"name": "CatalogOnly", "sku": "SS300", "code": "00300"})
    result = build_stock_cover_report(
        catalog,
        source="wb",
        wb_api_token="token",
        fetch_wb_raw=lambda _token: _raw_rows(),
        fetch_wb_in_transit=lambda _token: {"SS100": 5},
        fetch_wb_sales=lambda _token, _start, _end: {"SS100": 10, "ghost": 99},
        today=date(2026, 10, 28),
    )
    assert result.date_from == "2026-09-29"
    assert result.date_to == "2026-10-28"
    assert [
        (row.sku, row.name, row.quantity, row.sales_30, row.sales_60, row.demand, row.days, row.image_url)
        for row in result.rows
    ] == [
        ("ghost", MISSING_NAME, 0, 99, 198, 198, 0, ""),
        ("SS300", "CatalogOnly", 0, 0, 0, 0, 0, ""),
        ("SS100", "NanoGlass", 13, 10, 20, 7, 39, "https://img.example/ss100.jpg"),
        ("NEW-SKU", MISSING_NAME, 7, 0, 0, -7, None, ""),
    ]
    payload = result.to_api()
    assert payload["source"] == "wb"
    assert payload["sales_days"] == 30
    assert payload["rows"][1]["sku"] == "SS300"
    assert payload["rows"][1]["quantity"] == 0
    assert payload["rows"][2]["days"] == 39
    assert payload["rows"][2]["demand"] == 7
    assert payload["rows"][3]["days"] is None
    assert payload["rows"][3]["demand"] == -7

    book = load_workbook(BytesIO(result.workbook_bytes))
    sheet = book.active
    assert sheet.title == "Остатки"
    assert [cell.value for cell in sheet[1]][:2] == ["Источник", "Склады WB"]
    assert [cell.value for cell in sheet[7]] == [
        "Артикул",
        "Название",
        "Количество",
        "Потребность",
        "Хватит, дней",
    ]
    assert [cell.value for cell in sheet[8]] == ["ghost", MISSING_NAME, 0, 198, "0"]
    assert [cell.value for cell in sheet[9]] == ["SS300", "CatalogOnly", 0, 0, "0"]
    assert [cell.value for cell in sheet[10]] == ["SS100", "NanoGlass", 13, 7, "39"]
    assert [cell.value for cell in sheet[11]] == ["NEW-SKU", MISSING_NAME, 7, -7, "∞"]


def test_yandex_cover_is_not_implemented(db_url: str) -> None:
    catalog = _catalog(db_url)
    with pytest.raises(ValueError, match="Яндекса"):
        build_stock_cover_report(catalog, source="yandex", wb_api_token="token")
