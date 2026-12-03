"""Поиск КИЗ Честного знака по номеру выполненного FBS-заказа."""

from __future__ import annotations

import io

from fastapi import FastAPI
from fastapi.testclient import TestClient
from reportlab.pdfgen import canvas
from sqlalchemy.orm import Session

from app.catalog_repository import CatalogRepository
from app.crm_repository import CrmRepository
from app.fbs_packing_repository import (
    FbsPackingJob,
    FbsPackingLine,
    FbsPackingRepository,
    JOB_STATUS_DONE,
    JOB_STATUS_OPEN,
    LINE_DONE,
    normalize_fbs_order_query,
)
from app.marking.cis import GS, replace_gs_for_excel
from app.warehouse_users_repository import WarehouseUserRow
from app.web.warehouse_marking_routes import register_warehouse_marking_routes


GTIN14 = "04600605012345"


def _pdf(text: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(200, 200))
    c.drawString(20, 100, text)
    c.showPage()
    c.save()
    return buf.getvalue()


def _cis(serial: str) -> str:
    return f"01{GTIN14}21{serial}{GS}91FFD0{GS}92abcdef0123456789"


def _packing(tmp_path, db_url: str) -> FbsPackingRepository:
    repo = FbsPackingRepository(db_url, files_data_dir=tmp_path / "fbs_packing")
    repo.init_schema()
    return repo


def _catalog(db_url: str) -> CatalogRepository:
    crm = CrmRepository(db_url)
    crm.init_schema()
    repo = CatalogRepository(db_url)
    repo.init_schema()
    return repo


def _seed_job(packing: FbsPackingRepository, *, order_id: str, sku: str = "SKU-CIS"):
    return packing.create_job(
        marketplace="yandex",
        order_substatus="STARTED",
        build_list=False,
        created_by_user_id=1,
        packer_user_ids=[1],
        lines=[
            {
                "seq": 1,
                "sku": sku,
                "product_name": "Маркируемый",
                "order_id": order_id,
                "box_id": 8001,
                "place_index": 1,
                "place_total": 2,
                "scan_keys": [order_id],
                "pdf": _pdf("C1"),
            },
            {
                "seq": 2,
                "sku": sku,
                "product_name": "Маркируемый",
                "order_id": order_id,
                "box_id": 8002,
                "place_index": 2,
                "place_total": 2,
                "scan_keys": [order_id],
                "pdf": _pdf("C2"),
            },
        ],
    )


def _complete_line(
    packing: FbsPackingRepository,
    job_id: int,
    line_id: int,
    *,
    cis: str = "",
    gtin: str = "",
    job_status: str = JOB_STATUS_DONE,
) -> None:
    with Session(packing.engine) as session:
        line = session.get(FbsPackingLine, line_id)
        assert line is not None
        line.status = LINE_DONE
        line.cis_raw = cis
        line.cis_key = cis
        line.cis_gtin = gtin
        job = session.get(FbsPackingJob, job_id)
        assert job is not None
        job.status = job_status
        session.commit()


def _client(catalog: CatalogRepository, packing: FbsPackingRepository | None) -> TestClient:
    app = FastAPI()
    fake_user = WarehouseUserRow(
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

    def require_warehouse_user() -> WarehouseUserRow:
        return fake_user

    register_warehouse_marking_routes(app, catalog, require_warehouse_user, packing)
    return TestClient(app)


def test_normalize_fbs_order_query_strips_place_suffix() -> None:
    assert normalize_fbs_order_query(" 200001 1/2 ") == "200001"
    assert normalize_fbs_order_query("12345-0001-1") == "12345-0001-1"
    assert normalize_fbs_order_query("") == ""


def test_find_done_fbs_cis_by_order_only_completed_jobs(db_url: str, tmp_path) -> None:
    packing = _packing(tmp_path, db_url)
    done = _seed_job(packing, order_id="200001")
    open_job = _seed_job(packing, order_id="200002")
    cis_a = _cis("SerA001")
    cis_b = _cis("SerB002")
    _complete_line(packing, done.id, done.lines[0].id, cis=cis_a, gtin=GTIN14)
    _complete_line(packing, done.id, done.lines[1].id, cis=cis_b, gtin=GTIN14)
    _complete_line(
        packing,
        open_job.id,
        open_job.lines[0].id,
        cis=_cis("Open001"),
        gtin=GTIN14,
        job_status=JOB_STATUS_OPEN,
    )

    hits = packing.find_done_fbs_cis_by_order("200001 1/2")
    assert [item.cis_raw for item in hits] == [cis_a, cis_b]
    assert hits[0].order_display == "200001 1/2"
    assert packing.find_done_fbs_cis_by_order("200002") == []
    assert packing.find_done_fbs_cis_by_order("missing") == []


def test_marking_http_codes_by_order(db_url: str, tmp_path) -> None:
    catalog = _catalog(db_url)
    packing = _packing(tmp_path, db_url)
    job = _seed_job(packing, order_id="59153319811")
    cis = _cis("HttpSer1")
    _complete_line(packing, job.id, job.lines[0].id, cis=cis, gtin=GTIN14)
    _complete_line(packing, job.id, job.lines[1].id, cis="", gtin="")

    client = _client(catalog, packing)
    empty = client.get("/api/warehouse/marking/codes/by-order")
    assert empty.status_code == 400

    missing = client.get("/api/warehouse/marking/codes/by-order", params={"order_id": "nope"})
    assert missing.status_code == 404

    found = client.get(
        "/api/warehouse/marking/codes/by-order",
        params={"order_id": "59153319811"},
    )
    assert found.status_code == 200, found.text
    payload = found.json()
    assert payload["source"] == "fbs"
    assert payload["order_id"] == "59153319811"
    assert len(payload["items"]) == 2
    assert payload["items"][0]["has_cis"] is True
    assert payload["items"][0]["cis"] == replace_gs_for_excel(cis)
    assert "<GS>" in payload["items"][0]["cis"]
    assert payload["items"][0]["marketplace_title"] == "Яндекс"
    assert payload["items"][1]["has_cis"] is False
