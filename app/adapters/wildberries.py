import logging
import re
import time

import requests
from requests import exceptions as req_exc

from app.adapters.base import MarketplaceAdapter, ReservationAction, is_value_configured

logger = logging.getLogger(__name__)

_STOCKS_CHUNK = 1000
# Повторы при обрыве TLS/сети (SSLEOFError, reset и т.п.) на VPS и «длинных» маршрутах до WB.
_MP_HTTP_RETRIES = 5
_MP_RETRY_BASE_DELAY = 2.0
_MP_429_MAX_SLEEP = 60.0
_ORDERS_PAGE_LIMIT = 1000
_STATUS_BATCH = 1000
# GET /api/v3/orders — не больше 30 дней за запрос; полный синк: одно окно (30 суток назад — сейчас).
_ORDER_HISTORY_WINDOWS = 1
_ORDER_WINDOW_DAYS = 30
_MAX_ORDER_PAGES_PER_WINDOW = 500

_CONTENT_BASE = "https://content-api.wildberries.ru"
_VENDOR_CHRT_CACHE_TTL_SEC = 600.0

# Резерв только пока сборка ещё «на нас»: new / confirm. complete = передано в доставку (уже не наш склад).
_RESERVE_SUPPLIER_STATUSES = frozenset({"new", "confirm"})
# Для команды ship считаем ready-to-ship только по supplierStatus:
# - confirm: заказ добавлен в поставку FBS (на сборке);
# - complete / wbgo: заказ уже передан/готов к отправке.
_READY_TO_SHIP_SUPPLIER_STATUSES = frozenset({"confirm", "complete", "wbgo"})
# Не резервируем: отмены, продажа, и этапы, где заказ уже у WB/логистики (не на нашем складе).
_WB_NO_RESERVE_STATUSES = frozenset(
    {
        "canceled",
        "canceled_by_client",
        "declined_by_client",
        "defect",
        "canceled_by_carrier",
        "sold",
        "sorted",
        "ready_for_pickup",
        "accepted_by_carrier",
        "sent_to_carrier",
    }
)


def wb_card_description_payload(card: dict, description: str) -> dict:
    """Тело /content/v2/cards/update: новое описание и текущие поля карточки."""
    sizes: list[dict] = []
    for size in card.get("sizes") or []:
        if not isinstance(size, dict):
            continue
        entry: dict = {
            "techSize": str(size.get("techSize") or ""),
            "wbSize": str(size.get("wbSize") or ""),
            "skus": [str(sku) for sku in (size.get("skus") or []) if str(sku).strip()],
        }
        if size.get("chrtID") is not None:
            entry["chrtID"] = size.get("chrtID")
        sizes.append(entry)
    if not sizes:
        raise ValueError("У карточки Wildberries нет размеров, описание не отправлено")
    characteristics: list[dict] = []
    for item in card.get("characteristics") or []:
        if not isinstance(item, dict) or item.get("id") is None:
            continue
        characteristics.append({"id": item.get("id"), "value": item.get("value")})
    dims = card.get("dimensions") if isinstance(card.get("dimensions"), dict) else {}
    dimensions: dict = {}
    for key in ("length", "width", "height", "weightBrutto"):
        if key in dims and dims.get(key) is not None:
            dimensions[key] = dims.get(key)
    payload: dict = {
        "nmID": card.get("nmID"),
        "vendorCode": card.get("vendorCode"),
        "brand": card.get("brand") or "",
        "title": card.get("title") or "",
        "description": description,
        "dimensions": dimensions,
        "characteristics": characteristics,
        "sizes": sizes,
    }
    documents = card.get("documents")
    if isinstance(documents, list):
        payload["documents"] = documents
    return payload


def _wb_error_text(response: requests.Response | None) -> str:
    if response is None:
        return "Wildberries не ответил"
    body = (response.text or "").strip()
    if len(body) > 500:
        body = body[:500] + "…"
    if body:
        return f"Wildberries: {response.status_code} {body}"
    return f"Wildberries: {response.status_code}"


def _wb_http_error(response: requests.Response) -> requests.HTTPError:
    body = (response.text or "").strip()
    if len(body) > 800:
        body = body[:800] + "…"
    detail = f"{response.status_code} Client Error: {response.reason} for url: {response.url}"
    if body:
        detail += f" — {body}"
    if response.status_code == 404:
        detail += (
            " Wildberries stock API expects seller warehouse `id` from GET /api/v3/warehouses "
            "(not JWT `oid` / officeId)."
        )
    return requests.HTTPError(detail, response=response)


def _wb_mp_http_error(response: requests.Response) -> requests.HTTPError:
    """Ошибки Marketplace FBS без подсказки про склады остатков."""
    body = (response.text or "").strip()
    if len(body) > 800:
        body = body[:800] + "…"
    detail = f"{response.status_code} Client Error: {response.reason} for url: {response.url}"
    if body:
        detail += f" — {body}"
    return requests.HTTPError(detail, response=response)


def _parse_shipping_points(payload: object) -> list[dict]:
    items: list[dict] = []
    if isinstance(payload, list):
        items = [item for item in payload if isinstance(item, dict)]
    elif isinstance(payload, dict):
        for key in ("shippingPoints", "offices", "points", "data"):
            inner = payload.get(key)
            if isinstance(inner, list):
                items = [item for item in inner if isinstance(item, dict)]
                break
            if isinstance(inner, dict):
                nested = _parse_shipping_points(inner)
                if nested:
                    return nested
    out: list[dict] = []
    seen: set[int] = set()
    for item in items:
        raw_id = item.get("id") or item.get("shippingPointId") or item.get("officeId")
        try:
            point_id = int(raw_id)
        except (TypeError, ValueError):
            continue
        if point_id in seen:
            continue
        seen.add(point_id)
        out.append(
            {
                "id": point_id,
                "city": str(item.get("city") or item.get("settlement") or "").strip(),
                "address": str(
                    item.get("address") or item.get("fullAddress") or item.get("location") or ""
                ).strip(),
                "name": str(item.get("name") or item.get("officeName") or "").strip(),
                "office_type": str(item.get("officeType") or item.get("office_type") or "").strip(),
                "fulfillment": bool(item.get("fulfillment")),
            }
        )
    return out


def _shipping_batch_results(batches: list[dict]) -> list[dict]:
    results: list[dict] = []
    for payload in batches:
        if not isinstance(payload, dict):
            continue
        rows = payload.get("results")
        if isinstance(rows, list):
            results.extend(item for item in rows if isinstance(item, dict))
            continue
        data = payload.get("data")
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            results.extend(item for item in data["results"] if isinstance(item, dict))
        elif isinstance(data, list):
            results.extend(item for item in data if isinstance(item, dict))
    return results


def _fbw_http_error(response: requests.Response) -> requests.HTTPError:
    """Ошибки supplies-api: без подсказки про склады FBS, с категорией «Поставки»."""
    body = (response.text or "").strip()
    if len(body) > 800:
        body = body[:800] + "…"
    detail = f"{response.status_code} Client Error: {response.reason} for url: {response.url}"
    if body:
        detail += f" — {body}"
    if response.status_code in (401, 403):
        detail += (
            " Для supplies-api.wildberries.ru нужен токен категории «Поставки» / Supplies."
        )
    elif response.status_code == 404:
        detail += " Поставка или заказ FBW не найдены."
    return requests.HTTPError(detail, response=response)


def _wb_retry_after_seconds(response: requests.Response, *, attempt: int) -> float:
    headers = response.headers or {}
    for name in ("X-Ratelimit-Retry", "X-RateLimit-Retry", "Retry-After"):
        raw = headers.get(name)
        if raw is None or str(raw).strip() == "":
            continue
        try:
            return min(max(float(raw), 0.2), _MP_429_MAX_SLEEP)
        except (TypeError, ValueError):
            continue
    return min(_MP_RETRY_BASE_DELAY * (2 ** (attempt - 1)), _MP_429_MAX_SLEEP)


def _wb_send(method_u: str, url: str, **kwargs) -> requests.Response:
    if method_u == "GET":
        return requests.get(url, **kwargs)
    if method_u == "POST":
        return requests.post(url, **kwargs)
    if method_u == "PUT":
        return requests.put(url, **kwargs)
    if method_u == "PATCH":
        return requests.patch(url, **kwargs)
    raise ValueError(f"unsupported HTTP method: {method_u}")


def _wb_request(method: str, url: str, **kwargs) -> requests.Response:
    """GET/POST/PUT/PATCH с повторами при 429, обрыве TLS и транспорта."""
    transient = (
        req_exc.SSLError,
        req_exc.ConnectionError,
        req_exc.ChunkedEncodingError,
        req_exc.Timeout,
    )
    method_u = method.upper()
    for attempt in range(1, _MP_HTTP_RETRIES + 1):
        try:
            response = _wb_send(method_u, url, **kwargs)
        except transient as exc:
            logger.warning(
                "Wildberries %s %s — временная ошибка: %s (попытка %s/%s)",
                method_u,
                url,
                exc,
                attempt,
                _MP_HTTP_RETRIES,
            )
            if attempt >= _MP_HTTP_RETRIES:
                raise
            delay = min(_MP_RETRY_BASE_DELAY ** (attempt - 1), 30.0)
            time.sleep(delay)
            continue
        if response.status_code == 429 and attempt < _MP_HTTP_RETRIES:
            delay = _wb_retry_after_seconds(response, attempt=attempt)
            logger.warning(
                "Wildberries 429 %s — повтор через %.1fs (попытка %s/%s)",
                url,
                delay,
                attempt,
                _MP_HTTP_RETRIES,
            )
            time.sleep(delay)
            continue
        return response
    raise RuntimeError("unreachable")


def _parse_fbw_supply_id(raw: object) -> str:
    text = str(raw or "").strip()
    if not text:
        raise ValueError("Укажите ID поставки FBW")
    if re.search(r"WB-GI", text, re.IGNORECASE):
        raise ValueError("Нужен числовой ID поставки FBW из кабинета, не QR WB-GI-…")
    if not text.isdigit():
        raise ValueError("ID поставки FBW должен быть числом")
    return text


def _fbw_dict_list(raw: object, *keys: str) -> list[dict]:
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if not isinstance(raw, dict):
        return []
    for key in keys:
        inner = raw.get(key)
        if isinstance(inner, list):
            return [item for item in inner if isinstance(item, dict)]
        if isinstance(inner, dict):
            nested = _fbw_dict_list(inner, *keys)
            if nested:
                return nested
    return []


def _parse_wb_warehouse_ids(raw: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """Один или несколько id складов WB (через запятую / ; / пробел)."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        parts = [str(x).strip() for x in raw]
    else:
        text = str(raw).strip()
        if not text:
            return []
        parts = re.split(r"[,;\s]+", text)
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        wid = str(part or "").strip()
        if not wid or not is_value_configured(wid):
            continue
        if wid in seen:
            continue
        seen.add(wid)
        out.append(wid)
    return out


class WildberriesAdapter(MarketplaceAdapter):
    name = "wildberries"
    base_url = "https://marketplace-api.wildberries.ru"
    # Полный снимок сборочных заданий (GET /api/v3/orders + статусы) + reconcile в БД.
    supports_reserve_reconciliation = True

    def __init__(
        self,
        api_token: str,
        warehouse_id: str | list[str] | tuple[str, ...] = "",
        content_token: str = "",
    ) -> None:
        self.api_token = api_token
        self.warehouse_ids = _parse_wb_warehouse_ids(warehouse_id)
        # Совместимость: первый склад (старый код мог читать .warehouse_id).
        self.warehouse_id = self.warehouse_ids[0] if self.warehouse_ids else ""
        # Категория «Контент» для списка карточек (vendorCode → chrtId). Часто совпадает с Marketplace-токеном.
        self._content_token = (content_token.strip() or api_token).strip()
        self._vendor_chrt_cache: tuple[float, dict[str, list[int]]] | None = None

    def is_configured(self) -> bool:
        return is_value_configured(self.api_token)

    @staticmethod
    def _should_reserve(supplier_status: str | None, wb_status: str | None) -> bool:
        if supplier_status not in _RESERVE_SUPPLIER_STATUSES:
            return False
        if wb_status and wb_status in _WB_NO_RESERVE_STATUSES:
            return False
        return True

    def _fetch_assembly_orders_window(self, headers: dict[str, str], date_from: int, date_to: int) -> list[dict]:
        """GET /api/v3/orders с пагинацией (limit/next) за один 30-дневный интервал."""
        collected: list[dict] = []
        next_cursor = 0
        prev_next: int | None = None
        for _ in range(_MAX_ORDER_PAGES_PER_WINDOW):
            response = _wb_request(
                "GET",
                f"{self.base_url}/api/v3/orders",
                headers=headers,
                params={
                    "limit": _ORDERS_PAGE_LIMIT,
                    "next": next_cursor,
                    "dateFrom": date_from,
                    "dateTo": date_to,
                },
                timeout=90,
            )
            if not response.ok:
                raise _wb_http_error(response)
            data = response.json() or {}
            batch = data.get("orders") or []
            if not batch:
                break
            collected.extend(o for o in batch if isinstance(o, dict))
            try:
                next_cursor = int(data.get("next", 0))
            except (TypeError, ValueError):
                break
            if prev_next is not None and next_cursor == prev_next:
                break
            prev_next = next_cursor
        return collected

    def _fetch_all_assembly_orders(self, headers: dict[str, str]) -> list[dict]:
        now = int(time.time())
        day = 86400
        seen: set[int] = set()
        merged: list[dict] = []
        for w in range(_ORDER_HISTORY_WINDOWS):
            date_to = now - w * _ORDER_WINDOW_DAYS * day
            date_from = date_to - _ORDER_WINDOW_DAYS * day
            batch = self._fetch_assembly_orders_window(headers, date_from, date_to)
            for order in batch:
                oid = order.get("id")
                try:
                    oid_i = int(oid)
                except (TypeError, ValueError):
                    continue
                if oid_i in seen:
                    continue
                seen.add(oid_i)
                merged.append(order)
        return merged

    def _fetch_assembly_orders_between(self, headers: dict[str, str], date_from: int, date_to: int) -> list[dict]:
        """
        Заказы за [date_from, date_to] (unix), с разбиением на окна ≤30 суток (лимит WB на один запрос).
        Граница date_to — момент начала текущего синка, чтобы заказы во время проведения синка попали в следующий цикл.
        """
        if date_to <= date_from:
            return []
        seen: set[int] = set()
        merged: list[dict] = []
        window = _ORDER_WINDOW_DAYS * 86400
        start = date_from
        while start < date_to:
            end = min(start + window, date_to)
            batch = self._fetch_assembly_orders_window(headers, start, end)
            for order in batch:
                try:
                    oid_i = int(order.get("id"))
                except (TypeError, ValueError):
                    continue
                if oid_i in seen:
                    continue
                seen.add(oid_i)
                merged.append(order)
            start = end
        return merged

    def _build_actions_from_orders(
        self, headers: dict[str, str], orders: list[dict]
    ) -> list[ReservationAction]:
        order_ids: list[int] = []
        for order in orders:
            try:
                order_ids.append(int(order.get("id")))
            except (TypeError, ValueError):
                continue
        status_by_id = self._fetch_statuses(headers, order_ids)

        actions: list[ReservationAction] = []
        skipped_no_status = 0
        skipped_status = 0
        for order in orders:
            try:
                oid_i = int(order.get("id"))
            except (TypeError, ValueError):
                continue
            st = status_by_id.get(oid_i)
            if st is None:
                skipped_no_status += 1
                continue
            supplier_s, wb_s = st
            if not self._should_reserve(supplier_s, wb_s):
                skipped_status += 1
                continue

            order_id = str(oid_i)
            sku = str(
                order.get("supplierArticle")
                or order.get("article")
                or order.get("vendorCode")
                or ""
            ).strip()
            quantity = int(order.get("quantity", 1))
            if order_id and sku and quantity > 0:
                actions.append(
                    ReservationAction(
                        source=self.name,
                        external_order_id=f"{order_id}:{sku}",
                        sku=sku,
                        quantity=quantity,
                    )
                )

        if skipped_no_status:
            logger.warning(
                "Wildberries: %s сборок без строки в /orders/status (пропущены в резервах)",
                skipped_no_status,
            )
        logger.info(
            "Wildberries: сборок=%s, в резерв после фильтра статусов=%s (отсев по статусу=%s)",
            len(orders),
            len(actions),
            skipped_status,
        )
        return actions

    def fetch_reservations_full(self) -> list[ReservationAction]:
        if not self.is_configured():
            return []
        headers = {"Authorization": self.api_token}
        orders = self._fetch_all_assembly_orders(headers)
        return self._build_actions_from_orders(headers, orders)

    def fetch_reservations_delta(self, date_from: int, date_to: int) -> list[ReservationAction]:
        if not self.is_configured():
            return []
        headers = {"Authorization": self.api_token}
        orders = self._fetch_assembly_orders_between(headers, date_from, date_to)
        return self._build_actions_from_orders(headers, orders)

    def _fetch_statuses(
        self, headers: dict[str, str], order_ids: list[int]
    ) -> dict[int, tuple[str | None, str | None]]:
        """POST /api/v3/orders/status — до 1000 id за запрос."""
        out: dict[int, tuple[str | None, str | None]] = {}
        hdrs = {**headers, "Content-Type": "application/json"}
        for i in range(0, len(order_ids), _STATUS_BATCH):
            chunk = order_ids[i : i + _STATUS_BATCH]
            response = _wb_request(
                "POST",
                f"{self.base_url}/api/v3/orders/status",
                headers=hdrs,
                json={"orders": chunk},
                timeout=90,
            )
            if not response.ok:
                raise _wb_http_error(response)
            for row in (response.json() or {}).get("orders") or []:
                if not isinstance(row, dict):
                    continue
                try:
                    oid_i = int(row.get("id"))
                except (TypeError, ValueError):
                    continue
                sup = row.get("supplierStatus")
                wb = row.get("wbStatus")
                out[oid_i] = (
                    str(sup).strip() if sup is not None and str(sup).strip() else None,
                    str(wb).strip() if wb is not None and str(wb).strip() else None,
                )
        return out

    def fetch_new_reservations(self) -> list[ReservationAction]:
        """Полный снимок (совместимость с протоколом); координатор вызывает full/delta явно."""
        return self.fetch_reservations_full()

    def fetch_ready_to_ship_external_ids(self, active_external_ids: set[str]) -> set[str]:
        """
        Wildberries FBS: для ship отгружаем все активные позиции, которые уже не в статусе "new".
        Не используем /api/v3/supplies (может отдавать 400 в некоторых кабинетах/правах).
        Возвращаем subset активных external ids (формат "{orderId}:{sku}") по совпадению orderId.
        """
        if not self.is_configured() or not active_external_ids:
            return set()

        by_order_id: dict[int, set[str]] = {}
        for ext in active_external_ids:
            parts = ext.split(":", 1)
            if not parts or not parts[0].strip().isdigit():
                continue
            oid = int(parts[0].strip())
            by_order_id.setdefault(oid, set()).add(ext)

        if not by_order_id:
            return set()

        headers = {"Authorization": self.api_token}
        ready: set[str] = set()
        status_by_id = self._fetch_statuses(headers, list(by_order_id.keys()))
        for oid, ext_ids in by_order_id.items():
            status_pair = status_by_id.get(oid)
            if status_pair is None:
                continue
            supplier_s, _wb_s = status_pair
            supplier_norm = (supplier_s or "").strip().lower()
            if supplier_norm and supplier_norm != "new":
                ready.update(ext_ids)

        return ready

    def classify_left_reserve(self, posting_id: str) -> str | None:
        pid = str(posting_id or "").strip()
        if not pid or not pid.isdigit() or not self.is_configured():
            return None
        headers = {"Authorization": self.api_token}
        status_by_id = self._fetch_statuses(headers, [int(pid)])
        pair = status_by_id.get(int(pid))
        if pair is None:
            return None
        supplier_s, wb_s = pair
        supplier_norm = (supplier_s or "").strip().lower()
        wb_norm = (wb_s or "").strip().lower()
        cancel_supplier = {
            "cancel",
            "canceled",
            "cancelled",
            "defect",
            "declined_by_client",
        }
        cancel_wb = {
            "canceled",
            "canceled_by_client",
            "declined_by_client",
            "defect",
            "canceled_by_carrier",
        }
        ship_supplier = {"complete", "wbgo"}
        ship_wb = {
            "sold",
            "sorted",
            "ready_for_pickup",
            "accepted_by_carrier",
            "sent_to_carrier",
        }
        if supplier_norm in cancel_supplier or wb_norm in cancel_wb:
            return "cancel"
        if supplier_norm in ship_supplier or wb_norm in ship_wb:
            return "ship"
        if supplier_norm in {"new", "confirm"}:
            return None
        logger.warning("WB order %s unknown status supplier=%s wb=%s", pid, supplier_s, wb_s)
        return None

    @staticmethod
    def _lookup_chrts(vendor_map: dict[str, list[int]], sku: str) -> list[int]:
        s = sku.strip()
        if s in vendor_map:
            return vendor_map[s]
        low = s.lower()
        for k, v in vendor_map.items():
            if k.lower() == low:
                return v
        return []

    def _fetch_vendor_chrt_map(self) -> dict[str, list[int]]:
        """Собрать vendorCode -> [chrtId, ...] по каталогу карточек (Content API)."""
        if not self._content_token:
            return {}

        cursor_req: dict = {"limit": 100}
        merged: dict[str, list[int]] = {}

        while True:
            payload = {
                "settings": {
                    "sort": {"ascending": True},
                    "cursor": cursor_req,
                    "filter": {"withPhoto": -1},
                }
            }
            response = _wb_request(
                "POST",
                f"{_CONTENT_BASE}/content/v2/get/cards/list",
                headers={
                    "Authorization": self._content_token,
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=120,
            )
            if not response.ok:
                raise _wb_http_error(response)

            data = response.json() or {}
            for card in data.get("cards") or []:
                if not isinstance(card, dict):
                    continue
                vc = str(card.get("vendorCode") or "").strip()
                if not vc:
                    continue
                ids: list[int] = []
                for sz in card.get("sizes") or []:
                    if not isinstance(sz, dict):
                        continue
                    raw = sz.get("chrtID")
                    if raw is None:
                        raw = sz.get("chrtId")
                    if raw is None:
                        continue
                    try:
                        ids.append(int(raw))
                    except (TypeError, ValueError):
                        continue
                if ids:
                    merged.setdefault(vc, []).extend(ids)

            for vc, lst in list(merged.items()):
                seen: set[int] = set()
                uniq: list[int] = []
                for x in lst:
                    if x not in seen:
                        seen.add(x)
                        uniq.append(x)
                merged[vc] = uniq

            cur = data.get("cursor") or {}
            total = int(cur.get("total", 0))
            limit = int(cursor_req.get("limit", 100))
            if total < limit:
                break

            updated_at = cur.get("updatedAt")
            nm_id = cur.get("nmID")
            if updated_at is None or nm_id is None:
                logger.warning("Wildberries Content API: нет полей cursor для следующей страницы, обрыв каталога")
                break
            cursor_req = {"limit": limit, "updatedAt": updated_at, "nmID": nm_id}

        return merged

    def _get_vendor_chrt_map_cached(self) -> dict[str, list[int]]:
        now = time.monotonic()
        if self._vendor_chrt_cache is not None:
            ts, m = self._vendor_chrt_cache
            if now - ts < _VENDOR_CHRT_CACHE_TTL_SEC:
                return m
        if not self._content_token:
            return {}
        m = self._fetch_vendor_chrt_map()
        self._vendor_chrt_cache = (now, m)
        return m

    def _sku_to_chrt_amounts(
        self, sku: str, available: int, vendor_map: dict[str, list[int]]
    ) -> list[tuple[int, int]]:
        """Один sku в БД -> одна или несколько позиций chrtId с количеством."""
        if sku.isdigit():
            return [(int(sku), available)]
        chrt_ids = self._lookup_chrts(vendor_map, sku)
        if not chrt_ids:
            return []
        if len(chrt_ids) == 1:
            return [(chrt_ids[0], available)]
        n = len(chrt_ids)
        base, rem = divmod(available, n)
        return [(chrt_ids[i], base + (1 if i < rem else 0)) for i in range(n)]

    def sync_available_stock(self, available_stock_by_sku: dict[str, int]) -> None:
        if not self.is_configured() or not available_stock_by_sku:
            return
        if not self.warehouse_ids:
            logger.warning(
                "Wildberries: синк остатков пропущен — не задан WB_WAREHOUSE_ID "
                "(id склада из GET /api/v3/warehouses; можно несколько через запятую)"
            )
            return
        headers = {
            "Authorization": self.api_token,
            "Content-Type": "application/json",
        }

        vendor_map: dict[str, list[int]] = {}
        try:
            vendor_map = self._get_vendor_chrt_map_cached()
        except requests.HTTPError as exc:
            logger.warning("Wildberries: не удалось загрузить каталог карточек (Content): %s", exc)
        except requests.RequestException as exc:
            logger.warning("Wildberries: ошибка сети при загрузке каталога карточек: %s", exc)

        stocks_pairs: list[tuple[int, int]] = []
        unmapped: list[str] = []

        for sku, available in available_stock_by_sku.items():
            key = str(sku).strip()
            if not key:
                continue
            pairs = self._sku_to_chrt_amounts(key, max(available, 0), vendor_map)
            if not pairs:
                unmapped.append(key)
                continue
            stocks_pairs.extend(pairs)

        if unmapped and vendor_map:
            logger.info(
                "Wildberries: для части sku нет vendorCode в каталоге (первые 15): %s",
                unmapped[:15],
            )

        if not stocks_pairs:
            if unmapped:
                logger.warning(
                    "Wildberries: синк остатков пропущен — ни один артикул не сопоставлен с chrtId. "
                    "Проверьте, что product_stocks.sku = vendorCode в WB; для доступа к каталогу нужен токен "
                    "с правом «Контент» (или задайте WB_CONTENT_TOKEN). Резервы по артикулам при этом учитываются "
                    "корректно; обновление склада на WB требует сопоставления."
                )
            return

        merged: dict[int, int] = {}
        for cid, amt in stocks_pairs:
            merged[cid] = merged.get(cid, 0) + amt

        stocks_list = [{"chrtId": cid, "amount": amt} for cid, amt in merged.items()]

        errors: list[str] = []
        for warehouse_id in self.warehouse_ids:
            try:
                for i in range(0, len(stocks_list), _STOCKS_CHUNK):
                    chunk = stocks_list[i : i + _STOCKS_CHUNK]
                    payload = {"stocks": chunk}
                    response = _wb_request(
                        "PUT",
                        f"{self.base_url}/api/v3/stocks/{warehouse_id}",
                        headers=headers,
                        json=payload,
                        timeout=60,
                    )
                    if not response.ok:
                        raise _wb_http_error(response)
                logger.info(
                    "Wildberries: остатки отправлены на склад %s (%s позиций)",
                    warehouse_id,
                    len(stocks_list),
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("Wildberries: ошибка пуша остатков на склад %s", warehouse_id)
                errors.append(f"{warehouse_id}: {exc}")
        if errors:
            if len(errors) < len(self.warehouse_ids):
                logger.warning(
                    "Wildberries: остатки отправлены не на все склады: %s",
                    "; ".join(errors),
                )
            else:
                raise RuntimeError(
                    "Wildberries stock sync failed for warehouse(s): " + "; ".join(errors)
                )

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": self.api_token}

    def fetch_orders_by_ids(self, order_ids: list[int]) -> list[dict]:
        want = {int(x) for x in order_ids if int(x) > 0}
        if not want:
            return []
        found: dict[int, dict] = {}
        for order in self.fetch_new_assembly_orders():
            try:
                oid = int(order.get("id"))
            except (TypeError, ValueError):
                continue
            if oid in want:
                found[oid] = order
        remaining = want - set(found.keys())
        if remaining:
            headers = self._auth_headers()
            for order in self._fetch_all_assembly_orders(headers):
                try:
                    oid = int(order.get("id"))
                except (TypeError, ValueError):
                    continue
                if oid in remaining:
                    found[oid] = order
                    remaining.discard(oid)
                if not remaining:
                    break
        return [found[oid] for oid in order_ids if oid in found]

    def fetch_new_assembly_orders(self) -> list[dict]:
        if not self.is_configured():
            return []
        response = _wb_request(
            "GET",
            f"{self.base_url}/api/v3/orders/new",
            headers=self._auth_headers(),
            timeout=90,
        )
        if not response.ok:
            raise _wb_http_error(response)
        data = response.json() or {}
        return [item for item in data.get("orders") or [] if isinstance(item, dict)]

    def list_supplies(self, *, limit: int = 100, next_cursor: int = 0) -> tuple[list[dict], int]:
        if not self.is_configured():
            return [], 0
        response = _wb_request(
            "GET",
            f"{self.base_url}/api/v3/supplies",
            headers=self._auth_headers(),
            params={"limit": max(1, min(int(limit), 1000)), "next": int(next_cursor or 0)},
            timeout=90,
        )
        if not response.ok:
            raise _wb_http_error(response)
        data = response.json() or {}
        supplies = [item for item in data.get("supplies") or [] if isinstance(item, dict)]
        try:
            nxt = int(data.get("next") or 0)
        except (TypeError, ValueError):
            nxt = 0
        return supplies, nxt

    def list_open_supplies(self, *, max_items: int = 200) -> list[dict]:
        """Активные поставки (не закрытые) для выбора при «готово к отгрузке»."""
        out: list[dict] = []
        nxt = 0
        while len(out) < max_items:
            batch, nxt = self.list_supplies(limit=min(100, max_items - len(out)), next_cursor=nxt)
            if not batch:
                break
            for item in batch:
                if item.get("done"):
                    continue
                out.append(item)
                if len(out) >= max_items:
                    break
            if not nxt or nxt == 0:
                break
        return out

    def create_supply(self, name: str) -> str:
        text = str(name or "").strip()
        if not text:
            raise ValueError("Укажите название поставки WB")
        response = _wb_request(
            "POST",
            f"{self.base_url}/api/v3/supplies",
            headers={**self._auth_headers(), "Content-Type": "application/json"},
            json={"name": text[:128]},
            timeout=90,
        )
        if not response.ok:
            raise _wb_http_error(response)
        data = response.json() or {}
        supply_id = str(data.get("id") or "").strip()
        if not supply_id:
            raise ValueError("WB не вернул ID поставки")
        return supply_id

    def fetch_supply_order_ids(self, supply_id: str) -> list[int]:
        sid = str(supply_id or "").strip()
        if not sid:
            raise ValueError("Укажите поставку WB")
        response = _wb_request(
            "GET",
            f"{self.base_url}/api/marketplace/v3/supplies/{sid}/order-ids",
            headers=self._auth_headers(),
            timeout=90,
        )
        if not response.ok:
            raise _wb_http_error(response)
        data = response.json() or {}
        out: list[int] = []
        for raw in data.get("orderIds") or []:
            try:
                out.append(int(raw))
            except (TypeError, ValueError):
                continue
        return out

    def add_orders_to_supply(self, supply_id: str, order_ids: list[int]) -> None:
        sid = str(supply_id or "").strip()
        ids = [int(x) for x in order_ids if int(x) > 0]
        if not sid or not ids:
            return
        for i in range(0, len(ids), 100):
            chunk = ids[i : i + 100]
            response = _wb_request(
                "PATCH",
                f"{self.base_url}/api/marketplace/v3/supplies/{sid}/orders",
                headers={**self._auth_headers(), "Content-Type": "application/json"},
                json={"orders": chunk},
                timeout=90,
            )
            if not response.ok:
                raise _wb_http_error(response)

    def fetch_order_stickers_png(self, order_ids: list[int]) -> dict[int, dict[str, str]]:
        """orderId -> {barcode, partA, partB, png_b64}."""
        ids = [int(x) for x in order_ids if int(x) > 0]
        if not ids:
            return {}
        result: dict[int, dict[str, str]] = {}
        for i in range(0, len(ids), 100):
            chunk = ids[i : i + 100]
            response = _wb_request(
                "POST",
                f"{self.base_url}/api/v3/orders/stickers",
                headers={**self._auth_headers(), "Content-Type": "application/json"},
                params={"type": "png", "width": 58, "height": 40},
                json={"orders": chunk},
                timeout=120,
            )
            if not response.ok:
                raise _wb_http_error(response)
            for row in (response.json() or {}).get("stickers") or []:
                if not isinstance(row, dict):
                    continue
                try:
                    oid = int(row.get("orderId"))
                except (TypeError, ValueError):
                    continue
                file_b64 = str(row.get("file") or "")
                if not file_b64:
                    continue
                result[oid] = {
                    "barcode": str(row.get("barcode") or ""),
                    "partA": str(row.get("partA") or ""),
                    "partB": str(row.get("partB") or ""),
                    "png_b64": file_b64,
                }
        return result

    def fetch_supply(self, supply_id: str) -> dict:
        sid = str(supply_id or "").strip()
        if not sid:
            raise ValueError("Укажите поставку WB")
        response = _wb_request(
            "GET",
            f"{self.base_url}/api/v3/supplies/{sid}",
            headers=self._auth_headers(),
            timeout=90,
        )
        if not response.ok:
            raise _wb_mp_http_error(response)
        data = response.json() or {}
        if not isinstance(data, dict):
            raise ValueError("Некорректный ответ WB по поставке")
        return data

    def list_fbs_shipping_points(self, *, city: str, cargo_type: int = 1) -> list[dict]:
        text = str(city or "").strip()
        if not text:
            return []
        try:
            cargo = int(cargo_type)
        except (TypeError, ValueError):
            cargo = 1
        if cargo not in (1, 2, 3):
            cargo = 1
        response = _wb_request(
            "GET",
            f"{self.base_url}/api/marketplace/v3/fbs/shipping-points",
            headers=self._auth_headers(),
            params={"city": text, "cargoType": cargo},
            timeout=90,
        )
        if not response.ok:
            raise _wb_mp_http_error(response)
        return _parse_shipping_points(response.json())

    def list_supply_shipping_points(
        self,
        supply_id: str,
        *,
        city: str,
        office_type: str = "sc,sw,pp,pfc,gpp",
        shipping_dt: str | None = None,
    ) -> list[dict]:
        sid = str(supply_id or "").strip()
        text = str(city or "").strip()
        if not sid or not text:
            return []
        params: dict[str, str] = {"city": text}
        office = str(office_type or "").strip()
        if office:
            params["officeType"] = office
        date_text = str(shipping_dt or "").strip()
        if date_text:
            params["shippingDt"] = date_text
        response = _wb_request(
            "GET",
            f"{self.base_url}/api/marketplace/v3/fbs/supplies/{sid}/shipping-points",
            headers=self._auth_headers(),
            params=params,
            timeout=90,
        )
        if response.status_code == 400 and "officeType" in params:
            params.pop("officeType", None)
            response = _wb_request(
                "GET",
                f"{self.base_url}/api/marketplace/v3/fbs/supplies/{sid}/shipping-points",
                headers=self._auth_headers(),
                params=params,
                timeout=90,
            )
        if not response.ok:
            raise _wb_mp_http_error(response)
        return _parse_shipping_points(response.json())

    def set_supplies_shipping_method(self, items: list[dict]) -> dict:
        payload_items: list[dict] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("supplyId") or item.get("supply_id") or "").strip()
            shipping_dt = str(item.get("shippingDt") or item.get("shipping_dt") or "").strip()
            shipping_type = str(
                item.get("shippingType") or item.get("shipping_type") or ""
            ).strip()
            raw_point = item.get("shippingPointId")
            if raw_point is None:
                raw_point = item.get("shipping_point_id")
            try:
                point_id = int(raw_point)
            except (TypeError, ValueError) as exc:
                raise ValueError("Укажите пункт сдачи") from exc
            if not sid or not shipping_dt or not shipping_type:
                raise ValueError("Неполные параметры отгрузки поставки")
            payload_items.append(
                {
                    "supplyId": sid,
                    "shippingDt": shipping_dt,
                    "shippingPointId": point_id,
                    "shippingType": shipping_type,
                }
            )
        if not payload_items:
            raise ValueError("Нет поставок для параметров отгрузки")
        merged: list[dict] = []
        for i in range(0, len(payload_items), 100):
            chunk = payload_items[i : i + 100]
            response = _wb_request(
                "PATCH",
                f"{self.base_url}/api/marketplace/v3/fbs/supplies/shipping-method",
                headers={**self._auth_headers(), "Content-Type": "application/json"},
                json={"data": chunk},
                timeout=90,
            )
            if not response.ok:
                raise _wb_mp_http_error(response)
            if not (response.content or b"").strip():
                continue
            data = response.json() or {}
            if isinstance(data, dict):
                merged.append(data)
        return {"results": _shipping_batch_results(merged)}

    def set_supplies_waybill(self, items: list[dict]) -> dict:
        payload_items: list[dict] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("supplyId") or item.get("supply_id") or "").strip()
            uuid = str(item.get("waybillUuid") or item.get("waybill_uuid") or "").strip()
            if not sid or not uuid:
                raise ValueError("Укажите поставку и УИД ТРН")
            payload_items.append({"supplyId": sid, "waybillUuid": uuid})
        if not payload_items:
            raise ValueError("Нет поставок для УИД ТРН")
        merged: list[dict] = []
        for i in range(0, len(payload_items), 100):
            chunk = payload_items[i : i + 100]
            response = _wb_request(
                "PATCH",
                f"{self.base_url}/api/marketplace/v3/fbs/supplies/waybill",
                headers={**self._auth_headers(), "Content-Type": "application/json"},
                json={"data": chunk},
                timeout=90,
            )
            if not response.ok:
                raise _wb_mp_http_error(response)
            if not (response.content or b"").strip():
                continue
            data = response.json() or {}
            if isinstance(data, dict):
                merged.append(data)
        return {"results": _shipping_batch_results(merged)}

    def deliver_supply(self, supply_id: str) -> None:
        sid = str(supply_id or "").strip()
        if not sid:
            raise ValueError("Укажите поставку WB")
        response = _wb_request(
            "PATCH",
            f"{self.base_url}/api/v3/supplies/{sid}/deliver",
            headers=self._auth_headers(),
            timeout=90,
        )
        if not response.ok:
            raise _wb_mp_http_error(response)

    def fetch_supply_barcode(self, supply_id: str, *, sticker_type: str = "png") -> dict[str, str]:
        sid = str(supply_id or "").strip()
        if not sid:
            raise ValueError("Укажите поставку WB")
        kind = str(sticker_type or "png").strip().lower() or "png"
        response = _wb_request(
            "GET",
            f"{self.base_url}/api/v3/supplies/{sid}/barcode",
            headers=self._auth_headers(),
            params={"type": kind},
            timeout=90,
        )
        if not response.ok:
            raise _wb_mp_http_error(response)
        data = response.json() or {}
        if not isinstance(data, dict):
            raise ValueError(f"WB не вернул QR поставки {sid}")
        file_b64 = str(data.get("file") or data.get("barcodeFile") or "").strip()
        if not file_b64:
            raise ValueError(f"WB не вернул QR поставки {sid}")
        return {
            "barcode": str(data.get("barcode") or "").strip(),
            "png_b64": file_b64,
        }

    # Публичный FBW API (supplies-api) — только чтение поставки, товаров и уже
    # созданных коробов. Создать короба, записать состав и даты этими методами нельзя.
    _FBW_BASE = "https://supplies-api.wildberries.ru"

    def _fbw_get_json(self, path: str, *, params: dict[str, str] | None = None) -> object:
        if not self.is_configured():
            raise ValueError("Wildberries не настроен")
        response = _wb_request(
            "GET",
            f"{self._FBW_BASE}{path}",
            headers=self._auth_headers(),
            timeout=90,
            params=params,
        )
        if not response.ok:
            raise _fbw_http_error(response)
        return response.json()

    def _fbw_get_json_supply(self, path: str) -> object:
        """GET поставки FBW; при 404 повторяет с isPreorderID=true (ID заказа, не поставки)."""
        try:
            return self._fbw_get_json(path)
        except requests.HTTPError as exc:
            resp = exc.response
            if resp is None or resp.status_code != 404:
                raise
            return self._fbw_get_json(path, params={"isPreorderID": "true"})

    def fetch_fbw_supply(self, supply_id: str | int) -> dict:
        sid = _parse_fbw_supply_id(supply_id)
        data = self._fbw_get_json_supply(f"/api/v1/supplies/{sid}")
        if not isinstance(data, dict):
            raise ValueError("Некорректный ответ WB по поставке FBW")
        return data

    def fetch_fbw_supply_goods(self, supply_id: str | int) -> list[dict]:
        sid = _parse_fbw_supply_id(supply_id)
        return _fbw_dict_list(
            self._fbw_get_json_supply(f"/api/v1/supplies/{sid}/goods"),
            "goods",
            "items",
            "data",
        )

    def update_card_description(self, vendor_code: str, description: str) -> str:
        """Меняет описание карточки WB. Остальные поля перечитываются и отправляются как есть."""
        sku = str(vendor_code or "").strip()
        if not sku:
            raise ValueError("У товара нет артикула")
        if not self._content_token:
            raise ValueError("Нет токена контента Wildberries")
        cards = self._find_content_cards(sku)
        if not cards:
            raise ValueError(f"Карточка Wildberries с артикулом {sku} не найдена")
        updated: list[str] = []
        for card in cards:
            payload = wb_card_description_payload(card, description)
            self._post_content_card_update(payload)
            nm_id = card.get("nmID")
            if nm_id is not None:
                updated.append(str(nm_id))
        if len(updated) <= 1:
            return "Описание обновлено"
        return "Описание обновлено в карточках " + ", ".join(updated)

    def _content_headers(self) -> dict[str, str]:
        return {"Authorization": self._content_token, "Content-Type": "application/json"}

    def _find_content_cards(self, vendor_code: str) -> list[dict]:
        wanted = vendor_code.casefold()
        response = self._content_request(
            "POST",
            f"{_CONTENT_BASE}/content/v2/get/cards/list",
            json={
                "settings": {
                    "cursor": {"limit": 100},
                    "filter": {"textSearch": vendor_code, "withPhoto": -1},
                }
            },
        )
        data = response.json() or {}
        found: list[dict] = []
        for card in data.get("cards") or []:
            if not isinstance(card, dict):
                continue
            code = str(card.get("vendorCode") or "").strip()
            if code.casefold() == wanted:
                found.append(card)
        return found

    def _post_content_card_update(self, payload: dict) -> None:
        response = self._content_request(
            "POST",
            f"{_CONTENT_BASE}/content/v2/cards/update",
            json=[payload],
        )
        try:
            body = response.json()
        except Exception:
            body = {}
        if isinstance(body, dict) and body.get("error"):
            text = str(body.get("errorText") or body.get("additionalErrors") or "").strip()
            raise ValueError(text or "Wildberries не принял описание")

    def _content_request(self, method: str, url: str, *, json: object) -> requests.Response:
        response: requests.Response | None = None
        for attempt in range(4):
            response = _wb_request(
                method,
                url,
                headers=self._content_headers(),
                json=json,
                timeout=90,
            )
            if response.status_code != 429:
                break
            time.sleep(min(6 * (attempt + 1), 20))
        if response is None or not response.ok:
            raise ValueError(_wb_error_text(response))
        return response

    def fetch_fbw_supply_packages(self, supply_id: str | int) -> list[dict]:
        sid = _parse_fbw_supply_id(supply_id)
        return _fbw_dict_list(
            self._fbw_get_json_supply(f"/api/v1/supplies/{sid}/package"),
            "packages",
            "package",
            "items",
            "data",
        )
