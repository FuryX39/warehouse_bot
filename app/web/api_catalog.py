"""Каталог HTTP API для админ-панели: процесс программ (/api/v1) и панель /warehouse."""

from __future__ import annotations

import inspect
import re
from typing import Any
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.routing import APIRoute

from app.config import Settings
from app.web.warehouse_fbs_packing_routes import register_warehouse_fbs_packing_routes
from app.web.warehouse_other_platforms_routes import register_warehouse_other_platform_routes
from app.web.warehouse_tasks_routes import register_warehouse_tasks_routes
from app.web.warehouse_wb_fbo_routes import register_warehouse_wb_fbo_routes
from app.web.warehouse_wb_fbo_sheet_routes import register_warehouse_wb_fbo_sheet_routes
from app.web.warehouse_yandex_fbo_routes import register_warehouse_yandex_fbo_routes

_SKIP_PATHS = frozenset({"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"})
_SKIP_METHODS = frozenset({"HEAD", "OPTIONS"})

DESKTOP_CORE_ROUTES: list[dict[str, str]] = [
    {
        "method": "GET",
        "path": "/",
        "summary": "Список разделов внешнего API",
        "auth": "none",
    },
    {
        "method": "GET",
        "path": "/api/v1/health",
        "summary": "Проверка, что процесс API жив",
        "auth": "none",
    },
    {
        "method": "GET",
        "path": "/api/v1/login/users",
        "summary": "Активные сотрудники для выбора логина",
        "auth": "none",
    },
    {
        "method": "POST",
        "path": "/api/v1/login",
        "summary": "Вход JSON: {login, password} → cookie сессии",
        "auth": "none",
        "body": '{"login":"...","password":"..."}',
    },
    {
        "method": "POST",
        "path": "/api/v1/login/form",
        "summary": "Вход form-urlencoded (логин и пароль)",
        "auth": "none",
    },
    {
        "method": "POST",
        "path": "/api/v1/logout",
        "summary": "Выход, сброс cookie сессии",
        "auth": "none",
    },
    {
        "method": "GET",
        "path": "/api/v1/session",
        "summary": "Текущий сотрудник по cookie сессии",
        "auth": "session",
    },
    {
        "method": "POST",
        "path": "/api/v1/productivity/my",
        "summary": "Выработка текущего сотрудника за месяц",
        "auth": "session",
        "body": '{"password":"...","year":2026,"month":12}',
    },
    {
        "method": "GET",
        "path": "/api/v1/productivity/employees",
        "summary": "Список сотрудников для выбора упаковщиков",
        "auth": "session",
    },
    {
        "method": "GET",
        "path": "/api/v1/productivity/users",
        "summary": "Список сотрудников с ID для чтения выработки",
        "auth": "session",
    },
    {
        "method": "GET",
        "path": "/api/v1/productivity/users/{user_id}",
        "summary": "Выработка сотрудника за месяц, тот же ответ, что у /productivity/my",
        "auth": "session",
    },
    {
        "method": "PUT",
        "path": "/api/v1/productivity/packers",
        "summary": "Назначить упаковщиков на событие выработки",
        "auth": "session",
        "body": '{"password":"...","date":"2026-12-03","task_type":"...","task_id":0,"user_ids":[1]}',
    },
]

_PATH_HINTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"/health$"), "Проверка доступности"),
    (re.compile(r"/login/users$"), "Список логинов для входа"),
    (re.compile(r"/login/form$"), "Вход через форму"),
    (re.compile(r"/login$"), "Вход"),
    (re.compile(r"/logout$"), "Выход"),
    (re.compile(r"/session$"), "Текущая сессия"),
    (re.compile(r"/schema$"), "Описание API и полей"),
    (re.compile(r"/meta$"), "Справочники для UI"),
    (re.compile(r"/my$"), "Мои задания"),
    (re.compile(r"/pack$"), "Открыть задание упаковки"),
    (re.compile(r"/scan-product$"), "Сканировать товар или КИЗ"),
    (re.compile(r"/scan-label$"), "Сканировать ярлык заказа"),
    (re.compile(r"/scan$"), "Сканировать"),
    (re.compile(r"/pick-sku$"), "Взять строку по артикулу"),
    (re.compile(r"/pick$"), "Взять строку"),
    (re.compile(r"/line-labels\.zip$"), "ZIP ярлыков строк"),
    (re.compile(r"/label$"), "Ярлык строки или короба"),
    (re.compile(r"/labels\.pdf$"), "PDF ярлыков"),
    (re.compile(r"/marking\.xlsx$"), "Excel кодов маркировки"),
    (re.compile(r"/boxes\.xlsx$"), "Excel коробов"),
    (re.compile(r"/supply-qr\.pdf$"), "QR поставки"),
    (re.compile(r"/pallet-sheets\.pdf$"), "Листы паллет"),
    (re.compile(r"/print-boxes$"), "Печать коробов"),
    (re.compile(r"/print-pallets$"), "Печать паллет"),
    (re.compile(r"/reprint-pallet$"), "Повторная печать паллеты"),
    (re.compile(r"/reprint-box$"), "Повторная печать короба"),
    (re.compile(r"/close-pallet$"), "Закрыть паллету"),
    (re.compile(r"/unbind-pallet$"), "Отвязать паллету"),
    (re.compile(r"/resolve$"), "Разобрать ШК"),
    (re.compile(r"/assign$"), "Назначить строку / короба"),
    (re.compile(r"/unassign$"), "Снять назначение"),
    (re.compile(r"/assignees$"), "Исполнители задания"),
    (re.compile(r"/cancel$"), "Отменить"),
    (re.compile(r"/close$"), "Закрыть строку"),
    (re.compile(r"/honest-sign-1c$"), "Флаг Честный знак / 1С"),
    (re.compile(r"/transfer-number$"), "Номер передачи"),
    (re.compile(r"/wb-delivery$"), "Передача поставки WB"),
    (re.compile(r"/preview$"), "Предпросмотр"),
    (re.compile(r"/orders$"), "Заказы задания"),
    (re.compile(r"/set-status$"), "Сменить статус строки"),
    (re.compile(r"/documents/search$"), "Поиск документов"),
    (re.compile(r"/planning/summary$"), "Сводка планирования"),
    (re.compile(r"/planning/calendar$"), "Календарь планирования"),
    (re.compile(r"/summary/calendar$"), "Сводная по задачам"),
    (re.compile(r"/custom-fields$"), "Дополнительные поля"),
    (re.compile(r"/statuses$"), "Статусы"),
    (re.compile(r"/types$"), "Типы"),
    (re.compile(r"/bulk$"), "Массовая операция"),
    (re.compile(r"/template$"), "Скачать шаблон"),
    (re.compile(r"/export$"), "Выгрузить файл"),
    (re.compile(r"/import$"), "Загрузить файл"),
    (re.compile(r"/parse$"), "Разобрать коды"),
    (re.compile(r"/by-order$"), "Поиск по номеру заказа"),
]

_GROUP_RULES: list[tuple[str, str, str, str]] = [
    ("desktop-core", "API программ: вход и сессия", "desktop", r"^/$|^/api/v1/(health|login|logout|session)(/|$)"),
    ("desktop-productivity", "API программ: выработка", "desktop", r"^/api/v1/productivity"),
    ("desktop-tasks", "API программ: задачи", "desktop", r"^/api/v1/tasks"),
    ("desktop-fbs", "API программ: упаковка FBS", "desktop", r"^/api/v1/fbs-packing"),
    ("desktop-other", "API программ: другие площадки", "desktop", r"^/api/v1/other-marketplaces"),
    ("desktop-wb-fbo", "API программ: упаковка FBO WB", "desktop", r"^/api/v1/fbo-packing"),
    ("desktop-wb-fbo-sheet", "API программ: WB FBO", "desktop", r"^/api/v1/fbo-sheet-packing"),
    ("desktop-ym-fbo", "API программ: упаковка FBO YM", "desktop", r"^/api/v1/yandex-fbo-packing"),
    ("desktop-other-v1", "API программ: прочее", "desktop", r"^/api/v1/"),
    ("wh-admin", "Панель: админ", "web", r"^/api/warehouse/admin"),
    ("wh-auth", "Панель: вход", "web", r"^/api/warehouse/(login|logout|session)$"),
    ("wh-staff", "Панель: сотрудники", "web", r"^/api/warehouse/(employees|roles|permissions-schema)"),
    ("wh-tasks", "Панель: задачи", "web", r"^/api/warehouse/tasks"),
    ("wh-fbs", "Панель: FBS", "web", r"^/api/warehouse/fbs-packing"),
    ("wh-other-mp", "Панель: другие площадки", "web", r"^/api/warehouse/other-platforms"),
    ("wh-ozon-fbo", "Панель: FBO Ozon", "web", r"^/api/warehouse/marketplaces/ozon-fbo"),
    ("wh-wb-fbo", "Панель: FBO WB", "web", r"^/api/warehouse/marketplaces/wb-fbo"),
    ("wh-wb-fbo-new", "Панель: WB FBO", "web", r"^/api/warehouse/marketplaces/wb-fbo-new"),
    ("wh-ym-fbo", "Панель: FBO YM", "web", r"^/api/warehouse/marketplaces/yandex-fbo"),
    ("wh-repricer", "Панель: репрайсер", "web", r"^/api/warehouse/marketplaces/repricer"),
    ("wh-bidder", "Панель: бидер WB", "web", r"^/api/warehouse/marketplaces/bidder"),
    ("wh-catalog", "Панель: товары", "web", r"^/api/warehouse/(catalog|marking|price)"),
    ("wh-stock", "Панель: склад и остатки", "web", r"^/api/warehouse/(stock|storage|receipts|writeoffs|transfers|bin-transfers|wms|barcode)"),
    ("wh-crm", "Панель: CRM", "web", r"^/api/warehouse/crm"),
    ("wh-reports", "Панель: отчёты", "web", r"^/api/warehouse/reports"),
    ("wh-tools", "Панель: инструменты", "web", r"^/api/warehouse/tools"),
    ("wh-other", "Панель: прочее", "web", r"^/api/warehouse/"),
    ("legacy", "Старая панель", "web", r"^/api/"),
]


def _first_line(text: str) -> str:
    for line in inspect.cleandoc(text or "").splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _path_hint(path: str) -> str:
    for pattern, title in _PATH_HINTS:
        if pattern.search(path):
            return title
    return ""


def _classify(path: str) -> tuple[str, str, str]:
    for group_id, title, process, pattern in _GROUP_RULES:
        if re.search(pattern, path):
            return group_id, title, process
    return "other", "Прочее", "web"


def _auth_for(path: str, process: str) -> str:
    if path in {"/", "/api/v1/health", "/api/v1/login", "/api/v1/login/form", "/api/v1/login/users", "/api/v1/logout"}:
        return "none"
    if path.startswith("/api/v1/tasks"):
        return "session_or_bearer"
    if path.startswith("/api/v1/"):
        return "session"
    if path in {"/api/warehouse/login", "/api/login"}:
        return "none"
    if path.startswith("/api/warehouse/"):
        return "warehouse_session"
    if path.startswith("/api/"):
        return "legacy_session"
    return "none"


AUTH_LABELS = {
    "none": "Без входа",
    "session": "Cookie сессии API (после /api/v1/login)",
    "session_or_bearer": "Cookie сессии API или Bearer WAREHOUSE_TASKS_API_TOKEN",
    "warehouse_session": "Сессия панели /warehouse",
    "legacy_session": "Сессия старой панели (/api/login)",
}


def _query_params(route: APIRoute) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in route.dependant.query_params:
        out.append(
            {
                "name": item.name,
                "in": "query",
                "required": bool(item.required),
            }
        )
    for item in route.dependant.path_params:
        out.append(
            {
                "name": item.name,
                "in": "path",
                "required": True,
            }
        )
    if route.body_field is not None:
        out.append({"name": "body", "in": "body", "required": True})
    return out


def collect_routes(app: FastAPI, *, source: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        path = str(route.path or "")
        if not path or path in _SKIP_PATHS:
            continue
        if "{full_path" in path:
            continue
        methods = sorted(m for m in (route.methods or set()) if m not in _SKIP_METHODS)
        if not methods:
            continue
        summary = _first_line(route.endpoint.__doc__ or "") or _path_hint(path)
        params = _query_params(route)
        for method in methods:
            key = (method, path)
            if key in seen:
                continue
            seen.add(key)
            group_id, group_title, process = _classify(path)
            items.append(
                {
                    "method": method,
                    "path": path,
                    "summary": summary or route.endpoint.__name__.replace("_", " "),
                    "auth": _auth_for(path, process),
                    "group_id": group_id,
                    "group_title": group_title,
                    "process": process,
                    "source": source,
                    "params": params,
                }
            )
    return items


async def _dummy_dep() -> None:
    return None


def build_desktop_docs_app() -> FastAPI:
    """Те же /api/v1 маршруты, что у run_api.py, без подключения к БД."""
    app = FastAPI()
    dummy = MagicMock()
    settings = Settings(
        telegram_bot_token="x",
        db_url="postgresql+psycopg://x:x@127.0.0.1/x",
        movement_db_url="postgresql+psycopg://x:x@127.0.0.1/x",
    )
    register_warehouse_tasks_routes(
        app,
        dummy,
        dummy,
        dummy,
        dummy,
        dummy,
        _dummy_dep,
        prefixes=("/api/v1/tasks",),
    )
    register_warehouse_other_platform_routes(
        app,
        dummy,
        dummy,
        dummy,
        _dummy_dep,
        _dummy_dep,
        include_manager=False,
        packer_prefixes=("/api/v1/other-marketplaces",),
    )
    register_warehouse_fbs_packing_routes(
        app,
        dummy,
        dummy,
        dummy,
        settings,
        None,
        require_fbs_access=_dummy_dep,
        require_warehouse_user=_dummy_dep,
        require_tasks_access=_dummy_dep,
        include_manager=False,
        packer_prefixes=("/api/v1/fbs-packing",),
    )
    register_warehouse_wb_fbo_routes(
        app,
        dummy,
        dummy,
        dummy,
        None,
        _dummy_dep,
        _dummy_dep,
        include_manager=False,
        packer_prefixes=("/api/v1/fbo-packing",),
    )
    register_warehouse_wb_fbo_sheet_routes(
        app,
        dummy,
        dummy,
        dummy,
        _dummy_dep,
        _dummy_dep,
        include_manager=False,
        packer_prefixes=("/api/v1/fbo-sheet-packing",),
    )
    register_warehouse_yandex_fbo_routes(
        app,
        dummy,
        dummy,
        dummy,
        settings,
        _dummy_dep,
        _dummy_dep,
        include_manager=False,
        packer_prefixes=("/api/v1/yandex-fbo-packing",),
    )
    return app


def _desktop_base_url(settings: Settings | None) -> str:
    host = str(getattr(settings, "api_host", None) or "127.0.0.1").strip() or "127.0.0.1"
    port = int(getattr(settings, "api_port", None) or 8766)
    if host in {"0.0.0.0", "::", "[::]"}:
        host = "127.0.0.1"
    return f"http://{host}:{port}"


def _merge_core(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen = {(row["method"], row["path"]) for row in items}
    extra: list[dict[str, Any]] = []
    for spec in DESKTOP_CORE_ROUTES:
        key = (spec["method"], spec["path"])
        if key in seen:
            continue
        group_id, group_title, process = _classify(spec["path"])
        extra.append(
            {
                "method": spec["method"],
                "path": spec["path"],
                "summary": spec["summary"],
                "auth": spec.get("auth") or _auth_for(spec["path"], process),
                "group_id": group_id,
                "group_title": group_title,
                "process": process,
                "source": "desktop",
                "params": [],
                "body_example": spec.get("body") or "",
            }
        )
    for row in items:
        for spec in DESKTOP_CORE_ROUTES:
            if spec["method"] == row["method"] and spec["path"] == row["path"]:
                row["summary"] = spec["summary"]
                if spec.get("body"):
                    row["body_example"] = spec["body"]
                break
    return extra + items


def build_api_docs(web_app: FastAPI, settings: Settings | None = None) -> dict[str, Any]:
    desktop_items = _merge_core(collect_routes(build_desktop_docs_app(), source="desktop"))
    web_items = collect_routes(web_app, source="web")
    items = desktop_items + [
        row
        for row in web_items
        if not str(row["path"]).startswith("/api/v1/")
    ]
    groups_map: dict[str, dict[str, Any]] = {}
    order = [rule[0] for rule in _GROUP_RULES]
    for row in items:
        group = groups_map.setdefault(
            row["group_id"],
            {
                "id": row["group_id"],
                "title": row["group_title"],
                "process": row["process"],
                "items": [],
            },
        )
        group["items"].append(row)
    groups = []
    for group_id in order:
        group = groups_map.pop(group_id, None)
        if group and group["items"]:
            group["items"].sort(key=lambda row: (row["path"], row["method"]))
            groups.append(group)
    for group in groups_map.values():
        if group["items"]:
            group["items"].sort(key=lambda row: (row["path"], row["method"]))
            groups.append(group)
    desktop_base = _desktop_base_url(settings)
    token_set = bool(str(getattr(settings, "warehouse_tasks_api_token", "") or "").strip())
    return {
        "desktop_base_url": desktop_base,
        "desktop_docs_url": f"{desktop_base}/docs",
        "cookie_name": "warehouse_api_session",
        "auth_labels": AUTH_LABELS,
        "tasks_bearer_configured": token_set,
        "auth": [
            {
                "id": "session",
                "title": "Вход сотрудника (программы упаковщиков)",
                "detail": (
                    f"POST {desktop_base}/api/v1/login с JSON {{login, password}}. "
                    "Сервер ставит cookie warehouse_api_session — её нужно передавать в следующих запросах."
                ),
            },
            {
                "id": "bearer",
                "title": "Bearer-токен задач",
                "detail": (
                    "Для /api/v1/tasks можно вместо сессии передать "
                    "Authorization: Bearer <WAREHOUSE_TASKS_API_TOKEN> или заголовок X-Api-Key. "
                    + (
                        "Токен в .env задан."
                        if token_set
                        else "Сейчас WAREHOUSE_TASKS_API_TOKEN пуст — нужен вход сотрудником."
                    )
                ),
            },
            {
                "id": "warehouse",
                "title": "Сессия панели /warehouse",
                "detail": (
                    "Методы /api/warehouse/* — для браузера панели. "
                    "Сначала POST /api/warehouse/login, дальше cookie сессии склада."
                ),
            },
        ],
        "examples": [
            {
                "title": "Вход",
                "curl": (
                    f"curl -c cookies.txt -X POST {desktop_base}/api/v1/login "
                    '-H "Content-Type: application/json" '
                    "-d '{\"login\":\"packer\",\"password\":\"secret\"}'"
                ),
            },
            {
                "title": "Мои задания FBS",
                "curl": f"curl -b cookies.txt {desktop_base}/api/v1/fbs-packing/my",
            },
            {
                "title": "Список задач (сессия или токен)",
                "curl": (
                    f"curl -b cookies.txt {desktop_base}/api/v1/tasks "
                    '-H "Authorization: Bearer TOKEN"'
                ),
            },
        ],
        "groups": groups,
        "stats": {
            "desktop": sum(1 for row in items if row["process"] == "desktop"),
            "web": sum(1 for row in items if row["process"] == "web"),
            "total": len(items),
        },
    }
