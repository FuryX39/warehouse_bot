"""FBO WB new: Excel кабинета, печать ШК, присвоение товара, выгрузка грузомест."""

from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from pypdf import PdfReader
from reportlab.pdfgen import canvas

from app.catalog_repository import CatalogRepository
from app.crm_repository import CrmRepository
from app.fbs_packing_service import CIS_REQUIRED_ERROR
from app.marking.cis import remap_jcuken_to_qwerty
from app.warehouse_users_repository import WarehouseUserRow
from app.wb_fbo_sheet_repository import (
    BOX_ASSIGNED,
    BOX_PRINTED,
    WbFboSheetProductRow,
    WbFboSheetRepository,
    _sku_progress,
)
from app.wb_fbo_sheet_xlsx import fill_boxes_xlsx, parse_boxes_xlsx, parse_goods_xlsx
from app.web.warehouse_tasks_api_auth import TasksApiActor
from app.web.warehouse_wb_fbo_sheet_routes import register_warehouse_wb_fbo_sheet_routes

_GOODS_ROWS = (
    ("4673746970607", 750, "SS958"),
    ("4673746971086", 700, "SS959"),
    ("4673746971437", 700, "SS960"),
    ("4673746971475", 700, "SS961"),
)


def _workbook_bytes(rows: list[list[object]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _goods_xlsx() -> bytes:
    return _workbook_bytes(
        [["Баркод", "Количество, шт", "Артикул поставщика"], *[list(item) for item in _GOODS_ROWS]]
    )


def _boxes_xlsx(*, count: int = 50) -> bytes:
    rows: list[list[object]] = [
        [
            "Баркод товара",
            "Кол-во товаров",
            "ШК короба",
            "Срок годности",
            "ШК короба для печати в стороннем сервисе",
        ]
    ]
    for index in range(count):
        box_id = str(4662171 + index)
        rows.append(["", 0, box_id, "", f"$Ts;0;0;1;box{index};TAS"])
    return _workbook_bytes(rows)


def _qr_pdf() -> bytes:
    from app.pdf_fonts import get_pdf_label_fonts

    regular, _bold = get_pdf_label_fonts()
    buf = BytesIO()
    pdf = canvas.Canvas(buf, pagesize=(500, 700))
    pdf.setFont(regular, 11)
    lines = [
        "Тип поставки: Монопаллета",
        "9 шт паллет",
        "WB-GI-28734 1284",
        "№ поставки: 41505518",
        "Плановая дата: 11.10.26",
        "Пункт отгрузки: СЦ Коледино 2",
        'Продавец: ООО "ШАЙН СИСТЕМС"',
    ]
    for index, line in enumerate(lines):
        pdf.drawString(20, 650 - index * 30, line)
    pdf.save()
    return buf.getvalue()


def test_sku_progress_done_over_pending() -> None:
    def row(sku: str, plan: int, assigned: int, pid: int = 1) -> WbFboSheetProductRow:
        return WbFboSheetProductRow(
            id=pid,
            job_id=1,
            seq=pid,
            barcode=f"b{pid}",
            sku=sku,
            name="",
            product_id=None,
            qty_plan=plan,
            qty_assigned=assigned,
        )

    assert _sku_progress([row("A", 10, 0), row("B", 5, 0, 2)]) == (0, 2)
    assert _sku_progress([row("A", 10, 10), row("B", 5, 1, 2)]) == (1, 1)
    assert _sku_progress([row("A", 10, 4), row("A", 5, 11, 2)]) == (1, 0)
    assert _sku_progress([row("A", 10, 4), row("A", 5, 5, 2)]) == (0, 1)


def test_sku_progress_marks_sku_done_when_plan_filled(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    client, packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    goods = _workbook_bytes(
        [
            ["Баркод", "Количество, шт", "Артикул поставщика"],
            ["4673746970607", 10, "SS958"],
            ["4673746971086", 20, "SS959"],
        ]
    )
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": ("goods.xlsx", goods, xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=1), xlsx_type),
        },
    )
    assert created.status_code == 200, created.text
    job = created.json()["job"]
    assert job["sku_done"] == 0
    assert job["sku_pending"] == 2
    job_id = job["id"]
    printed = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 1},
    )
    assert printed.status_code == 200, printed.text
    cargo_id = printed.json()["boxes"][0]["box_id"]
    assigned = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": cargo_id,
            "product_barcode": "4673746970607",
            "quantity": 10,
        },
    )
    assert assigned.status_code == 200, assigned.text
    stored = packing.get_job(job_id)
    assert stored is not None
    assert stored.sku_done == 1
    assert stored.sku_pending == 1
    mine = client.get("/api/v1/fbo-sheet-packing/my")
    assert mine.status_code == 200, mine.text
    row = mine.json()["jobs"][0]
    assert row["supply_id"] == "41505518"
    assert row["supply_type"] == "Монопаллет"
    assert row["sku_done"] == 1
    assert row["sku_pending"] == 1


def test_parse_example_wb_tables() -> None:
    goods = parse_goods_xlsx(_goods_xlsx())
    boxes = parse_boxes_xlsx(_boxes_xlsx())
    assert [item.barcode for item in goods] == [
        "4673746970607",
        "4673746971086",
        "4673746971437",
        "4673746971475",
    ]
    assert goods[0].qty == 750
    assert goods[0].sku == "SS958"
    assert len(boxes) == 50
    assert boxes[0].box_id == "4662171"
    assert boxes[0].package_code.startswith("$Ts;")
    assert boxes[0].product_barcode == ""
    assert boxes[0].qty == 0


def test_fill_boxes_xlsx_writes_product_and_qty() -> None:
    original = _boxes_xlsx()
    boxes = parse_boxes_xlsx(original)
    filled = fill_boxes_xlsx(
        original,
        [
            {
                "box_id": boxes[0].box_id,
                "product_barcode": "4673746970607",
                "item_qty": 100,
            }
        ],
    )
    parsed = parse_boxes_xlsx(filled)
    assert parsed[0].product_barcode == "4673746970607"
    assert parsed[0].qty == 100
    assert parsed[0].expiry == ""
    assert parsed[1].product_barcode == ""
    assert parsed[1].qty == 0
    assert parsed[0].package_code == boxes[0].package_code

    orig_wb = load_workbook(BytesIO(original), data_only=True)
    filled_wb = load_workbook(BytesIO(filled), data_only=True)
    try:
        orig_headers = [str(item or "") for item in next(orig_wb.active.iter_rows(min_row=1, max_row=1, values_only=True))]
        filled_headers = [str(item or "") for item in next(filled_wb.active.iter_rows(min_row=1, max_row=1, values_only=True))]
        box_idx = orig_headers.index("ШК короба")
        assert orig_headers[0] == "Баркод товара"
        assert filled_headers[box_idx] == "ШК короба"
        assert filled_headers[box_idx + 1] == "Факт шк"
        assert filled_headers[: box_idx + 1] == orig_headers[: box_idx + 1]
        assert filled_headers[box_idx + 2 :] == orig_headers[box_idx + 1 :]
        fact_col = filled_headers.index("Факт шк") + 1
        orig_col = filled_headers.index("Баркод товара") + 1
        assert filled_wb.active.cell(2, orig_col).value == "4673746970607"
        assert filled_wb.active.cell(2, fact_col).value == "4673746970607"
    finally:
        orig_wb.close()
        filled_wb.close()


def _catalog(db_url: str) -> CatalogRepository:
    crm = CrmRepository(db_url)
    crm.init_schema()
    repo = CatalogRepository(db_url)
    repo.init_schema()
    repo.create_product(
        {
            "name": "SS958",
            "sku": "SS958",
            "code": "00081",
            "is_kit": False,
            "barcodes": [{"barcode": "4673746970607", "label": "", "group": ""}],
            "boxes": [{"barcode": "BOX-SS958-100", "quantity": 100}],
            "components": [],
        }
    )
    repo.create_product(
        {
            "name": "SS959",
            "sku": "SS959",
            "code": "00082",
            "is_kit": False,
            "barcodes": [{"barcode": "4673746971086", "label": "", "group": ""}],
            "boxes": [{"barcode": "BOX-SS959-50", "quantity": 50}],
            "components": [],
        }
    )
    return repo


def _packer() -> WarehouseUserRow:
    return WarehouseUserRow(
        id=7,
        login="packer",
        display_name="packer",
        group_id=None,
        group_name="",
        telegram_nick="",
        is_admin=False,
        is_active=True,
        permissions={},
        created_at_ts=0,
        updated_at_ts=0,
    )


def _client(db_url: str, tmp_path, catalog: CatalogRepository):
    packing = WbFboSheetRepository(db_url, files_data_dir=tmp_path / "wb_fbo_sheet")
    packing.init_schema()
    packer = _packer()
    app = FastAPI()
    register_warehouse_wb_fbo_sheet_routes(
        app,
        packing,
        catalog,
        SimpleNamespace(list_assignee_picker=lambda: [{"id": 7, "display_name": "packer"}]),
        lambda: packer,
        lambda: TasksApiActor(user=packer, via_api_token=False),
        include_manager=True,
        packer_prefixes=("/api/v1/fbo-sheet-packing",),
    )
    return TestClient(app), packing


def test_create_print_assign_and_download_boxes_xlsx(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    client, packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]", "supply_id": "41357389", "transfer_number": " ПР-15 "},
        files={
            "goods": ("goods.xlsx", _goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(), xlsx_type),
        },
    )
    assert created.status_code == 200, created.text
    job = created.json()["job"]
    assert job["pcs_plan"] == 2850
    assert job["box_total"] == 50
    assert job["box_assigned"] == 0
    assert job["sku_done"] == 0
    assert job["sku_pending"] == 4
    assert job["supply_id"] == "41505518"
    assert job["warehouse_name"] == "СЦ Коледино 2"
    assert job["supply_type"] == "Монопаллет"
    assert job["transfer_number"] == "ПР-15"
    mine = client.get("/api/v1/fbo-sheet-packing/my")
    assert mine.status_code == 200, mine.text
    packer_job = mine.json()["jobs"][0]
    assert packer_job["supply_type"] == "Монопаллет"
    assert packer_job["transfer_number"] == "ПР-15"
    assert job["source_pallet_count"] == 9
    assert job["has_supply_qr"] is True
    job_id = job["id"]

    qr = client.get(f"/api/v1/fbo-sheet-packing/jobs/{job_id}/supply-qr.pdf")
    assert qr.status_code == 200
    assert qr.content.startswith(b"%PDF")

    default_sheets = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/pallet-sheets.pdf",
        json={},
    )
    assert default_sheets.status_code == 200, default_sheets.text
    default_reader = PdfReader(BytesIO(default_sheets.content))
    assert len(default_reader.pages) == 9
    default_text = default_reader.pages[0].extract_text() or ""
    assert "Упаковочный лист" in default_text
    assert "Количество паллет в поставке –" in default_text

    selected_sheets = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/pallet-sheets.pdf",
        json={"print_count": 2, "pallet_total": 9},
    )
    assert selected_sheets.status_code == 200, selected_sheets.text
    selected_reader = PdfReader(BytesIO(selected_sheets.content))
    assert len(selected_reader.pages) == 2
    selected_text = selected_reader.pages[1].extract_text() or ""
    assert "Количество паллет в поставке –" in selected_text and "9" in selected_text

    printed = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 2},
    )
    assert printed.status_code == 200, printed.text
    assert len(printed.json()["boxes"]) == 2
    assert printed.json()["boxes"][0]["status"] == BOX_PRINTED
    assert printed.json()["pdf_base64"]
    first_box = printed.json()["boxes"][0]["box_id"]
    second_box = printed.json()["boxes"][1]["box_id"]

    resolved = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/resolve",
        json={"barcode": "BOX-SS958-100"},
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["kind"] == "product"
    assert resolved.json()["suggested_qty"] == 100
    assert resolved.json()["product"]["barcode"] == "4673746970607"

    assigned = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": first_box,
            "product_barcode": "4673746970607",
            "quantity": 100,
        },
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["box"]["status"] == BOX_ASSIGNED
    assert assigned.json()["qty_warning"] == ""

    leftover = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": second_box,
            "product_barcode": "4673746970607",
            "quantity": 37,
        },
    )
    assert leftover.status_code == 200, leftover.text
    assert leftover.json()["box"]["pallet_human_id"] in ("", None)
    assert "37 товара" in leftover.json()["qty_warning"]
    assert "грузоместе" in leftover.json()["qty_warning"]

    downloaded = client.get(f"/api/warehouse/marketplaces/wb-fbo-new/jobs/{job_id}/boxes.xlsx")
    assert downloaded.status_code == 200
    parsed = parse_boxes_xlsx(downloaded.content)
    by_id = {item.box_id: item for item in parsed}
    assert by_id[first_box].product_barcode == "4673746970607"
    assert by_id[first_box].qty == 100
    assert by_id[first_box].expiry == ""
    assert by_id[second_box].qty == 37
    empty = [item for item in parsed if not item.product_barcode]
    assert len(empty) == 48
    stored = packing.get_job(job_id)
    assert stored is not None
    assert stored.pcs_assigned == 137
    assert stored.sku_done == 0
    assert stored.sku_pending == 4


def test_print_boxes_all_free_includes_already_printed(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    client, packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": ("goods.xlsx", _goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=3), xlsx_type),
        },
    )
    assert created.status_code == 200, created.text
    job_id = created.json()["job"]["id"]

    first = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 2},
    )
    assert first.status_code == 200, first.text
    first_ids = {box["id"] for box in first.json()["boxes"]}
    assert len(first_ids) == 2

    # По умолчанию — только ещё не печатавшиеся.
    only_new = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 5},
    )
    assert only_new.status_code == 200, only_new.text
    assert len(only_new.json()["boxes"]) == 1
    assert only_new.json()["boxes"][0]["id"] not in first_ids

    empty_new = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 1},
    )
    assert empty_new.status_code == 400
    assert "не печатавшихся" in empty_new.json()["detail"]

    # all_free: все без товара, включая уже печатавшиеся ШК.
    free = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 5, "all_free": True},
    )
    assert free.status_code == 200, free.text
    free_ids = {box["id"] for box in free.json()["boxes"]}
    assert len(free_ids) == 3
    assert first_ids.issubset(free_ids)
    assert all(box["status"] == BOX_PRINTED for box in free.json()["boxes"])


def test_parse_mixed_articles_same_cargo_place() -> None:
    content = _workbook_bytes(
        [
            [
                "Баркод товара",
                "Кол-во товаров",
                "ШК короба",
                "Срок годности",
                "ШК короба для печати в стороннем сервисе",
            ],
            ["4673746970607", 10, "4662171", "", "$Ts;0;0;1;box0;TAS"],
            ["4673746971086", 20, "4662171", "", "$Ts;0;0;1;box0;TAS"],
        ]
    )
    parsed = parse_boxes_xlsx(content)
    assert len(parsed) == 2
    assert parsed[0].box_id == parsed[1].box_id == "4662171"
    assert parsed[0].package_code == parsed[1].package_code
    assert {item.product_barcode: item.qty for item in parsed} == {
        "4673746970607": 10,
        "4673746971086": 20,
    }


def test_parse_rejects_same_box_different_package_code() -> None:
    content = _workbook_bytes(
        [
            [
                "Баркод товара",
                "Кол-во товаров",
                "ШК короба",
                "Срок годности",
                "ШК короба для печати в стороннем сервисе",
            ],
            ["4673746970607", 10, "4662171", "", "$Ts;0;0;1;box0;TAS"],
            ["4673746971086", 20, "4662171", "", "$Ts;0;0;1;box1;TAS"],
        ]
    )
    with pytest.raises(ValueError, match="другим кодом печати"):
        parse_boxes_xlsx(content)


def test_fill_boxes_xlsx_mixed_articles_same_cargo() -> None:
    original = _boxes_xlsx(count=3)
    boxes = parse_boxes_xlsx(original)
    filled = fill_boxes_xlsx(
        original,
        [
            {
                "box_id": boxes[0].box_id,
                "product_barcode": "4673746970607",
                "item_qty": 10,
            },
            {
                "box_id": boxes[0].box_id,
                "product_barcode": "4673746971086",
                "item_qty": 20,
            },
        ],
    )
    parsed = parse_boxes_xlsx(filled)
    same = [item for item in parsed if item.box_id == boxes[0].box_id]
    assert len(same) == 2
    assert {(item.product_barcode, item.qty) for item in same} == {
        ("4673746970607", 10),
        ("4673746971086", 20),
    }
    assert same[0].package_code == same[1].package_code == boxes[0].package_code
    assert len(parsed) == 4


def test_fill_boxes_xlsx_writes_expiry() -> None:
    original = _boxes_xlsx(count=2)
    boxes = parse_boxes_xlsx(original)
    filled = fill_boxes_xlsx(
        original,
        [
            {
                "box_id": boxes[0].box_id,
                "product_barcode": "4673746970607",
                "item_qty": 10,
                "expiry": "17.09.2029",
            }
        ],
    )
    parsed = parse_boxes_xlsx(filled)
    assert parsed[0].expiry == "17.09.2029"
    assert parsed[1].expiry == ""


def _enable_shelf_life(catalog: CatalogRepository, barcode: str, *, years: int = 3) -> None:
    product = catalog.find_product_by_barcode(barcode)
    assert product is not None
    catalog.update_product(
        product.id,
        {
            "name": product.name,
            "sku": product.sku,
            "code": product.code,
            "is_kit": False,
            "has_shelf_life": True,
            "shelf_life_years": years,
            "components": [],
        },
    )


def test_assign_ignores_production_date_without_shelf_life(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    client, packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": ("goods.xlsx", _goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=2), xlsx_type),
        },
    )
    assert created.status_code == 200, created.text
    job_id = created.json()["job"]["id"]
    printed = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 1},
    )
    cargo_id = printed.json()["boxes"][0]["box_id"]
    assigned = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": cargo_id,
            "product_barcode": "4673746970607",
            "quantity": 10,
            "production_date": "2026-09-17",
        },
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["box"]["items"][0]["expiry"] == ""
    downloaded = client.get(f"/api/warehouse/marketplaces/wb-fbo-new/jobs/{job_id}/boxes.xlsx")
    parsed = parse_boxes_xlsx(downloaded.content)
    row = next(item for item in parsed if item.box_id == cargo_id)
    assert row.expiry == ""
    assert packing.get_job(job_id) is not None


def test_assign_requires_and_writes_expiry_when_shelf_life(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    _enable_shelf_life(catalog, "4673746970607", years=3)
    client, packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": ("goods.xlsx", _goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=2), xlsx_type),
        },
    )
    assert created.status_code == 200, created.text
    job_id = created.json()["job"]["id"]
    printed = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 1},
    )
    cargo_id = printed.json()["boxes"][0]["box_id"]
    missing = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": cargo_id,
            "product_barcode": "4673746970607",
            "quantity": 10,
        },
    )
    assert missing.status_code == 400, missing.text
    assert "дату производства" in missing.json()["detail"]
    resolved = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/resolve",
        json={"barcode": "4673746970607"},
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["product"]["has_shelf_life"] is True
    assert resolved.json()["product"]["shelf_life_years"] == 3
    assigned = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": cargo_id,
            "product_barcode": "4673746970607",
            "quantity": 10,
            "production_date": "17.09.2026",
        },
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["box"]["items"][0]["expiry"] == "17.09.2029"
    downloaded = client.get(f"/api/warehouse/marketplaces/wb-fbo-new/jobs/{job_id}/boxes.xlsx")
    parsed = parse_boxes_xlsx(downloaded.content)
    row = next(item for item in parsed if item.box_id == cargo_id)
    assert row.expiry == "17.09.2029"
    assert packing.get_job(job_id, include_lines=True).pcs_assigned == 10


def test_assign_reuses_sku_expiry_and_rewrites_on_new_date(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    _enable_shelf_life(catalog, "4673746970607", years=3)
    _enable_shelf_life(catalog, "4673746971086", years=3)
    client, packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": ("goods.xlsx", _goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=4), xlsx_type),
        },
    )
    assert created.status_code == 200, created.text
    job_id = created.json()["job"]["id"]
    printed = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 3},
    )
    assert printed.status_code == 200, printed.text
    first_id, second_id, third_id = [box["box_id"] for box in printed.json()["boxes"]]
    first = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": first_id,
            "product_barcode": "4673746970607",
            "quantity": 10,
            "production_date": "17.09.2026",
        },
    )
    assert first.status_code == 200, first.text
    other = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": first_id,
            "product_barcode": "4673746971086",
            "quantity": 5,
            "production_date": "01.01.2024",
        },
    )
    assert other.status_code == 200, other.text
    reused = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": second_id,
            "product_barcode": "4673746970607",
            "quantity": 10,
        },
    )
    assert reused.status_code == 200, reused.text
    rewritten = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": third_id,
            "product_barcode": "4673746970607",
            "quantity": 10,
            "production_date": "17.09.2025",
        },
    )
    assert rewritten.status_code == 200, rewritten.text

    downloaded = client.get(f"/api/warehouse/marketplaces/wb-fbo-new/jobs/{job_id}/boxes.xlsx")
    parsed = parse_boxes_xlsx(downloaded.content)
    by_id = {}
    for item in parsed:
        by_id.setdefault(item.box_id, []).append(item)
    first_rows = {row.product_barcode: row.expiry for row in by_id[first_id]}
    assert first_rows["4673746970607"] == "17.09.2028"
    assert first_rows["4673746971086"] == "01.01.2027"
    assert by_id[second_id][0].expiry == "17.09.2028"
    assert by_id[third_id][0].expiry == "17.09.2028"
    assert packing.get_job(job_id) is not None


def test_assign_multiple_skus_to_one_cargo_place(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    client, packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]", "supply_id": "41357389"},
        files={
            "goods": ("goods.xlsx", _goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=3), xlsx_type),
        },
    )
    assert created.status_code == 200, created.text
    job_id = created.json()["job"]["id"]
    printed = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 1},
    )
    assert printed.status_code == 200, printed.text
    cargo_id = printed.json()["boxes"][0]["box_id"]
    first = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": cargo_id,
            "product_barcode": "4673746970607",
            "quantity": 100,
        },
    )
    assert first.status_code == 200, first.text
    second = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": cargo_id,
            "product_barcode": "4673746971086",
            "quantity": 50,
        },
    )
    assert second.status_code == 200, second.text
    box = second.json()["box"]
    assert box["status"] == BOX_ASSIGNED
    assert len(box["items"]) == 2
    assert {item["product_barcode"]: item["quantity"] for item in box["items"]} == {
        "4673746970607": 100,
        "4673746971086": 50,
    }
    job = packing.get_job(job_id, include_lines=True)
    assert job is not None
    assert job.box_assigned == 1
    assert job.pcs_assigned == 150
    downloaded = client.get(f"/api/warehouse/marketplaces/wb-fbo-new/jobs/{job_id}/boxes.xlsx")
    assert downloaded.status_code == 200
    parsed = parse_boxes_xlsx(downloaded.content)
    rows = [item for item in parsed if item.box_id == cargo_id]
    assert len(rows) == 2
    assert {(item.product_barcode, item.qty) for item in rows} == {
        ("4673746970607", 100),
        ("4673746971086", 50),
    }


def test_create_job_groups_prefilled_mixed_cargo(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    client, packing = _client(db_url, tmp_path, catalog)
    mixed = _workbook_bytes(
        [
            [
                "Баркод товара",
                "Кол-во товаров",
                "ШК короба",
                "Срок годности",
                "ШК короба для печати в стороннем сервисе",
            ],
            ["4673746970607", 10, "4662171", "", "$Ts;0;0;1;box0;TAS"],
            ["4673746971086", 20, "4662171", "", "$Ts;0;0;1;box0;TAS"],
            ["", 0, "4662172", "", "$Ts;0;0;1;box1;TAS"],
        ]
    )
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": (
                "goods.xlsx",
                _goods_xlsx(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": (
                "boxes.xlsx",
                mixed,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ),
        },
    )
    assert created.status_code == 200, created.text
    job = created.json()["job"]
    assert job["box_total"] == 2
    assert job["box_assigned"] == 1
    assert job["pcs_assigned"] == 30
    assert job["sku_done"] == 0
    assert job["sku_pending"] == 4
    stored = packing.get_job(job["id"], include_lines=True)
    assert stored is not None
    assigned = next(box for box in stored.boxes if box.status == BOX_ASSIGNED)
    assert len(assigned.items) == 2


def test_assign_binds_cargo_without_pallet(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    client, packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": ("goods.xlsx", _goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=1), xlsx_type),
        },
    )
    assert created.status_code == 200, created.text
    job_id = created.json()["job"]["id"]
    printed = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 1},
    )
    cargo_id = printed.json()["boxes"][0]["box_id"]
    assigned = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": cargo_id,
            "product_barcode": "4673746970607",
            "quantity": 10,
        },
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["box"]["status"] == BOX_ASSIGNED
    assert assigned.json()["box"]["pallet_human_id"] in ("", None)
    job = packing.get_job(job_id, include_lines=True)
    assert job is not None
    assert job.open_pallet is None
    assert job.pcs_assigned == 10


def _qwerty_to_jcuken(text: str) -> str:
    qwerty = "`qwertyuiop[]asdfghjkl;'zxcvbnm,.~QWERTYUIOP{}ASDFGHJKL:\"ZXCVBNM<>"
    jcuken = "ёйцукенгшщзхъфывапролджэячсмитьбюЁЙЦУКЕНГШЩЗХЪФЫВАПРОЛДЖЭЯЧСМИТЬБЮ"
    return text.translate(str.maketrans(qwerty + "@#$^&/?", jcuken + '"№;:?.,'))


def test_assign_accepts_jcuken_package_code(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    client, packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": ("goods.xlsx", _goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=1), xlsx_type),
        },
    )
    assert created.status_code == 200, created.text
    job_id = created.json()["job"]["id"]
    printed = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 1},
    )
    assert printed.status_code == 200, printed.text
    package_code = printed.json()["boxes"][0]["package_code"]
    jcuken = _qwerty_to_jcuken(package_code)
    assert jcuken != package_code
    assert remap_jcuken_to_qwerty(jcuken) == package_code

    resolved = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/resolve",
        json={"barcode": jcuken},
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["kind"] == "wb_box"

    assigned = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": jcuken,
            "product_barcode": "4673746970607",
            "quantity": 10,
        },
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["box"]["status"] == BOX_ASSIGNED
    job = packing.get_job(job_id, include_lines=True)
    assert job is not None
    assert job.pcs_assigned == 10


def test_pallet_barcode_is_not_used_in_scan(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    client, _packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": ("goods.xlsx", _goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=1), xlsx_type),
        },
    )
    job_id = created.json()["job"]["id"]
    printed = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-pallets",
        json={"count": 1},
    )
    assert printed.status_code == 200, printed.text
    code = printed.json()["pallets"][0]["pallet_id"]
    resolved = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/resolve",
        json={"barcode": code},
    )
    assert resolved.status_code == 400, resolved.text
    assert "не найден" in resolved.json()["detail"].casefold()


def test_unassign_product_from_cargo_place(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    client, packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": ("goods.xlsx", _goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=1), xlsx_type),
        },
    )
    assert created.status_code == 200, created.text
    job_id = created.json()["job"]["id"]
    printed = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 1},
    )
    assert printed.status_code == 200, printed.text
    cargo = printed.json()["boxes"][0]
    cargo_id = cargo["box_id"]
    cargo_pk = cargo["id"]
    first = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": cargo_id,
            "product_barcode": "4673746970607",
            "quantity": 100,
        },
    )
    assert first.status_code == 200, first.text
    second = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": cargo_id,
            "product_barcode": "4673746971086",
            "quantity": 50,
        },
    )
    assert second.status_code == 200, second.text

    one = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/unassign",
        json={"box_id": cargo_pk, "product_barcode": "4673746970607"},
    )
    assert one.status_code == 200, one.text
    box = one.json()["box"]
    assert box["status"] == BOX_ASSIGNED
    assert {item["product_barcode"]: item["quantity"] for item in box["items"]} == {
        "4673746971086": 50,
    }
    job = packing.get_job(job_id, include_lines=True)
    assert job is not None
    assert job.pcs_assigned == 50
    assert job.box_assigned == 1
    remaining = {item.barcode: item.qty_plan - item.qty_assigned for item in job.products}
    assert remaining["4673746970607"] == 750
    assert remaining["4673746971086"] == 650

    empty = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/unassign",
        json={"barcode": cargo_id},
    )
    assert empty.status_code == 200, empty.text
    box = empty.json()["box"]
    assert box["status"] == BOX_PRINTED
    assert box["items"] == []
    assert box["pallet_human_id"] in ("", None)
    job = packing.get_job(job_id, include_lines=True)
    assert job is not None
    assert job.pcs_assigned == 0
    assert job.box_assigned == 0
    remaining = {item.barcode: item.qty_plan - item.qty_assigned for item in job.products}
    assert remaining["4673746970607"] == 750
    assert remaining["4673746971086"] == 700


def test_unassign_empty_cargo_place_rejected(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    client, _packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": ("goods.xlsx", _goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=1), xlsx_type),
        },
    )
    job_id = created.json()["job"]["id"]
    printed = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 1},
    )
    cargo_pk = printed.json()["boxes"][0]["id"]
    missing = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/unassign",
        json={"box_id": cargo_pk},
    )
    assert missing.status_code == 400, missing.text
    assert "нет привязанного" in missing.json()["detail"].casefold()


def test_unbind_cargo_from_pallet_keeps_product(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    client, packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": ("goods.xlsx", _goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=1), xlsx_type),
        },
    )
    job_id = created.json()["job"]["id"]
    printed = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 1},
    )
    cargo = printed.json()["boxes"][0]
    cargo_id = cargo["box_id"]
    cargo_pk = cargo["id"]
    assigned = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": cargo_id,
            "product_barcode": "4673746970607",
            "quantity": 10,
        },
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["box"]["status"] == BOX_ASSIGNED
    assert assigned.json()["box"]["pallet_human_id"] in ("", None)
    missing = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/unbind-pallet",
        json={"box_id": cargo_pk},
    )
    assert missing.status_code == 400, missing.text
    assert "не привязано" in missing.json()["detail"].casefold()
    job = packing.get_job(job_id, include_lines=True)
    assert job is not None
    assert job.pcs_assigned == 10


_CIS_GTIN13 = "4600605012345"
_CIS_GTIN14 = "04600605012345"
_CIS_EAN = "2000000000092"


def _cis_code(gtin14: str = _CIS_GTIN14, serial: str = "Ab12Xy") -> str:
    from app.marking.cis import GS

    return f"01{gtin14}21{serial}{GS}91FFD0{GS}92abcdef0123456789"


def _marking_id(catalog: CatalogRepository, name: str) -> int:
    for item in catalog.get_meta()["marking_types"]:
        if str(item.get("name") or "") == name:
            return int(item["id"])
    raise AssertionError(f"нет типа маркировки {name}")


def _cis_goods_xlsx() -> bytes:
    return _workbook_bytes(
        [
            ["Баркод", "Количество, шт", "Артикул поставщика"],
            [_CIS_EAN, 10, "SS-CIS"],
            ["4673746970607", 10, "SS958"],
        ]
    )


def test_wb_fbo_sheet_requires_cis_for_marking_type(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    catalog.create_product(
        {
            "name": "Маркируемый",
            "sku": "SS-CIS",
            "code": "00999",
            "is_kit": False,
            "marking_type_id": _marking_id(catalog, "Обувь"),
            "barcodes": [{"barcode": _CIS_EAN, "label": "", "group": ""}],
            "gtins": [_CIS_GTIN13],
            "components": [],
        }
    )
    client, packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": ("goods.xlsx", _cis_goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=2), xlsx_type),
        },
    )
    assert created.status_code == 200, created.text
    job_id = created.json()["job"]["id"]
    packed = client.get(f"/api/v1/fbo-sheet-packing/jobs/{job_id}/pack")
    assert packed.status_code == 200, packed.text
    payload = packed.json()["job"]
    assert payload["require_cis"] is True
    by_sku = {item["sku"]: item for item in payload["remaining_groups"]}
    assert by_sku["SS-CIS"]["require_cis"] is True
    assert by_sku["SS958"]["require_cis"] is False

    rejected = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/resolve",
        json={"barcode": _CIS_EAN},
    )
    assert rejected.status_code == 400, rejected.text
    assert rejected.json()["detail"] == CIS_REQUIRED_ERROR

    sku_pick = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/resolve",
        json={"barcode": "SS-CIS"},
    )
    assert sku_pick.status_code == 400, sku_pick.text
    assert sku_pick.json()["detail"] == CIS_REQUIRED_ERROR

    cis = _cis_code(serial="SerWb1")
    ok = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/resolve",
        json={"barcode": cis},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["kind"] == "product"
    assert ok.json()["has_cis"] is True
    assert ok.json()["product"]["sku"] == "SS-CIS"
    assert ok.json()["product"]["require_cis"] is True

    printed = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 2},
    )
    assert printed.status_code == 200, printed.text
    first_box = printed.json()["boxes"][0]["box_id"]
    second_box = printed.json()["boxes"][1]["box_id"]

    without_cis = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": first_box,
            "product_barcode": _CIS_EAN,
            "quantity": 5,
        },
    )
    assert without_cis.status_code == 400, without_cis.text
    assert without_cis.json()["detail"] == CIS_REQUIRED_ERROR

    qty_mismatch = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": first_box,
            "product_barcode": _CIS_EAN,
            "quantity": 5,
            "cis": cis,
        },
    )
    assert qty_mismatch.status_code == 400, qty_mismatch.text
    assert "КИЗ" in qty_mismatch.json()["detail"]

    assigned = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": first_box,
            "product_barcode": _CIS_EAN,
            "quantity": 1,
            "cis": cis,
        },
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["box"]["status"] == BOX_ASSIGNED
    assert assigned.json()["box"]["items"][0]["cis_count"] == 1

    plain = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/resolve",
        json={"barcode": "4673746970607"},
    )
    assert plain.status_code == 200, plain.text
    assert plain.json()["has_cis"] is False
    plain_assigned = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": second_box,
            "product_barcode": "4673746970607",
            "quantity": 10,
        },
    )
    assert plain_assigned.status_code == 200, plain_assigned.text
    stored = packing.get_job(job_id)
    assert stored is not None
    assert stored.pcs_assigned == 11


def test_wb_fbo_sheet_assigns_multiple_cis_to_one_box(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    catalog.create_product(
        {
            "name": "Маркируемый",
            "sku": "SS-CIS",
            "code": "00999",
            "is_kit": False,
            "marking_type_id": _marking_id(catalog, "Обувь"),
            "barcodes": [{"barcode": _CIS_EAN, "label": "", "group": ""}],
            "gtins": [_CIS_GTIN13],
            "components": [],
        }
    )
    client, packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": ("goods.xlsx", _cis_goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=2), xlsx_type),
        },
    )
    assert created.status_code == 200, created.text
    job_id = created.json()["job"]["id"]
    printed = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 1},
    )
    assert printed.status_code == 200, printed.text
    box_id = printed.json()["boxes"][0]["box_id"]
    codes = [_cis_code(serial=f"Ser{i}") for i in (1, 2, 3)]
    for code in codes:
        resolved = client.post(
            f"/api/v1/fbo-sheet-packing/jobs/{job_id}/resolve",
            json={"barcode": code},
        )
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["has_cis"] is True
    assigned = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": box_id,
            "product_barcode": _CIS_EAN,
            "quantity": 3,
            "cis_list": codes,
        },
    )
    assert assigned.status_code == 200, assigned.text
    item = assigned.json()["box"]["items"][0]
    assert item["item_qty"] == 3
    assert item["cis_count"] == 3
    assert len(item["cis_codes"]) == 3
    stored = packing.get_job(job_id, include_lines=True)
    assert stored is not None
    assert stored.pcs_assigned == 3
    duplicate = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": box_id,
            "product_barcode": _CIS_EAN,
            "quantity": 1,
            "cis_list": [codes[0]],
        },
    )
    assert duplicate.status_code == 400, duplicate.text
    assert "КИЗ" in duplicate.json()["detail"]

    xlsx = client.get(f"/api/warehouse/marketplaces/wb-fbo-new/jobs/{job_id}/marking.xlsx")
    assert xlsx.status_code == 200, xlsx.text
    book = load_workbook(BytesIO(xlsx.content))
    assert book.sheetnames == ["Все строки", "С КИЗ"]
    only = book["С КИЗ"]
    assert only.cell(1, 1).value == "Поставка"
    assert only.cell(1, 5).value == "КИЗ"
    values = [only.cell(row, 5).value for row in range(2, only.max_row + 1)]
    assert len(values) == 3
    assert all(values)


def test_update_transfer_number_after_create(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    client, packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": ("goods.xlsx", _goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=3), xlsx_type),
        },
    )
    assert created.status_code == 200, created.text
    job_id = created.json()["job"]["id"]
    assert created.json()["job"]["transfer_number"] == ""

    updated = client.post(
        f"/api/warehouse/marketplaces/wb-fbo-new/jobs/{job_id}/transfer-number",
        json={"transfer_number": " ПР-22 "},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["job"]["transfer_number"] == "ПР-22"
    stored = packing.get_job(job_id)
    assert stored is not None
    assert stored.transfer_number == "ПР-22"
    mine = client.get("/api/v1/fbo-sheet-packing/my")
    assert mine.status_code == 200, mine.text
    assert mine.json()["jobs"][0]["transfer_number"] == "ПР-22"

    cleared = client.post(
        f"/api/warehouse/marketplaces/wb-fbo-new/jobs/{job_id}/transfer-number",
        json={"transfer_number": "  "},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["job"]["transfer_number"] == ""
    stored = packing.get_job(job_id)
    assert stored is not None
    assert stored.transfer_number == ""


def test_fill_boxes_xlsx_writes_picked_barcode_after_box_column() -> None:
    original = _boxes_xlsx(count=1)
    boxes = parse_boxes_xlsx(original)
    filled = fill_boxes_xlsx(
        original,
        [
            {
                "box_id": boxes[0].box_id,
                "product_barcode": "4673746970607",
                "item_qty": 10,
                "scanned_barcodes": ["BOX-SS958-100"],
            }
        ],
    )
    parsed = parse_boxes_xlsx(filled)
    assert parsed[0].product_barcode == "4673746970607"
    assert parsed[0].qty == 10
    wb = load_workbook(BytesIO(filled), data_only=True)
    try:
        headers = [str(item or "") for item in next(wb.active.iter_rows(min_row=1, max_row=1, values_only=True))]
        assert headers[headers.index("ШК короба") + 1] == "Факт шк"
        orig_col = headers.index("Баркод товара") + 1
        fact_col = headers.index("Факт шк") + 1
        assert wb.active.cell(2, orig_col).value == "4673746970607"
        assert wb.active.cell(2, fact_col).value == "BOX-SS958-100"
    finally:
        wb.close()


def test_assign_records_scanned_barcode_from_resolve(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    client, _packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": ("goods.xlsx", _goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=1), xlsx_type),
        },
    )
    assert created.status_code == 200, created.text
    job_id = created.json()["job"]["id"]
    printed = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 1},
    )
    cargo_id = printed.json()["boxes"][0]["box_id"]
    resolved = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/resolve",
        json={"barcode": "BOX-SS958-100"},
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["product"]["barcode"] == "4673746970607"
    assigned = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": cargo_id,
            "product_barcode": "4673746970607",
            "quantity": 10,
        },
    )
    assert assigned.status_code == 200, assigned.text
    items = assigned.json()["box"]["items"]
    assert items[0]["product_barcode"] == "4673746970607"
    assert items[0]["scanned_barcodes"] == ["BOX-SS958-100"]

    downloaded = client.get(f"/api/warehouse/marketplaces/wb-fbo-new/jobs/{job_id}/boxes.xlsx")
    assert downloaded.status_code == 200, downloaded.text
    parsed = parse_boxes_xlsx(downloaded.content)
    assert parsed[0].product_barcode == "4673746970607"
    assert parsed[0].qty == 10
    wb = load_workbook(BytesIO(downloaded.content), data_only=True)
    try:
        headers = [str(item or "") for item in next(wb.active.iter_rows(min_row=1, max_row=1, values_only=True))]
        assert headers[headers.index("ШК короба") + 1] == "Факт шк"
        orig_col = headers.index("Баркод товара") + 1
        fact_col = headers.index("Факт шк") + 1
        assert wb.active.cell(2, orig_col).value == "4673746970607"
        assert wb.active.cell(2, fact_col).value == "BOX-SS958-100"
    finally:
        wb.close()


def test_assign_same_barcode_writes_fact_column_with_original(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    client, _packing = _client(db_url, tmp_path, catalog)
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    created = client.post(
        "/api/warehouse/marketplaces/wb-fbo-new/jobs",
        data={"packer_user_ids": "[7]"},
        files={
            "goods": ("goods.xlsx", _goods_xlsx(), xlsx_type),
            "qr": ("qr.pdf", _qr_pdf(), "application/pdf"),
            "boxes": ("boxes.xlsx", _boxes_xlsx(count=1), xlsx_type),
        },
    )
    job_id = created.json()["job"]["id"]
    printed = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/print-boxes",
        json={"count": 1},
    )
    cargo_id = printed.json()["boxes"][0]["box_id"]
    resolved = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/resolve",
        json={"barcode": "4673746970607"},
    )
    assert resolved.status_code == 200, resolved.text
    assigned = client.post(
        f"/api/v1/fbo-sheet-packing/jobs/{job_id}/assign",
        json={
            "barcode": cargo_id,
            "product_barcode": "4673746970607",
            "quantity": 10,
        },
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["box"]["items"][0]["scanned_barcodes"] == []
    downloaded = client.get(f"/api/warehouse/marketplaces/wb-fbo-new/jobs/{job_id}/boxes.xlsx")
    wb = load_workbook(BytesIO(downloaded.content), data_only=True)
    try:
        headers = [str(item or "") for item in next(wb.active.iter_rows(min_row=1, max_row=1, values_only=True))]
        assert headers[headers.index("ШК короба") + 1] == "Факт шк"
        orig_col = headers.index("Баркод товара") + 1
        fact_col = headers.index("Факт шк") + 1
        assert wb.active.cell(2, orig_col).value == "4673746970607"
        assert wb.active.cell(2, fact_col).value == "4673746970607"
    finally:
        wb.close()



