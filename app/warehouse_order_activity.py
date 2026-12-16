"""Сводка по заказу из уже записанных волны, сборки и отгрузки.

Читается только при открытии одного заказа: задание по первичному ключу,
строки сборки по (job_id, order_id), отгрузка по order_id.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.fbs_packing_repository import (
    LINE_CANCELLED,
    LINE_DONE,
    FbsPackingJob,
    FbsPackingJobAssignee,
    FbsPackingLine,
)
from app.warehouse_orders_repository import WarehouseOrderRow
from app.warehouse_shipments_repository import WarehouseShipment, WarehouseShipmentOrder
from app.warehouse_users_repository import WarehouseUser


def load_order_activity(engine, order: WarehouseOrderRow) -> dict[str, Any]:
    job_id = int(order.packing_job_id) if order.packing_job_id else 0
    posting = str(order.posting_id or "").strip()
    with Session(engine) as session:
        job = session.get(FbsPackingJob, job_id) if job_id else None
        assignee_ids: list[int] = []
        line_rows: list[Any] = []
        if job is not None:
            assignee_ids = [
                int(uid)
                for uid in session.scalars(
                    select(FbsPackingJobAssignee.user_id).where(
                        FbsPackingJobAssignee.job_id == int(job.id)
                    )
                ).all()
            ]
            if posting:
                line_rows = list(
                    session.execute(
                        select(
                            FbsPackingLine.status,
                            FbsPackingLine.printed_at_ts,
                            FbsPackingLine.done_at_ts,
                            FbsPackingLine.done_by_user_id,
                        ).where(
                            FbsPackingLine.job_id == int(job.id),
                            FbsPackingLine.order_id == posting,
                        )
                    ).all()
                )
        shipment = session.scalars(
            select(WarehouseShipment)
            .join(
                WarehouseShipmentOrder,
                WarehouseShipmentOrder.shipment_id == WarehouseShipment.id,
            )
            .where(WarehouseShipmentOrder.order_id == int(order.id))
            .order_by(WarehouseShipment.posted_at_ts.desc(), WarehouseShipment.id.desc())
            .limit(1)
        ).first()
        name_ids = set(assignee_ids)
        for line in line_rows:
            if line.done_by_user_id:
                name_ids.add(int(line.done_by_user_id))
        names = _user_names(session, name_ids)

    wave = None
    packing = None
    if job is not None:
        wave = {
            "id": int(job.id),
            "marketplace": str(job.marketplace or ""),
            "status": str(job.status or ""),
            "created_at_ts": int(job.created_at_ts or 0),
            "packer_names": [names[uid] for uid in assignee_ids if uid in names],
        }
        packing = _packing_summary(line_rows, names)
    ship = None
    if shipment is not None:
        ship = {
            "id": int(shipment.id),
            "number": str(shipment.number or ""),
            "title": str(shipment.title or ""),
            "status": str(shipment.status or ""),
            "created_at_ts": int(shipment.created_at_ts or 0),
            "posted_at_ts": int(shipment.posted_at_ts or 0),
        }
    return {
        "reserve_at_ts": int(order.created_at_ts or 0),
        "wave": wave,
        "packing": packing,
        "shipment": ship,
    }


def _packing_summary(line_rows: list[Any], names: dict[int, str]) -> dict[str, Any]:
    total = len(line_rows)
    done_at: list[int] = []
    printed_at: list[int] = []
    done_by: list[int] = []
    done = 0
    cancelled = 0
    for line in line_rows:
        status = str(line.status or "")
        if status == LINE_DONE:
            done += 1
        elif status == LINE_CANCELLED:
            cancelled += 1
        if line.done_at_ts:
            done_at.append(int(line.done_at_ts))
        if line.printed_at_ts:
            printed_at.append(int(line.printed_at_ts))
        if line.done_by_user_id:
            uid = int(line.done_by_user_id)
            if uid not in done_by:
                done_by.append(uid)
    packed_at = 0
    if total and done + cancelled == total and done > 0 and done_at:
        packed_at = max(done_at)
    return {
        "total": total,
        "done": done,
        "cancelled": cancelled,
        "printed_at_ts": min(printed_at) if printed_at else 0,
        "packed_at_ts": packed_at,
        "packer_names": [names[uid] for uid in done_by if uid in names],
    }


def _user_names(session: Session, user_ids: set[int]) -> dict[int, str]:
    ids = [int(uid) for uid in user_ids if int(uid) > 0]
    if not ids:
        return {}
    rows = session.scalars(select(WarehouseUser).where(WarehouseUser.id.in_(ids))).all()
    out: dict[int, str] = {}
    for row in rows:
        name = str(row.display_name or row.login or "").strip()
        if name:
            out[int(row.id)] = name
    return out
