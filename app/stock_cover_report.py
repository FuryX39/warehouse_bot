"""Отчёт «Остатки товаров на складах»: срок, на который хватит остатка WB.

Берёт количество и продажи за 30 дней из отчёта «Потребность товаров».
Дней = количество × 30 / продажи за 30 дней. Если продаж нет, срок не ограничен.
Товары с нулевым остатком остаются в отчёте: срок у них 0 дней.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from datetime import date
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.catalog_repository import CatalogProduct, CatalogRepository
from app.product_demand_report import (
    FetchSalesFn,
    ProductDemandRow,
    build_product_demand_report,
)
from app.stock_by_warehouse_report import FetchInTransitFn, FetchRawFn

SALES_DAYS = 30
_HEADERS = ("Артикул", "Название", "Количество", "Потребность", "Хватит, дней")
SOURCES: tuple[dict[str, Any], ...] = (
    {"id": "wb", "title": "Склады WB", "implemented": True},
    {"id": "yandex", "title": "Склады Яндекса", "implemented": False},
)


@dataclass(frozen=True)
class StockCoverRow:
    sku: str
    name: str
    image_url: str
    quantity: int
    sales_30: int
    sales_60: int
    demand: int
    days: int | None


@dataclass(frozen=True)
class StockCoverResult:
    source_id: str
    source_title: str
    warehouse_title: str
    date_from: str
    date_to: str
    rows: list[StockCoverRow]
    workbook_bytes: bytes
    filename: str

    def to_api(self) -> dict[str, Any]:
        return {
            "source": self.source_id,
            "source_title": self.source_title,
            "warehouse": self.warehouse_title,
            "date_from": self.date_from,
            "date_to": self.date_to,
            "sales_days": SALES_DAYS,
            "rows": [
                {
                    "sku": row.sku,
                    "name": row.name,
                    "image_url": row.image_url,
                    "quantity": row.quantity,
                    "sales_30": row.sales_30,
                    "sales_60": row.sales_60,
                    "demand": row.demand,
                    "days": row.days,
                }
                for row in self.rows
            ],
        }


def source_meta() -> list[dict[str, Any]]:
    return [dict(item) for item in SOURCES]


def demand_units(sales_60: int, quantity: int) -> int:
    """Сколько товара нужно: продажи за 60 дней минус остаток."""
    return int(sales_60) - max(0, int(quantity))


def cover_days(quantity: int, sales_30: int, *, period_days: int = SALES_DAYS) -> int | None:
    """Сколько целых дней хватит остатка при темпе продаж за период.

    None — продаж не было, срок не ограничен.
    """
    qty = max(0, int(quantity))
    sales = max(0, int(sales_30))
    window = max(1, int(period_days))
    if sales <= 0:
        return None if qty > 0 else 0
    return (qty * window) // sales


def _excel_safe_text(value: object) -> str:
    text = str(value or "")
    return "".join(ch for ch in text if ord(ch) >= 32 or ch in "\t\n\r")


def _days_label(days: int | None) -> str:
    if days is None:
        return "∞"
    return str(int(days))


def _images_by_sku(catalog_repo: CatalogRepository) -> dict[str, str]:
    out: dict[str, str] = {}
    with Session(catalog_repo.engine) as session:
        rows = session.execute(select(CatalogProduct.sku, CatalogProduct.image_url)).all()
    for sku, image in rows:
        key = str(sku or "").strip().casefold()
        url = str(image or "").strip()
        if key and url:
            out[key] = url
    return out


def cover_rows_from_demand(
    rows: list[ProductDemandRow],
    images_by_sku: dict[str, str] | None = None,
) -> list[StockCoverRow]:
    images = images_by_sku or {}
    out: list[StockCoverRow] = []
    for row in rows:
        quantity = int(row.quantity)
        sales = int(row.sales_30)
        sales_60 = int(row.sales_60)
        days = cover_days(quantity, sales)
        out.append(
            StockCoverRow(
                sku=str(row.sku or "").strip(),
                name=str(row.name or "").strip(),
                image_url=images.get(str(row.sku or "").strip().casefold(), ""),
                quantity=quantity,
                sales_30=sales,
                sales_60=sales_60,
                demand=demand_units(sales_60, quantity),
                days=days,
            )
        )
    out.sort(
        key=lambda item: (
            item.days is None,
            item.days if item.days is not None else 0,
            item.sku.casefold(),
        )
    )
    return out


def build_cover_workbook(
    rows: list[StockCoverRow],
    *,
    source_title: str,
    warehouse_title: str,
    date_from: str,
    date_to: str,
) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Остатки"
    header_font = Font(bold=True)
    header_fill = PatternFill("solid", fgColor="E8EEF4")
    thin = Border(
        left=Side(style="thin", color="D8DEE9"),
        right=Side(style="thin", color="D8DEE9"),
        top=Side(style="thin", color="D8DEE9"),
        bottom=Side(style="thin", color="D8DEE9"),
    )
    ncols = len(_HEADERS)
    ws.append(["Источник", _excel_safe_text(source_title)])
    ws.append(["Склад", _excel_safe_text(warehouse_title)])
    ws.append(["Продажи за 30 дней", f"{date_from} — {date_to}"])
    ws.append(
        [
            "Потребность",
            "Продажи за 60 дней минус количество. Положительное число — сколько товара нужно.",
        ]
    )
    ws.append(
        [
            "Срок",
            "Хватит, дней = количество × 30 / продажи за 30 дней. ∞ — продаж за период нет.",
        ]
    )
    ws.append([])
    ws.append(list(_HEADERS))
    header_row = ws.max_row
    for col in range(1, ncols + 1):
        cell = ws.cell(row=header_row, column=col)
        cell.font = header_font
        cell.fill = header_fill
        cell.border = thin
        cell.alignment = Alignment(wrap_text=True, horizontal="center", vertical="center")
    for row in rows:
        ws.append(
            [
                _excel_safe_text(row.sku),
                _excel_safe_text(row.name),
                int(row.quantity),
                int(row.demand),
                _days_label(row.days),
            ]
        )
        excel_row = ws.max_row
        for col in range(1, ncols + 1):
            ws.cell(row=excel_row, column=col).border = thin
        for col in (3, 4, 5):
            ws.cell(row=excel_row, column=col).alignment = Alignment(horizontal="right")
    ws.column_dimensions[get_column_letter(1)].width = 22
    ws.column_dimensions[get_column_letter(2)].width = 56
    ws.column_dimensions[get_column_letter(3)].width = 16
    ws.column_dimensions[get_column_letter(4)].width = 16
    ws.column_dimensions[get_column_letter(5)].width = 16
    last_data_row = max(header_row, len(rows) + header_row)
    ws.auto_filter.ref = f"A{header_row}:{get_column_letter(ncols)}{last_data_row}"
    ws.freeze_panes = f"A{header_row + 1}"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_stock_cover_report(
    catalog_repo: CatalogRepository,
    *,
    source: str,
    wb_api_token: str = "",
    fetch_wb_raw: FetchRawFn | None = None,
    fetch_wb_in_transit: FetchInTransitFn | None = None,
    fetch_wb_sales: FetchSalesFn | None = None,
    today: date | None = None,
    with_workbook: bool = True,
) -> StockCoverResult:
    source_id = str(source or "").strip().lower()
    known = {item["id"] for item in SOURCES}
    if source_id not in known:
        raise ValueError("Источник должен быть одним из: Склады WB, Склады Яндекса")
    if source_id != "wb":
        raise ValueError("Склады Яндекса пока не поддерживаются")
    demand = build_product_demand_report(
        catalog_repo,
        source=source_id,
        wb_api_token=wb_api_token,
        fetch_wb_raw=fetch_wb_raw,
        fetch_wb_in_transit=fetch_wb_in_transit,
        fetch_wb_sales=fetch_wb_sales,
        today=today,
        with_workbook=False,
    )
    rows = cover_rows_from_demand(demand.rows, _images_by_sku(catalog_repo))
    workbook = b""
    if with_workbook:
        workbook = build_cover_workbook(
            rows,
            source_title=demand.source_title,
            warehouse_title=demand.warehouse_title,
            date_from=demand.date_from,
            date_to=demand.date_to,
        )
    return StockCoverResult(
        source_id=demand.source_id,
        source_title=demand.source_title,
        warehouse_title=demand.warehouse_title,
        date_from=demand.date_from,
        date_to=demand.date_to,
        rows=rows,
        workbook_bytes=workbook,
        filename="ostatki_sklady_wb.xlsx",
    )
