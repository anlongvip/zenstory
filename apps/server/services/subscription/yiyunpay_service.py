"""屹芸付 V2 (RSA) checkout, notifications, and signed order queries."""

import base64
import logging
import re
import time
from collections.abc import Mapping

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from sqlmodel import Session

from config.payment_settings import YIYUNPAY_CHECKOUT_ACTION, YIYUNPAY_ORDER_QUERY_ENDPOINT, YiyunpaySettings
from models.payment import PaymentOrder
from services.subscription.payment_fulfillment import (
    CallbackError,
    PaymentError,
    PaymentSyncError,
    SyncOutcome,
    create_alipay_order,
    format_yuan,
    settle_paid_order,
    yuan_to_cents,
)
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)
_TIMESTAMP = re.compile(r"[0-9]{10}")
_ORDER_NUMBER = re.compile(r"[0-9]{1,32}")
_FIELD_NAME = re.compile(r"[a-zA-Z0-9_]+")
_EMBEDDED_FIELD = re.compile(r"&[a-zA-Z0-9_]+=")


def _canonical_message(params: Mapping[str, str]) -> bytes:
    return "&".join(
        f"{key}={value}"
        for key, value in sorted(params.items())
        if value and key not in {"sign", "sign_type"}
    ).encode("utf-8")


def _sign_request(params: dict[str, str], key: rsa.RSAPrivateKey) -> dict[str, str]:
    fields = {**params, "timestamp": str(int(time.time())), "sign_type": "RSA"}
    signature = key.sign(_canonical_message(fields), padding.PKCS1v15(), hashes.SHA256())
    return {**fields, "sign": base64.b64encode(signature).decode("ascii")}


def _verify_platform_message(params: Mapping[str, str], key: rsa.RSAPublicKey) -> None:
    if params.get("sign_type") != "RSA" or not _TIMESTAMP.fullmatch(params.get("timestamp", "")):
        raise CallbackError("invalid_signature")
    if any(
        not _FIELD_NAME.fullmatch(name) or _EMBEDDED_FIELD.search(value)
        for name, value in params.items()
    ):
        raise CallbackError("invalid_signature")
    try:
        signature = base64.b64decode(params.get("sign", ""), validate=True)
        key.verify(signature, _canonical_message(params), padding.PKCS1v15(), hashes.SHA256())
    except (InvalidSignature, ValueError):
        raise CallbackError("invalid_signature") from None


class YiyunpayService:
    http_transport: httpx.BaseTransport | None = None

    def create_order(
        self,
        session: Session,
        *,
        user_id: str,
        plan_name: str,
        cycle: str,
        payment_method: str,
        settings: YiyunpaySettings,
        upgrade_source: str | None = None,
    ) -> tuple[PaymentOrder, dict[str, object]]:
        if not settings.checkout_enabled or settings.merchant_key is None:
            raise PaymentError("Online payment is unavailable")
        order = create_alipay_order(
            session,
            provider="yiyunpay",
            user_id=user_id,
            plan_name=plan_name,
            cycle=cycle,
            payment_method=payment_method,
            upgrade_source=upgrade_source,
        )
        fields = _sign_request(
            {
                "pid": settings.pid,
                "type": order.payment_method,
                "out_trade_no": order.out_trade_no,
                "notify_url": settings.notify_url,
                "return_url": settings.return_url,
                "name": order.product_name,
                "money": format_yuan(order.amount_cents),
            },
            settings.merchant_key,
        )
        return order, {"action": YIYUNPAY_CHECKOUT_ACTION, "method": "POST", "fields": fields}

    def fulfill_callback(
        self, session: Session, params: Mapping[str, str], settings: YiyunpaySettings
    ) -> bool:
        if not settings.notify_configured or settings.platform_key is None:
            raise CallbackError("not_configured")
        _verify_platform_message(params, settings.platform_key)
        if params.get("trade_status") != "TRADE_SUCCESS":
            raise CallbackError("not_successful")
        return self._settle_order(session, params, settings, channel="notify")

    def _settle_order(
        self, session: Session, params: Mapping[str, str], settings: YiyunpaySettings, *, channel: str
    ) -> bool:
        if params.get("pid") != settings.pid:
            raise CallbackError("invalid_pid")
        out_trade_no = params.get("out_trade_no", "")
        if not _ORDER_NUMBER.fullmatch(out_trade_no):
            raise CallbackError("invalid_order_number")
        trade_no = params.get("trade_no", "")
        if not trade_no or len(trade_no) > 64:
            raise CallbackError("invalid_trade_number")
        return settle_paid_order(
            session,
            provider="yiyunpay",
            out_trade_no=out_trade_no,
            trade_no=trade_no,
            amount_cents=yuan_to_cents(params.get("money", "")),
            currency="CNY",
            payment_method=params.get("type", ""),
            product_name=params.get("name", "") if channel == "notify" else None,
            channel=channel,
        )

    def query_provider_order(self, out_trade_no: str, settings: YiyunpaySettings) -> dict[str, str]:
        if not settings.notify_configured or settings.merchant_key is None or settings.platform_key is None:
            raise PaymentSyncError("not_configured")
        fields = _sign_request({"pid": settings.pid, "out_trade_no": out_trade_no}, settings.merchant_key)
        try:
            with httpx.Client(
                timeout=httpx.Timeout(10.0, connect=5.0),
                transport=self.http_transport,
                follow_redirects=False,
            ) as client:
                response = client.post(YIYUNPAY_ORDER_QUERY_ENDPOINT, data=fields)
                response.raise_for_status()
        except httpx.HTTPError:
            raise PaymentSyncError("provider_unavailable") from None
        try:
            payload = response.json(parse_float=str)
            if not isinstance(payload, dict):
                raise ValueError
            params = {
                name: str(value) for name, value in payload.items()
                if type(value) in (str, int)
            }
            _verify_platform_message(params, settings.platform_key)
        except ValueError:
            raise PaymentSyncError("provider_invalid_response") from None
        if abs(int(params["timestamp"]) - int(time.time())) > 300:
            raise PaymentSyncError("provider_invalid_response")
        return params

    def sync_order(self, session: Session, order: PaymentOrder, settings: YiyunpaySettings) -> SyncOutcome:
        if order.fulfillment_status == "succeeded":
            return "already_fulfilled"
        params = self.query_provider_order(order.out_trade_no, settings)
        if params.get("code") != "0":
            raise PaymentSyncError("provider_invalid_response")
        if params.get("pid") != settings.pid or params.get("out_trade_no") != order.out_trade_no:
            raise PaymentSyncError("order_mismatch")
        if params.get("status") in {"0", "2", "3", "4"}:
            return "unpaid"
        if params.get("status") != "1":
            raise PaymentSyncError("provider_invalid_response")
        try:
            self._settle_order(session, params, settings, channel="query")
        except CallbackError as exc:
            raise PaymentSyncError(exc.reason) from exc
        return "fulfilled"

    def log_configuration_status(self, settings: YiyunpaySettings) -> None:
        if settings.enabled and (problems := settings.configuration_problems()):
            log_with_context(logger, logging.ERROR, "Yiyunpay checkout is misconfigured", problems=problems)


yiyunpay_service = YiyunpayService()
