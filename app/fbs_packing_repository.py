"""Задания FBS-упаковки: строки с ярлыками на каждую товарную единицу."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, delete, func, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from app.db import coerce_sql_bool
from app.warehouse_task_files import WarehouseTaskFileStorage
from app.yandex_label_sorter import parse_sheet_label_key

JOB_STATUS_OPEN = "open"
JOB_STATUS_IN_PROGRESS = "in_progress"
JOB_STATUS_DONE = "done"
JOB_STATUS_CANCELLED = "cancelled"
JOB_ACTIVE_STATUSES = (JOB_STATUS_OPEN, JOB_STATUS_IN_PROGRESS)

LINE_PENDING = "pending"
LINE_PRINTED = "printed"
LINE_DONE = "done"
LINE_CANCELLED = "cancelled"
LINE_COMPLETE_STATUSES = (LINE_DONE, LINE_CANCELLED)

MARKETPLACE_YANDEX = "yandex"
MARKETPLACE_WB = "wildberries"
MARKETPLACE_OZON = "ozon"


class _Base(DeclarativeBase):
    pass


class FbsPackingJob(_Base):
    __tablename__ = "fbs_packing_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    marketplace: Mapped[str] = mapped_column(String(32), nullable=False, default=MARKETPLACE_YANDEX)
    order_substatus: Mapped[str] = mapped_column(String(32), nullable=False, default="STARTED")
    build_list: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    require_cis: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    supply_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    transfer_number: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=JOB_STATUS_OPEN)
    created_by_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sheet_url: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    sheet_title: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    merged_label_stored_name: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    warnings_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at_ts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at_ts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    supplies_delivered_at_ts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    honest_sign_1c: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class FbsPackingJobAssignee(_Base):
    __tablename__ = "fbs_packing_job_assignees"

    job_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("fbs_packing_jobs.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)


class FbsPackingLine(_Base):
    __tablename__ = "fbs_packing_lines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("fbs_packing_jobs.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sku: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    product_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    product_name: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    order_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    box_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    place_index: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    place_total: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    scan_keys_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    label_stored_name: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=LINE_PENDING)
    printed_at_ts: Mapped[int | None] = mapped_column(Integer, nullable=True)
    done_at_ts: Mapped[int | None] = mapped_column(Integer, nullable=True)
    done_by_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cis_raw: Mapped[str] = mapped_column(Text, nullable=False, default="")
    cis_key: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    cis_gtin: Mapped[str] = mapped_column(String(32), nullable=False, default="")


@dataclass
class FbsPackingLineRow:
    id: int
    job_id: int
    seq: int
    sku: str
    product_id: int | None
    product_name: str
    order_id: str
    box_id: int | None
    place_index: int
    place_total: int
    scan_keys: list[str]
    label_stored_name: str
    status: str
    printed_at_ts: int | None
    done_at_ts: int | None
    done_by_user_id: int | None
    cis_raw: str = ""
    cis_key: str = ""
    cis_gtin: str = ""

    @property
    def order_display(self) -> str:
        if self.place_total > 1:
            return f"{self.order_id} {self.place_index}/{self.place_total}"
        return self.order_id


@dataclass
class FbsPackingJobRow:
    id: int
    marketplace: str
    order_substatus: str
    build_list: bool
    status: str
    created_by_user_id: int | None
    sheet_url: str
    sheet_title: str
    merged_label_stored_name: str
    warnings: list[str]
    created_at_ts: int
    updated_at_ts: int
    packer_user_ids: list[int]
    packer_names: list[str]
    line_total: int
    line_done: int
    line_pending: int
    line_printed: int
    require_cis: bool = False
    supply_id: str = ""
    transfer_number: str = ""
    supplies_delivered_at_ts: int = 0
    honest_sign_1c: bool = False
    lines: list[FbsPackingLineRow] = field(default_factory=list)


@dataclass
class FbsDoneOrderCisHit:
    job_id: int
    marketplace: str
    line_id: int
    sku: str
    product_name: str
    order_id: str
    order_display: str
    place_index: int
    place_total: int
    cis_raw: str
    cis_gtin: str
    line_status: str

    @property
    def has_cis(self) -> bool:
        return bool(str(self.cis_raw or "").strip())


def normalize_fbs_order_query(raw: str) -> str:
    """Номер заказа: обрезать пробелы и суффикс места «123 1/2»."""
    text = str(raw or "").strip()
    if not text:
        return ""
    parts = text.rsplit(None, 1)
    if len(parts) == 2 and "/" in parts[1]:
        place, _, total = parts[1].partition("/")
        if place.strip().isdigit() and total.strip().isdigit():
            return parts[0].strip()
    return text


def _parse_json_list(raw: str) -> list[str]:
    try:
        data = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    return [str(item).strip() for item in data if str(item).strip()]


def scan_matches_line(raw: str, line: FbsPackingLineRow) -> bool:
    """Сверка пика ярлыка только с активной строкой."""
    text = str(raw or "").strip()
    if not text:
        return False
    compact = text.replace(" ", "")
    for key in line.scan_keys:
        if text == key or compact == str(key).replace(" ", ""):
            return True
    if line.box_id is not None and compact == str(line.box_id):
        return True
    parsed = parse_sheet_label_key(text)
    if parsed is None:
        return False
    if parsed.order_id != line.order_id:
        return False
    if parsed.place_total <= 1:
        return True
    return parsed.place_index == int(line.place_index)


class FbsPackingRepository:
    def __init__(self, db_url: str, *, files_data_dir: str | Path) -> None:
        from app.db import create_db_engine

        self.engine = create_db_engine(db_url)
        self.file_storage = WarehouseTaskFileStorage(Path(files_data_dir))

    def init_schema(self) -> None:
        from app.db import ensure_boolean_column

        _Base.metadata.create_all(self.engine)
        self._migrate_cis_columns()
        ensure_boolean_column(self.engine, "fbs_packing_jobs", "honest_sign_1c")
        from sqlalchemy import text

        with self.engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_fbs_packing_lines_job_order "
                    "ON fbs_packing_lines (job_id, order_id)"
                )
            )

    def _migrate_cis_columns(self) -> None:
        from sqlalchemy import inspect, text

        tables = set(inspect(self.engine).get_table_names())
        with Session(self.engine) as session:
            if "fbs_packing_jobs" in tables:
                job_cols = {c["name"] for c in inspect(self.engine).get_columns("fbs_packing_jobs")}
                if "require_cis" not in job_cols:
                    from app.db import add_boolean_column_sql

                    sql = add_boolean_column_sql(
                        self.engine.dialect.name, "fbs_packing_jobs", "require_cis"
                    )
                    if sql is not None:
                        session.execute(text(sql))
                if "supply_id" not in job_cols:
                    session.execute(
                        text(
                            "ALTER TABLE fbs_packing_jobs "
                            "ADD COLUMN supply_id VARCHAR(64) NOT NULL DEFAULT ''"
                        )
                    )
                if "transfer_number" not in job_cols:
                    session.execute(
                        text(
                            "ALTER TABLE fbs_packing_jobs "
                            "ADD COLUMN transfer_number VARCHAR(128) NOT NULL DEFAULT ''"
                        )
                    )
                if "supplies_delivered_at_ts" not in job_cols:
                    session.execute(
                        text(
                            "ALTER TABLE fbs_packing_jobs "
                            "ADD COLUMN supplies_delivered_at_ts INTEGER NOT NULL DEFAULT 0"
                        )
                    )
            if "fbs_packing_lines" in tables:
                line_cols = {c["name"] for c in inspect(self.engine).get_columns("fbs_packing_lines")}
                alters = []
                if "cis_raw" not in line_cols:
                    alters.append("ADD COLUMN cis_raw TEXT NOT NULL DEFAULT ''")
                if "cis_key" not in line_cols:
                    alters.append("ADD COLUMN cis_key VARCHAR(512) NOT NULL DEFAULT ''")
                if "cis_gtin" not in line_cols:
                    alters.append("ADD COLUMN cis_gtin VARCHAR(32) NOT NULL DEFAULT ''")
                for clause in alters:
                    session.execute(text(f"ALTER TABLE fbs_packing_lines {clause}"))
            session.commit()

    def _line_row(self, row: FbsPackingLine) -> FbsPackingLineRow:
        return FbsPackingLineRow(
            id=int(row.id),
            job_id=int(row.job_id),
            seq=int(row.seq),
            sku=str(row.sku or ""),
            product_id=int(row.product_id) if row.product_id else None,
            product_name=str(row.product_name or ""),
            order_id=str(row.order_id or ""),
            box_id=int(row.box_id) if row.box_id else None,
            place_index=int(row.place_index or 1),
            place_total=int(row.place_total or 1),
            scan_keys=_parse_json_list(row.scan_keys_json),
            label_stored_name=str(row.label_stored_name or ""),
            status=str(row.status or LINE_PENDING),
            printed_at_ts=int(row.printed_at_ts) if row.printed_at_ts else None,
            done_at_ts=int(row.done_at_ts) if row.done_at_ts else None,
            done_by_user_id=int(row.done_by_user_id) if row.done_by_user_id else None,
            cis_raw=str(getattr(row, "cis_raw", None) or ""),
            cis_key=str(getattr(row, "cis_key", None) or ""),
            cis_gtin=str(getattr(row, "cis_gtin", None) or ""),
        )

    def _counts(self, session: Session, job_id: int) -> tuple[int, int, int, int]:
        rows = session.execute(
            select(FbsPackingLine.status, func.count())
            .where(FbsPackingLine.job_id == int(job_id))
            .group_by(FbsPackingLine.status)
        ).all()
        by_status = {str(status or ""): int(count) for status, count in rows}
        total = sum(by_status.values())
        done = sum(by_status.get(status, 0) for status in LINE_COMPLETE_STATUSES)
        printed = by_status.get(LINE_PRINTED, 0)
        pending = by_status.get(LINE_PENDING, 0)
        return total, done, pending, printed

    def _job_row(
        self,
        session: Session,
        job: FbsPackingJob,
        *,
        include_lines: bool = False,
        packer_names: dict[int, str] | None = None,
    ) -> FbsPackingJobRow:
        assignees = session.scalars(
            select(FbsPackingJobAssignee).where(FbsPackingJobAssignee.job_id == int(job.id))
        ).all()
        packer_ids = [int(a.user_id) for a in assignees]
        names = []
        if packer_names:
            names = [packer_names[i] for i in packer_ids if i in packer_names]
        total, done, pending, printed = self._counts(session, int(job.id))
        lines: list[FbsPackingLineRow] = []
        if include_lines:
            line_rows = session.scalars(
                select(FbsPackingLine)
                .where(FbsPackingLine.job_id == int(job.id))
                .order_by(FbsPackingLine.seq, FbsPackingLine.id)
            ).all()
            lines = [self._line_row(item) for item in line_rows]
        return FbsPackingJobRow(
            id=int(job.id),
            marketplace=str(job.marketplace or MARKETPLACE_YANDEX),
            order_substatus=str(job.order_substatus or "STARTED"),
            build_list=bool(job.build_list),
            require_cis=bool(getattr(job, "require_cis", False)),
            supply_id=str(getattr(job, "supply_id", None) or ""),
            transfer_number=str(getattr(job, "transfer_number", None) or ""),
            supplies_delivered_at_ts=int(getattr(job, "supplies_delivered_at_ts", 0) or 0),
            honest_sign_1c=coerce_sql_bool(getattr(job, "honest_sign_1c", False)),
            status=str(job.status or JOB_STATUS_OPEN),
            created_by_user_id=int(job.created_by_user_id) if job.created_by_user_id else None,
            sheet_url=str(job.sheet_url or ""),
            sheet_title=str(job.sheet_title or ""),
            merged_label_stored_name=str(job.merged_label_stored_name or ""),
            warnings=_parse_json_list(job.warnings_json),
            created_at_ts=int(job.created_at_ts or 0),
            updated_at_ts=int(job.updated_at_ts or 0),
            packer_user_ids=packer_ids,
            packer_names=names,
            line_total=total,
            line_done=done,
            line_pending=pending,
            line_printed=printed,
            lines=lines,
        )

    def create_job(
        self,
        *,
        marketplace: str,
        order_substatus: str,
        build_list: bool,
        created_by_user_id: int | None,
        packer_user_ids: list[int],
        sheet_url: str = "",
        sheet_title: str = "",
        warnings: list[str] | None = None,
        merged_pdf: bytes | None = None,
        lines: list[dict[str, Any]],
        require_cis: bool = False,
        supply_id: str = "",
        transfer_number: str = "",
    ) -> FbsPackingJobRow:
        if not lines:
            raise ValueError("Нет строк с ярлыками для задания")
        now = int(time.time())
        merged_name = ""
        if merged_pdf:
            merged_name, _ = self.file_storage.store_pdf(
                content=merged_pdf,
                original_filename="yandex_fbs_labels.pdf",
            )
        stored_lines: list[tuple[dict[str, Any], str]] = []
        try:
            for item in lines:
                pdf = item.get("pdf") or b""
                stored, _ = self.file_storage.store_pdf(
                    content=pdf,
                    original_filename=f"yandex_{item.get('order_id')}_{item.get('box_id') or item.get('seq')}.pdf",
                )
                stored_lines.append((item, stored))
        except Exception:
            if merged_name:
                self.file_storage.delete_stored(merged_name)
            for _, stored in stored_lines:
                self.file_storage.delete_stored(stored)
            raise

        with Session(self.engine) as session:
            job = FbsPackingJob(
                marketplace=str(marketplace or MARKETPLACE_YANDEX),
                order_substatus=str(order_substatus or "STARTED"),
                build_list=bool(build_list),
                require_cis=bool(require_cis),
                supply_id=str(supply_id or ""),
                transfer_number=str(transfer_number or "").strip()[:128],
                status=JOB_STATUS_OPEN,
                created_by_user_id=int(created_by_user_id) if created_by_user_id else None,
                sheet_url=str(sheet_url or ""),
                sheet_title=str(sheet_title or ""),
                merged_label_stored_name=merged_name,
                warnings_json=json.dumps(warnings or [], ensure_ascii=False),
                created_at_ts=now,
                updated_at_ts=now,
            )
            session.add(job)
            session.flush()
            seen: set[int] = set()
            for user_id in packer_user_ids:
                try:
                    uid = int(user_id)
                except (TypeError, ValueError):
                    continue
                if uid <= 0 or uid in seen:
                    continue
                seen.add(uid)
                session.add(FbsPackingJobAssignee(job_id=int(job.id), user_id=uid))
            for seq, (item, stored) in enumerate(stored_lines, start=1):
                product_id = item.get("product_id")
                box_id = item.get("box_id")
                session.add(
                    FbsPackingLine(
                        job_id=int(job.id),
                        seq=int(item.get("seq") or seq),
                        sku=str(item.get("sku") or ""),
                        product_id=int(product_id) if product_id else None,
                        product_name=str(item.get("product_name") or ""),
                        order_id=str(item.get("order_id") or ""),
                        box_id=int(box_id) if box_id else None,
                        place_index=int(item.get("place_index") or 1),
                        place_total=int(item.get("place_total") or 1),
                        scan_keys_json=json.dumps(item.get("scan_keys") or [], ensure_ascii=False),
                        label_stored_name=stored,
                        status=LINE_PENDING,
                    )
                )
            session.commit()
            session.refresh(job)
            return self._job_row(session, job, include_lines=True)

    def list_jobs(
        self,
        *,
        limit: int = 50,
        packer_names: dict[int, str] | None = None,
        marketplace: str | None = None,
    ) -> list[FbsPackingJobRow]:
        with Session(self.engine) as session:
            query = select(FbsPackingJob).order_by(FbsPackingJob.id.desc()).limit(max(1, min(int(limit), 200)))
            if marketplace:
                query = query.where(FbsPackingJob.marketplace == str(marketplace))
            rows = session.scalars(query).all()
            return [self._job_row(session, row, packer_names=packer_names) for row in rows]

    def list_my_jobs(self, user_id: int) -> list[FbsPackingJobRow]:
        with Session(self.engine) as session:
            job_ids = session.scalars(
                select(FbsPackingJobAssignee.job_id).where(
                    FbsPackingJobAssignee.user_id == int(user_id)
                )
            ).all()
            if not job_ids:
                return []
            rows = session.scalars(
                select(FbsPackingJob)
                .where(
                    FbsPackingJob.id.in_([int(x) for x in job_ids]),
                    FbsPackingJob.status.in_(JOB_ACTIVE_STATUSES),
                )
                .order_by(FbsPackingJob.id.desc())
            ).all()
            visible: list[FbsPackingJob] = []
            for row in rows:
                self._finish_if_complete(session, row)
                if str(row.status or "") in JOB_ACTIVE_STATUSES:
                    visible.append(row)
            session.commit()
            return [self._job_row(session, row) for row in visible]

    def get_job(self, job_id: int, *, include_lines: bool = False) -> FbsPackingJobRow | None:
        with Session(self.engine) as session:
            job = session.get(FbsPackingJob, int(job_id))
            if job is None:
                return None
            return self._job_row(session, job, include_lines=include_lines)

    def find_done_fbs_cis_by_order(self, order_query: str) -> list[FbsDoneOrderCisHit]:
        """КИЗ строк выполненного FBS-задания по номеру заказа."""
        needle = normalize_fbs_order_query(order_query)
        if not needle:
            return []
        needle_l = needle.casefold()
        with Session(self.engine) as session:
            rows = session.execute(
                select(FbsPackingLine, FbsPackingJob)
                .join(FbsPackingJob, FbsPackingJob.id == FbsPackingLine.job_id)
                .where(
                    FbsPackingJob.status == JOB_STATUS_DONE,
                    FbsPackingLine.status == LINE_DONE,
                    func.lower(func.trim(FbsPackingLine.order_id)) == needle_l,
                )
                .order_by(FbsPackingJob.id.desc(), FbsPackingLine.seq, FbsPackingLine.id)
            ).all()
            hits: list[FbsDoneOrderCisHit] = []
            for line, job in rows:
                line_row = self._line_row(line)
                hits.append(
                    FbsDoneOrderCisHit(
                        job_id=int(job.id),
                        marketplace=str(job.marketplace or MARKETPLACE_YANDEX),
                        line_id=line_row.id,
                        sku=line_row.sku,
                        product_name=line_row.product_name,
                        order_id=line_row.order_id,
                        order_display=line_row.order_display,
                        place_index=line_row.place_index,
                        place_total=line_row.place_total,
                        cis_raw=line_row.cis_raw or line_row.cis_key,
                        cis_gtin=line_row.cis_gtin,
                        line_status=line_row.status,
                    )
                )
            return hits

    def user_can_pack(self, job_id: int, user_id: int) -> bool:
        with Session(self.engine) as session:
            row = session.get(FbsPackingJobAssignee, (int(job_id), int(user_id)))
            return row is not None

    def set_honest_sign_1c(self, job_id: int, value: bool) -> FbsPackingJobRow:
        with Session(self.engine) as session:
            job = session.get(FbsPackingJob, int(job_id))
            if job is None:
                raise ValueError("Задание не найдено")
            job.honest_sign_1c = bool(value)
            job.updated_at_ts = int(time.time())
            session.commit()
        row = self.get_job(job_id, include_lines=False)
        if row is None:
            raise ValueError("Задание не найдено")
        return row

    def set_transfer_number(self, job_id: int, transfer_number: str) -> FbsPackingJobRow:
        number = str(transfer_number or "").strip()[:128]
        with Session(self.engine) as session:
            job = session.get(FbsPackingJob, int(job_id))
            if job is None:
                raise ValueError("Задание не найдено")
            job.transfer_number = number
            job.updated_at_ts = int(time.time())
            session.commit()
        row = self.get_job(job_id, include_lines=True)
        if row is None:
            raise ValueError("Задание не найдено")
        return row

    def set_assignees(self, job_id: int, user_ids: list[int]) -> FbsPackingJobRow:
        ids = list(dict.fromkeys(int(value) for value in user_ids if int(value) > 0))
        if not ids:
            raise ValueError("Назначьте хотя бы одного упаковщика")
        with Session(self.engine) as session:
            job = session.get(FbsPackingJob, int(job_id))
            if job is None:
                raise ValueError("Задание не найдено")
            session.execute(
                delete(FbsPackingJobAssignee).where(
                    FbsPackingJobAssignee.job_id == int(job_id)
                )
            )
            session.add_all(
                [FbsPackingJobAssignee(job_id=int(job_id), user_id=uid) for uid in ids]
            )
            job.updated_at_ts = int(time.time())
            session.commit()
        row = self.get_job(job_id, include_lines=False)
        if row is None:
            raise ValueError("Задание не найдено")
        return row

    def cancel_job(self, job_id: int) -> FbsPackingJobRow | None:
        with Session(self.engine) as session:
            job = session.get(FbsPackingJob, int(job_id))
            if job is None:
                return None
            if job.status == JOB_STATUS_DONE:
                raise ValueError("Задание уже выполнено")
            job.status = JOB_STATUS_CANCELLED
            job.updated_at_ts = int(time.time())
            session.commit()
            session.refresh(job)
            return self._job_row(session, job)

    def list_job_orders(self, job_id: int) -> list[dict[str, Any]]:
        job = self.get_job(job_id, include_lines=True)
        if job is None:
            raise ValueError("Задание не найдено")
        return self.orders_from_lines(job.lines, job_status=job.status)

    def cancel_order(self, job_id: int, order_id: str, user_id: int) -> FbsPackingJobRow:
        wanted = str(order_id or "").strip()
        if not wanted:
            raise ValueError("Не указан заказ")
        with Session(self.engine) as session:
            job = self._require_active_job(session, job_id)
            rows = list(
                session.scalars(
                    select(FbsPackingLine)
                    .where(
                        FbsPackingLine.job_id == int(job_id),
                        FbsPackingLine.order_id == wanted,
                    )
                    .order_by(FbsPackingLine.seq, FbsPackingLine.id)
                )
            )
            if not rows:
                raise ValueError("Заказ не найден в задании")
            open_rows = [row for row in rows if str(row.status or "") not in LINE_COMPLETE_STATUSES]
            if not open_rows:
                raise ValueError("Заказ уже собран или отменён")
            now = int(time.time())
            for row in open_rows:
                row.status = LINE_CANCELLED
                row.printed_at_ts = None
                row.done_at_ts = now
                row.done_by_user_id = int(user_id)
            if job.status == JOB_STATUS_OPEN:
                job.status = JOB_STATUS_IN_PROGRESS
            job.updated_at_ts = now
            self._finish_if_complete(session, job)
            session.commit()
            session.refresh(job)
            return self._job_row(session, job, include_lines=True)

    def orders_from_lines(
        self,
        lines: list[FbsPackingLineRow],
        *,
        job_status: str = "",
    ) -> list[dict[str, Any]]:
        grouped: dict[str, list[FbsPackingLineRow]] = {}
        for line in lines:
            key = str(line.order_id or "").strip() or f"#{line.id}"
            grouped.setdefault(key, []).append(line)
        orders: list[dict[str, Any]] = []
        job_active = str(job_status or "") in JOB_ACTIVE_STATUSES
        for order_id, order_lines in grouped.items():
            skus = sorted(
                {str(line.sku or "").strip() for line in order_lines if str(line.sku or "").strip()},
                key=str.casefold,
            )
            names: list[str] = []
            seen_names: set[str] = set()
            for line in order_lines:
                name = str(line.product_name or "").strip()
                folded = name.casefold()
                if name and folded not in seen_names:
                    seen_names.add(folded)
                    names.append(name)
            total = len(order_lines)
            done = sum(1 for line in order_lines if line.status == LINE_DONE)
            cancelled = sum(1 for line in order_lines if line.status == LINE_CANCELLED)
            open_count = total - done - cancelled
            ready = open_count <= 0
            if open_count:
                status = "open"
            elif cancelled and done == 0:
                status = "cancelled"
            else:
                status = "ready"
            orders.append(
                {
                    "order_id": order_id,
                    "skus": skus,
                    "sku": ", ".join(skus),
                    "product_name": ", ".join(names),
                    "line_total": total,
                    "line_done": done,
                    "line_cancelled": cancelled,
                    "line_open": open_count,
                    "ready": ready,
                    "status": status,
                    "can_cancel": job_active and open_count > 0,
                }
            )
        orders.sort(
            key=lambda item: (
                bool(item["ready"]),
                str(item.get("sku") or "").casefold(),
                str(item.get("order_id") or ""),
            )
        )
        return orders

    def remaining_groups(self, job_id: int) -> list[dict[str, Any]]:
        job = self.get_job(job_id, include_lines=True)
        if job is None:
            raise ValueError("Задание не найдено")
        return self.remaining_groups_from_lines(job.lines)

    def remaining_groups_from_lines(self, lines: list[FbsPackingLineRow]) -> list[dict[str, Any]]:
        grouped: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for line in lines:
            if line.status != LINE_PENDING:
                continue
            key = line.sku.casefold() or f"#{line.id}"
            item = grouped.get(key)
            if item is None:
                item = {
                    "sku": line.sku,
                    "product_id": line.product_id,
                    "name": line.product_name,
                    "quantity": 0,
                }
                grouped[key] = item
                order.append(key)
            item["quantity"] += 1
        return [grouped[key] for key in order]

    def _require_active_job(self, session: Session, job_id: int) -> FbsPackingJob:
        job = session.get(FbsPackingJob, int(job_id))
        if job is None:
            raise ValueError("Задание не найдено")
        if job.status == JOB_STATUS_CANCELLED:
            raise ValueError("Задание отменено")
        if job.status == JOB_STATUS_DONE:
            raise ValueError("Задание уже выполнено")
        return job

    def _printed_lines(self, session: Session, job_id: int) -> list[FbsPackingLine]:
        return list(
            session.scalars(
                select(FbsPackingLine)
                .where(
                    FbsPackingLine.job_id == int(job_id),
                    FbsPackingLine.status == LINE_PRINTED,
                )
                .order_by(FbsPackingLine.seq, FbsPackingLine.id)
            ).all()
        )

    def _printed_line(self, session: Session, job_id: int) -> FbsPackingLine | None:
        rows = self._printed_lines(session, job_id)
        return rows[0] if rows else None

    def _sku_matches(self, line: FbsPackingLine, *, sku: str, product_id: int | None) -> bool:
        if product_id and line.product_id and int(line.product_id) == int(product_id):
            return True
        want = str(sku or "").strip().casefold()
        if want and str(line.sku or "").strip().casefold() == want:
            return True
        return False

    def allocate_line(
        self,
        job_id: int,
        user_id: int,
        *,
        sku: str = "",
        product_id: int | None = None,
        batch: bool = False,
        cis_raw: str = "",
        cis_key: str = "",
        cis_gtin: str = "",
        auto_close: bool = False,
    ) -> FbsPackingLineRow:
        lines, _changed = self.allocate_lines(
            job_id,
            user_id,
            sku=sku,
            product_id=product_id,
            batch=batch,
            cis_raw=cis_raw,
            cis_key=cis_key,
            cis_gtin=cis_gtin,
            auto_close=auto_close,
        )
        return lines[0]

    def _apply_allocate_status(
        self,
        *,
        job: FbsPackingJob,
        rows: list[FbsPackingLine],
        user_id: int,
        now: int,
        auto_close: bool,
        session: Session,
    ) -> None:
        for row in rows:
            row.status = LINE_DONE if auto_close else LINE_PRINTED
            row.printed_at_ts = now
            if auto_close:
                row.done_at_ts = now
                row.done_by_user_id = int(user_id)
        if job.status == JOB_STATUS_OPEN:
            job.status = JOB_STATUS_IN_PROGRESS
        job.updated_at_ts = now
        if auto_close:
            self._finish_if_complete(session, job)

    def allocate_lines(
        self,
        job_id: int,
        user_id: int,
        *,
        sku: str = "",
        product_id: int | None = None,
        batch: bool = False,
        cis_raw: str = "",
        cis_key: str = "",
        cis_gtin: str = "",
        auto_close: bool = False,
    ) -> tuple[list[FbsPackingLineRow], list[FbsPackingLineRow]]:
        if not str(sku or "").strip() and not product_id:
            raise ValueError("Нет артикула для выделения")
        cis_key_n = str(cis_key or "").strip()
        cis_raw_n = str(cis_raw or "").strip()
        cis_gtin_n = str(cis_gtin or "").strip()
        if cis_key_n:
            batch = False
        now = int(time.time())

        def _unique_rows(rows: list[FbsPackingLine]) -> list[FbsPackingLineRow]:
            seen: dict[int, FbsPackingLineRow] = {}
            for row in rows:
                seen[int(row.id)] = self._line_row(row)
            return list(seen.values())

        with Session(self.engine) as session:
            job = self._require_active_job(session, job_id)
            printed_rows = self._printed_lines(session, job_id)
            pending = list(
                session.scalars(
                    select(FbsPackingLine)
                    .where(
                        FbsPackingLine.job_id == int(job_id),
                        FbsPackingLine.status == LINE_PENDING,
                    )
                    .order_by(FbsPackingLine.seq, FbsPackingLine.id)
                ).all()
            )
            match_pending = [
                row
                for row in pending
                if self._sku_matches(row, sku=sku, product_id=product_id)
            ]
            foreign = [
                row
                for row in printed_rows
                if not self._sku_matches(row, sku=sku, product_id=product_id)
            ]
            touched: list[FbsPackingLine] = []
            if foreign:
                # «Без подтверждения ШК МП»: зависшая печать не должна стопорить
                # следующий валидный пик — предыдущие printed закрываем как done.
                if not (auto_close and match_pending):
                    raise ValueError(
                        "Сначала наклейте ярлык активного товара или отмените печать"
                    )
                self._apply_allocate_status(
                    job=job,
                    rows=printed_rows,
                    user_id=user_id,
                    now=now,
                    auto_close=True,
                    session=session,
                )
                touched.extend(printed_rows)
                printed_rows = []

            if cis_key_n:
                existing_with_key = list(
                    session.scalars(
                        select(FbsPackingLine).where(
                            FbsPackingLine.job_id == int(job_id),
                            FbsPackingLine.cis_key == cis_key_n,
                        )
                    ).all()
                )
                if existing_with_key:
                    same_printed = (
                        printed_rows
                        and len(existing_with_key) == 1
                        and int(existing_with_key[0].id) == int(printed_rows[0].id)
                    )
                    if not same_printed:
                        raise ValueError("Этот КИЗ уже использован в задании")

            if not batch:
                if printed_rows:
                    if not auto_close:
                        line = self._line_row(printed_rows[0])
                        return [line], [line]
                    self._apply_allocate_status(
                        job=job,
                        rows=printed_rows,
                        user_id=user_id,
                        now=now,
                        auto_close=True,
                        session=session,
                    )
                    touched.extend(printed_rows)
                    printed_rows = []
                match = match_pending[0] if match_pending else None
                if match is None:
                    raise ValueError("Этого товара нет среди оставшихся в задании")
                if cis_key_n:
                    match.cis_raw = cis_raw_n
                    match.cis_key = cis_key_n
                    match.cis_gtin = cis_gtin_n
                self._apply_allocate_status(
                    job=job,
                    rows=[match],
                    user_id=user_id,
                    now=now,
                    auto_close=auto_close,
                    session=session,
                )
                session.commit()
                session.refresh(match)
                for row in touched:
                    session.refresh(row)
                print_lines = [self._line_row(match)]
                return print_lines, _unique_rows([*touched, match])

            to_print = match_pending
            if not printed_rows and not to_print:
                raise ValueError("Этого товара нет среди оставшихся в задании")
            if to_print:
                self._apply_allocate_status(
                    job=job,
                    rows=to_print,
                    user_id=user_id,
                    now=now,
                    auto_close=auto_close,
                    session=session,
                )
                session.commit()
                touched.extend(to_print)
            if auto_close:
                print_lines = [self._line_row(row) for row in to_print] or [
                    self._line_row(row) for row in printed_rows
                ]
                return print_lines, _unique_rows([*touched, *to_print, *printed_rows])
            active = self._printed_lines(session, job_id)
            print_lines = [self._line_row(row) for row in active]
            return print_lines, _unique_rows([*touched, *active])

    def _finish_if_complete(self, session: Session, job: FbsPackingJob) -> None:
        remaining = session.scalar(
            select(func.count())
            .select_from(FbsPackingLine)
            .where(
                FbsPackingLine.job_id == int(job.id),
                FbsPackingLine.status.notin_(LINE_COMPLETE_STATUSES),
            )
        )
        if int(remaining or 0) != 0:
            return
        job.status = JOB_STATUS_DONE

    def mark_supplies_delivered(self, job_id: int) -> FbsPackingJobRow:
        with Session(self.engine) as session:
            job = session.get(FbsPackingJob, int(job_id))
            if job is None:
                raise ValueError("Задание не найдено")
            if str(job.status or "") == JOB_STATUS_CANCELLED:
                raise ValueError("Отменённое задание нельзя передать в доставку")
            now = int(time.time())
            if int(getattr(job, "supplies_delivered_at_ts", 0) or 0) <= 0:
                job.supplies_delivered_at_ts = now
            job.updated_at_ts = now
            self._finish_if_complete(session, job)
            session.commit()
            session.refresh(job)
            return self._job_row(session, job, include_lines=True)

    def scan_label(self, job_id: int, user_id: int, raw: str) -> FbsPackingLineRow:
        with Session(self.engine) as session:
            job = self._require_active_job(session, job_id)
            printed_rows = self._printed_lines(session, job_id)
            if not printed_rows:
                raise ValueError("Нет активного товара — сначала спикайте товар")
            match = None
            for row in printed_rows:
                line = self._line_row(row)
                if scan_matches_line(raw, line):
                    match = row
                    break
            if match is None:
                raise ValueError("Ярлык не совпадает с активным заказом")
            match.status = LINE_DONE
            match.done_at_ts = int(time.time())
            match.done_by_user_id = int(user_id)
            job.updated_at_ts = int(time.time())
            self._finish_if_complete(session, job)
            session.commit()
            session.refresh(match)
            return self._line_row(match)

    def close_line(self, job_id: int, line_id: int, user_id: int) -> FbsPackingLineRow:
        with Session(self.engine) as session:
            job = self._require_active_job(session, job_id)
            printed_rows = self._printed_lines(session, job_id)
            printed = next((row for row in printed_rows if int(row.id) == int(line_id)), None)
            if printed is None:
                raise ValueError("Закрыть можно только активную напечатанную строку")
            printed.status = LINE_DONE
            printed.done_at_ts = int(time.time())
            printed.done_by_user_id = int(user_id)
            job.updated_at_ts = int(time.time())
            self._finish_if_complete(session, job)
            session.commit()
            session.refresh(printed)
            return self._line_row(printed)

    def set_line_status(
        self, job_id: int, line_id: int, user_id: int, status: str
    ) -> FbsPackingLineRow:
        """ПКМ упаковщика: pending↔done и printed→pending. КИЗ не трогает."""
        want = str(status or "").strip().casefold()
        if want not in {LINE_PENDING, LINE_DONE}:
            raise ValueError("Можно поставить только статус «в сборке» или «готово»")
        with Session(self.engine) as session:
            job = session.get(FbsPackingJob, int(job_id))
            if job is None:
                raise ValueError("Задание не найдено")
            if job.status == JOB_STATUS_CANCELLED:
                raise ValueError("Задание отменено")
            row = session.get(FbsPackingLine, int(line_id))
            if row is None or int(row.job_id) != int(job_id):
                raise ValueError("Строка не найдена")
            current = str(row.status or LINE_PENDING)
            now = int(time.time())
            if want == LINE_PENDING:
                if current not in {LINE_PRINTED, LINE_DONE, LINE_CANCELLED}:
                    raise ValueError("В сборку можно вернуть только напечатанную, готовую или отменённую строку")
                row.status = LINE_PENDING
                row.printed_at_ts = None
                row.done_at_ts = None
                row.done_by_user_id = None
                if job.status == JOB_STATUS_DONE:
                    job.status = JOB_STATUS_IN_PROGRESS
            else:
                if current != LINE_PENDING:
                    raise ValueError("В готово можно перевести только строку в сборке")
                row.status = LINE_DONE
                row.done_at_ts = now
                row.done_by_user_id = int(user_id)
                if job.status == JOB_STATUS_OPEN:
                    job.status = JOB_STATUS_IN_PROGRESS
                self._finish_if_complete(session, job)
            job.updated_at_ts = now
            session.commit()
            session.refresh(row)
            return self._line_row(row)

    def cancel_print(self, job_id: int, line_id: int) -> list[FbsPackingLineRow]:
        with Session(self.engine) as session:
            job = self._require_active_job(session, job_id)
            printed_rows = self._printed_lines(session, job_id)
            if not printed_rows:
                raise ValueError("Отменить можно только активную напечатанную строку")
            # id с клиента может быть устаревшим (другая строка / уже done) —
            # снимаем всю пачку printed, иначе задание зависает навсегда.
            # Отмена снимает всю пачку printed (один SKU), не только одну строку.
            for row in printed_rows:
                row.status = LINE_PENDING
                row.printed_at_ts = None
                row.cis_raw = ""
                row.cis_key = ""
                row.cis_gtin = ""
            job.updated_at_ts = int(time.time())
            session.commit()
            for row in printed_rows:
                session.refresh(row)
            return [self._line_row(row) for row in printed_rows]

    def get_line(self, job_id: int, line_id: int) -> FbsPackingLineRow | None:
        with Session(self.engine) as session:
            row = session.get(FbsPackingLine, int(line_id))
            if row is None or int(row.job_id) != int(job_id):
                return None
            return self._line_row(row)

    def read_line_pdf(self, job_id: int, line_id: int) -> bytes:
        line = self.get_line(job_id, line_id)
        if line is None:
            raise ValueError("Строка не найдена")
        path = self.file_storage.path_for(line.label_stored_name)
        if path is None:
            raise ValueError("PDF ярлыка не найден")
        return path.read_bytes()

    def list_line_pdfs(self, job_id: int) -> list[tuple[int, bytes]]:
        job = self.get_job(job_id, include_lines=True)
        if job is None:
            raise ValueError("Задание не найдено")
        return [(int(line.id), self.read_line_pdf(job_id, int(line.id))) for line in job.lines]

    def read_merged_pdf(self, job_id: int) -> bytes:
        job = self.get_job(job_id)
        if job is None:
            raise ValueError("Задание не найдено")
        if not job.merged_label_stored_name:
            raise ValueError("Общий PDF не формировался")
        path = self.file_storage.path_for(job.merged_label_stored_name)
        if path is None:
            raise ValueError("Общий PDF не найден")
        return path.read_bytes()

    def job_to_dict(self, job: FbsPackingJobRow, *, include_lines: bool = False) -> dict[str, Any]:
        payload = {
            "id": job.id,
            "marketplace": job.marketplace,
            "order_substatus": job.order_substatus,
            "build_list": job.build_list,
            "require_cis": bool(job.require_cis),
            "supply_id": job.supply_id,
            "transfer_number": job.transfer_number,
            "status": job.status,
            "created_by_user_id": job.created_by_user_id,
            "sheet_url": job.sheet_url,
            "sheet_title": job.sheet_title,
            "has_merged_labels": bool(job.merged_label_stored_name),
            "warnings": job.warnings,
            "created_at_ts": job.created_at_ts,
            "updated_at_ts": job.updated_at_ts,
            "packer_user_ids": job.packer_user_ids,
            "packer_names": job.packer_names,
            "line_total": job.line_total,
            "line_done": job.line_done,
            "line_pending": job.line_pending,
            "line_printed": job.line_printed,
            "remaining": job.line_pending,
            "supplies_delivered": int(getattr(job, "supplies_delivered_at_ts", 0) or 0) > 0,
            "honest_sign_1c": bool(getattr(job, "honest_sign_1c", False)),
        }
        if include_lines:
            payload["lines"] = [self.line_to_dict(line) for line in job.lines]
            active_lines = [
                self.line_to_dict(line) for line in job.lines if line.status == LINE_PRINTED
            ]
            payload["active_lines"] = active_lines
            payload["active_line"] = active_lines[0] if active_lines else None
        return payload

    def line_to_dict(self, line: FbsPackingLineRow) -> dict[str, Any]:
        return {
            "id": line.id,
            "job_id": line.job_id,
            "seq": line.seq,
            "sku": line.sku,
            "product_id": line.product_id,
            "product_name": line.product_name,
            "order_id": line.order_id,
            "order_display": line.order_display,
            "box_id": line.box_id,
            "place_index": line.place_index,
            "place_total": line.place_total,
            "quantity": 1,
            "status": line.status,
            "cis_key": line.cis_key,
            "cis_gtin": line.cis_gtin,
            "has_cis": bool(line.cis_key),
        }
