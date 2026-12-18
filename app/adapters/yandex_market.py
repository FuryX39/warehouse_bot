import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import requests

from app.adapters.base import MarketplaceAdapter, ReservationAction, is_value_configured

logger = logging.getLogger(__name__)

# Лимит Yandex: не больше 30 суток между fromDate и toDate (формат DD-MM-YYYY).
_ORDER_LIST_SPAN_DAYS = 30
# Для этого эндпоинта кампаний используем поддерживаемый статус PROCESSING.
_RESERVE_ORDER_STATUSES: tuple[str, ...] = ("PROCESSING",)
# Не резервируем отмены/просрочки/отказы и прочие причины, где товар уже не должен держаться в резерве.
# Заказы для формирования FBS-списка/этикеток: «готовы к сборке».
YANDEX_AWAITING_ASSEMBLY_STATUS = "PROCESSING"
YANDEX_AWAITING_ASSEMBLY_SUBSTATUS = "STARTED"
YANDEX_LABEL_FORMATS: tuple[str, ...] = ("A9_HORIZONTALLY", "A9", "A7", "A4")

_NO_RESERVE_SUBSTATUS_PREFIXES: tuple[str, ...] = (
    "PENDING_CANCELLED",
    "SHOP_PENDING_CANCELLED",
    "PROCESSING_EXPIRED",
    "PENDING_EXPIRED",
    "RESERVATION_EXPIRED",
    "RESERVATION_FAILED",
    "USER_",
    "SHOP_FAILED",
    "DELIVERY_",
    "WAREHOUSE_FAILED",
)


@dataclass(frozen=True)
class YandexFbsItem:
    item_id: int
    sku: str
    quantity: int


@dataclass(frozen=True)
class YandexFbsOrder:
    order_id: str
    status: str
    substatus: str
    lines: tuple[tuple[str, int], ...]
    items: tuple[YandexFbsItem, ...] = ()


class YandexMarketAdapter(MarketplaceAdapter):
    name = "yandex_market"
    base_url = "https://api.partner.market.yandex.ru"
    supports_reserve_reconciliation = True
    # У Яндекса дельта сейчас реализована тем же полным снимком, поэтому reconcile нужен в каждом цикле.
    reconcile_on_delta = True
    awaiting_assembly_substatus = "STARTED"

    def __init__(self, campaign_id: str, api_key: str) -> None:
        self.campaign_id = campaign_id
        self.api_key = api_key
        self._business_id: int | None = None

    def is_configured(self) -> bool:
        return is_value_configured(self.campaign_id) and is_value_configured(self.api_key)

    def _headers(self) -> dict[str, str]:
        return {
            "Api-Key": self.api_key,
            "Content-Type": "application/json",
        }

    @staticmethod
    def _orders_date_range_query() -> dict[str, str]:
        today = datetime.now(timezone.utc).date()
        # В API Яндекса toDate фактически является исключающей границей:
        # toDate=сегодня возвращает заказы только по вчера включительно.
        # Запрашиваем до завтра, сохраняя максимально допустимый интервал 30 суток.
        end = today + timedelta(days=1)
        start = end - timedelta(days=_ORDER_LIST_SPAN_DAYS)
        fmt = "%d-%m-%Y"
        return {"fromDate": start.strftime(fmt), "toDate": end.strftime(fmt)}

    def _iter_orders(
        self,
        *,
        status: str = YANDEX_AWAITING_ASSEMBLY_STATUS,
    ):
        """Постраничный обход заказов кампании."""
        if not self.is_configured():
            return
        headers = self._headers()
        limit = 50
        page_token: str | None = None
        while True:
            params: dict[str, str | int] = {
                "status": status,
                "limit": limit,
                **self._orders_date_range_query(),
            }
            if page_token:
                params["pageToken"] = page_token
            response = requests.get(
                f"{self.base_url}/campaigns/{self.campaign_id}/orders",
                headers=headers,
                params=params,
                timeout=30,
            )
            response.raise_for_status()
            body = response.json() or {}
            for order in body.get("orders", []) or []:
                yield order
            paging = body.get("paging") or {}
            next_token = str(paging.get("nextPageToken") or "").strip()
            if not next_token:
                break
            page_token = next_token

    def fetch_reservations_full(self) -> list[ReservationAction]:
        if not self.is_configured():
            return []
        actions_by_external_id: dict[str, ReservationAction] = {}
        for status in _RESERVE_ORDER_STATUSES:
            for order in self._iter_orders(status=status):
                for action in self._orders_to_actions([order]):
                    actions_by_external_id[action.external_order_id] = action
        return list(actions_by_external_id.values())

    def fetch_reservations_delta(self, date_from: int, date_to: int) -> list[ReservationAction]:
        """
        API отдаёт заказы в PROCESSING целиком; дельта = тот же запрос (как Ozon), reconcile реже — в координаторе.
        """
        _ = date_from
        _ = date_to
        return self.fetch_reservations_full()

    def fetch_new_reservations(self) -> list[ReservationAction]:
        return self.fetch_reservations_full()

    @staticmethod
    def _orders_to_actions(orders: list) -> list[ReservationAction]:
        src = "yandex_market"
        actions: list[ReservationAction] = []
        for order in orders:
            substatus = str(order.get("substatus") or "").strip().upper()
            if substatus and any(substatus.startswith(prefix) for prefix in _NO_RESERVE_SUBSTATUS_PREFIXES):
                continue
            order_id = str(order.get("id", ""))
            for item in order.get("items", []):
                sku = str(item.get("offerId") or item.get("shopSku") or "").strip()
                quantity = int(item.get("count", 0))
                if order_id and sku and quantity > 0:
                    actions.append(
                        ReservationAction(
                            source=src,
                            external_order_id=f"{order_id}:{sku}",
                            sku=sku,
                            quantity=quantity,
                        )
                    )
        return actions

    def fetch_ready_to_ship_external_ids(self) -> set[str]:
        """
        Yandex Market: вернуть external ids заказов в ожидании сборки (substatus=STARTED).
        Берём все PROCESSING и фильтруем STARTED локально, чтобы не зависеть от
        серверной интерпретации query-параметра substatus.
        Формат id: "{orderId}:{sku}".
        """
        if not self.is_configured():
            return set()
        external_ids: set[str] = set()
        for order in self._iter_orders(status=YANDEX_AWAITING_ASSEMBLY_STATUS):
            substatus = str(order.get("substatus") or "").strip().upper()
            if substatus != self.awaiting_assembly_substatus:
                continue
            order_id = str(order.get("id", "")).strip()
            if not order_id:
                continue
            for item in order.get("items", []) or []:
                sku = str(item.get("offerId") or item.get("shopSku") or "").strip()
                qty = int(item.get("count", 0))
                if sku and qty > 0:
                    external_ids.add(f"{order_id}:{sku}")
        return external_ids

    def list_awaiting_assembly_orders(
        self,
        *,
        substatus: str = YANDEX_AWAITING_ASSEMBLY_SUBSTATUS,
    ) -> list[YandexFbsOrder]:
        """
        FBS-заказы для списка/этикеток (PROCESSING + substatus STARTED по умолчанию).
        Одна запись на order_id (в заказе может быть несколько SKU).
        """
        if not self.is_configured():
            return []
        want_sub = str(substatus or YANDEX_AWAITING_ASSEMBLY_SUBSTATUS).strip().upper()
        by_order: dict[str, YandexFbsOrder] = {}

        for order in self._iter_orders(status=YANDEX_AWAITING_ASSEMBLY_STATUS):
            order_sub = str(order.get("substatus") or "").strip().upper()
            if order_sub != want_sub:
                continue
            order_id = str(order.get("id", "")).strip()
            if not order_id:
                continue
            line_map: dict[str, int] = {}
            item_map: dict[int, YandexFbsItem] = {}
            if order_id in by_order:
                for sku, qty in by_order[order_id].lines:
                    line_map[sku] = line_map.get(sku, 0) + qty
                item_map = {item.item_id: item for item in by_order[order_id].items}
            for item in order.get("items", []) or []:
                sku = str(item.get("offerId") or item.get("shopSku") or "").strip()
                qty = int(item.get("count", 0))
                if not sku or qty <= 0:
                    continue
                line_map[sku] = line_map.get(sku, 0) + qty
                try:
                    item_id = int(item.get("id"))
                except (TypeError, ValueError):
                    item_id = 0
                if item_id > 0:
                    existing_item = item_map.get(item_id)
                    item_map[item_id] = YandexFbsItem(
                        item_id=item_id,
                        sku=sku,
                        quantity=qty + (existing_item.quantity if existing_item else 0),
                    )
            if not line_map:
                continue
            lines = tuple(sorted(line_map.items(), key=lambda x: x[0]))
            by_order[order_id] = YandexFbsOrder(
                order_id=order_id,
                status=YANDEX_AWAITING_ASSEMBLY_STATUS,
                substatus=order_sub,
                lines=lines,
                items=tuple(item_map.values()),
            )

        return sorted(by_order.values(), key=lambda o: o.order_id)

    def set_order_unit_boxes(self, order: YandexFbsOrder) -> list[int]:
        """
        Разложить заказ по одной целой товарной единице в коробку.

        Возвращает boxId в том же порядке, в котором идут единицы в order.items.
        Статус заказа этот метод не меняет.
        """
        if not self.is_configured():
            return []
        boxes: list[dict] = []
        for item in order.items:
            for _ in range(item.quantity):
                boxes.append({"items": [{"id": item.item_id, "fullCount": 1}]})
        expected_units = sum(qty for _, qty in order.lines)
        if not boxes or len(boxes) != expected_units:
            raise ValueError(
                f"Заказ {order.order_id}: Яндекс не вернул ID товарных позиций, "
                "невозможно создать отдельную коробку для каждой единицы"
            )

        response = requests.put(
            f"{self.base_url}/v2/campaigns/{self.campaign_id}/orders/{order.order_id}/boxes",
            headers=self._headers(),
            json={"boxes": boxes},
            timeout=60,
        )
        response.raise_for_status()
        body = response.json() or {}
        result_boxes = ((body.get("result") or {}).get("boxes") or [])
        box_ids: list[int] = []
        for box in result_boxes:
            try:
                box_id = int(box.get("boxId"))
            except (AttributeError, TypeError, ValueError):
                continue
            if box_id > 0:
                box_ids.append(box_id)
        if len(box_ids) != len(boxes):
            raise ValueError(
                f"Заказ {order.order_id}: Яндекс создал {len(box_ids)} коробок "
                f"вместо {len(boxes)}"
            )
        return box_ids

    def fetch_box_label_pdf(
        self,
        order_id: str,
        box_id: int,
        *,
        label_format: str = "A9_HORIZONTALLY",
    ) -> bytes:
        """Получить одностраничный ярлык конкретной коробки, не меняя статус заказа."""
        fmt = (label_format or "A9_HORIZONTALLY").strip()
        if fmt not in YANDEX_LABEL_FORMATS:
            fmt = "A9_HORIZONTALLY"
        response = requests.get(
            (
                f"{self.base_url}/v2/campaigns/{self.campaign_id}/orders/{order_id}"
                f"/delivery/shipments/0/boxes/{int(box_id)}/label"
            ),
            headers=self._headers(),
            params={"format": fmt},
            timeout=90,
        )
        response.raise_for_status()
        content = response.content
        if not content or not content.startswith(b"%PDF"):
            raise ValueError(
                f"Заказ {order_id}, коробка {box_id}: Яндекс вернул некорректный PDF ярлыка"
            )
        return content

    def fetch_order_label_pdf_parts(
        self,
        order_ids: list[str],
        *,
        label_format: str = "A9_HORIZONTALLY",
    ) -> tuple[list[tuple[str, bytes]], list[str]]:
        """
        PDF-этикетки FBS: GET /v2/campaigns/{campaignId}/orders/{orderId}/delivery/labels.
        Порядок order_ids сохраняется.
        """
        if not self.is_configured():
            return [], ["Yandex Market API не настроен (YANDEX_CAMPAIGN_ID / YANDEX_API_KEY)"]
        unique = list(dict.fromkeys(str(o).strip() for o in order_ids if str(o).strip()))
        if not unique:
            return [], []

        fmt = (label_format or "A9_HORIZONTALLY").strip()
        if fmt not in YANDEX_LABEL_FORMATS:
            fmt = "A9_HORIZONTALLY"

        headers = self._headers()
        parts: list[tuple[str, bytes]] = []
        warnings: list[str] = []

        for order_id in unique:
            try:
                response = requests.get(
                    f"{self.base_url}/v2/campaigns/{self.campaign_id}/orders/{order_id}/delivery/labels",
                    headers=headers,
                    params={"format": fmt},
                    timeout=90,
                )
                response.raise_for_status()
            except requests.RequestException as exc:
                detail = str(exc)
                resp = getattr(exc, "response", None)
                if resp is not None:
                    body = (resp.text or "").strip()[:500]
                    if body:
                        detail = f"{detail}; {body}"
                warnings.append(f"Заказ {order_id}: {detail}")
                continue

            content = response.content
            if not content:
                warnings.append(f"Пустой PDF для заказа {order_id}")
                continue
            if not content.startswith(b"%PDF"):
                warnings.append(
                    f"Ответ не похож на PDF для заказа {order_id} "
                    f"(Content-Type: {response.headers.get('Content-Type', '')})"
                )
                continue
            parts.append((f"yandex_label_{order_id}.pdf", content))

        return parts, warnings

    def sync_available_stock(self, available_stock_by_sku: dict[str, int]) -> None:
        if not self.is_configured() or not available_stock_by_sku:
            return
        headers = self._headers()
        payload = {
            "skus": [
                {
                    "sku": sku,
                    "items": [{"count": max(available, 0)}],
                }
                for sku, available in available_stock_by_sku.items()
            ]
        }
        response = requests.put(
            f"{self.base_url}/campaigns/{self.campaign_id}/offers/stocks",
            headers=headers,
            json=payload,
            timeout=30,
        )
        response.raise_for_status()

    def fetch_order(self, posting_id: str) -> dict | None:
        """GET /campaigns/{id}/orders/{orderId} — состав заказа и статус."""
        pid = str(posting_id or "").strip()
        if not pid or not self.is_configured():
            return None
        try:
            response = requests.get(
                f"{self.base_url}/campaigns/{self.campaign_id}/orders/{pid}",
                headers=self._headers(),
                timeout=30,
            )
            response.raise_for_status()
        except requests.RequestException:
            logger.warning("Yandex order get failed order=%s", pid, exc_info=True)
            return None
        body = response.json() or {}
        order = body.get("order") or body
        return order if isinstance(order, dict) else None

    def fetch_business_id(self) -> int | None:
        if self._business_id:
            return self._business_id
        if not self.is_configured():
            return None
        try:
            response = requests.get(
                f"{self.base_url}/campaigns/{self.campaign_id}",
                headers=self._headers(),
                timeout=30,
            )
            response.raise_for_status()
        except requests.RequestException:
            logger.warning("Yandex campaign get failed", exc_info=True)
            return None
        body = response.json() or {}
        campaign = body.get("campaign") if isinstance(body.get("campaign"), dict) else body
        business = campaign.get("business") if isinstance(campaign.get("business"), dict) else {}
        raw = business.get("id") or campaign.get("businessId") or body.get("businessId")
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return None
        if value <= 0:
            return None
        self._business_id = value
        return value

    def fetch_offer_snapshots(self, offer_ids: list[str]) -> list[dict]:
        """POST /v2/businesses/{id}/offer-mappings — категория и габариты для тарифов."""
        ids = [str(x).strip() for x in offer_ids if str(x or "").strip()]
        if not ids or not self.is_configured():
            return []
        business_id = self.fetch_business_id()
        if not business_id:
            return []
        try:
            response = requests.post(
                f"{self.base_url}/v2/businesses/{business_id}/offer-mappings",
                headers=self._headers(),
                json={"offerIds": ids},
                params={"limit": min(len(ids), 100)},
                timeout=30,
            )
            response.raise_for_status()
        except requests.RequestException:
            logger.warning("Yandex offer-mappings failed ids=%s", ids[:5], exc_info=True)
            return []
        body = response.json() or {}
        rows = ((body.get("result") or {}).get("offerMappings")) or body.get("offerMappings") or []
        out: list[dict] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            offer = row.get("offer") if isinstance(row.get("offer"), dict) else {}
            mapping = row.get("mapping") if isinstance(row.get("mapping"), dict) else {}
            offer_id = str(offer.get("offerId") or row.get("offerId") or "").strip()
            category = mapping.get("marketCategoryId") or offer.get("marketCategoryId")
            out.append(
                {
                    "offerId": offer_id,
                    "marketCategoryId": category,
                    "weightDimensions": offer.get("weightDimensions")
                    if isinstance(offer.get("weightDimensions"), dict)
                    else {},
                    "mapping": mapping,
                    "offer": offer,
                }
            )
        return out

    def calculate_tariffs(self, offers: list[dict]) -> dict | None:
        """POST /v2/tariffs/calculate — примерная стоимость услуг Маркета."""
        if not offers or not self.is_configured():
            return None
        try:
            campaign_id = int(str(self.campaign_id).strip())
        except (TypeError, ValueError):
            return None
        try:
            response = requests.post(
                f"{self.base_url}/v2/tariffs/calculate",
                headers=self._headers(),
                json={
                    "parameters": {"campaignId": campaign_id},
                    "offers": offers,
                },
                timeout=30,
            )
            response.raise_for_status()
        except requests.RequestException:
            logger.warning("Yandex tariffs calculate failed", exc_info=True)
            return None
        body = response.json() or {}
        return body if isinstance(body, dict) else None

    def classify_left_reserve(self, posting_id: str) -> str | None:
        pid = str(posting_id or "").strip()
        if not pid or not self.is_configured():
            return None
        order = self.fetch_order(pid)
        if not order:
            return None
        status = str(order.get("status") or "").strip().upper()
        substatus = str(order.get("substatus") or "").strip().upper()
        if any(substatus.startswith(p) for p in _NO_RESERVE_SUBSTATUS_PREFIXES):
            if substatus.startswith("DELIVERY_") or status in {"DELIVERED", "DELIVERY"}:
                return "ship"
            return "cancel"
        if status in {"CANCELLED", "CANCELED", "REJECTED"}:
            return "cancel"
        if status in {"DELIVERED", "DELIVERY", "PICKUP"} or substatus.startswith("DELIVERY_"):
            return "ship"
        if status == "PROCESSING" and substatus == "STARTED":
            return None
        logger.warning("Yandex order %s unknown status=%s sub=%s", pid, status, substatus)
        return None

    def update_offer_description(self, offer_id: str, description: str) -> str:
        """Меняет описание товара в кабинете. Остальные поля карточки не передаются и не стираются."""
        offer = str(offer_id or "").strip()
        if not offer:
            raise ValueError("У товара нет артикула")
        if not self.is_configured():
            raise ValueError("Яндекс Маркет не настроен")
        business_id = self.fetch_business_id()
        if not business_id:
            raise ValueError("Не удалось определить кабинет Яндекс Маркета")
        try:
            listed = requests.post(
                f"{self.base_url}/v2/businesses/{business_id}/offer-mappings",
                headers=self._headers(),
                json={"offerIds": [offer]},
                params={"limit": 10},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise ValueError(f"Яндекс Маркет: {exc}") from exc
        if not listed.ok:
            detail = (listed.text or "").strip()[:500] or listed.reason
            raise ValueError(f"Яндекс Маркет: {listed.status_code} {detail}")
        listed_body = listed.json() or {}
        rows = ((listed_body.get("result") or {}).get("offerMappings")) or listed_body.get("offerMappings") or []
        found = False
        for row in rows:
            if not isinstance(row, dict):
                continue
            item = row.get("offer") if isinstance(row.get("offer"), dict) else {}
            offer_id = str(item.get("offerId") or row.get("offerId") or "").strip()
            if offer_id.casefold() == offer.casefold():
                found = True
                break
        if not found:
            raise ValueError(f"Карточка Яндекс Маркета с артикулом {offer} не найдена")
        try:
            response = requests.post(
                f"{self.base_url}/v2/businesses/{business_id}/offer-mappings/update",
                headers=self._headers(),
                json={"offerMappings": [{"offer": {"offerId": offer, "description": description}}]},
                timeout=60,
            )
        except requests.RequestException as exc:
            raise ValueError(f"Яндекс Маркет: {exc}") from exc
        body_text = (response.text or "").strip()
        try:
            body = response.json() if response.content else {}
        except Exception:
            body = {}
        if not response.ok:
            detail = body_text[:500] if body_text else response.reason
            raise ValueError(f"Яндекс Маркет: {response.status_code} {detail}")
        if not isinstance(body, dict):
            body = {}
        if str(body.get("status") or "").upper() == "ERROR" or body.get("errors"):
            raise ValueError(_yandex_update_error(body) or "Яндекс Маркет не принял описание")
        return "Описание обновлено. На витрине появится в течение нескольких минут"


def _yandex_update_error(body: dict) -> str:
    parts: list[str] = []
    for row in body.get("results") or []:
        if not isinstance(row, dict):
            continue
        offer = str(row.get("offerId") or "").strip()
        for err in row.get("errors") or []:
            if isinstance(err, dict):
                text = str(err.get("message") or err.get("code") or "").strip()
            else:
                text = str(err).strip()
            if text:
                parts.append(f"{offer}: {text}" if offer else text)
    for err in body.get("errors") or []:
        if isinstance(err, dict):
            text = str(err.get("message") or err.get("code") or "").strip()
        else:
            text = str(err).strip()
        if text:
            parts.append(text)
    return "; ".join(parts)[:500]
