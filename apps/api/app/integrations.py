import hmac
import logging
from typing import Any, Protocol
from uuid import uuid4

from app.models import Job

otp_logger = logging.getLogger("one_solution.dev.otp")


class OtpProvider(Protocol):
    async def send_otp(self, phone: str, code: str) -> None: ...


class ConsoleOtpProvider:
    async def send_otp(self, phone: str, code: str) -> None:
        otp_logger.warning("Development OTP for %s: %s", phone, code)


class FixedDemoOtpProvider:
    def __init__(self, phones: frozenset[str], code: str):
        self.phones = phones
        self.code = code

    async def send_otp(self, phone: str, code: str) -> None:
        if phone not in self.phones or code != self.code:
            raise ValueError("Unexpected demo OTP request")


class PushProvider(Protocol):
    async def send(self, device_token: str, payload: dict[str, Any]) -> None: ...


class PaymentProvider(Protocol):
    async def create_order(self, job: Job, amount: int) -> str: ...

    def verify_webhook_signature(self, payload: bytes, signature: str) -> bool: ...


class RazorpayPaymentProvider:
    def __init__(self, secret: str):
        self.secret = secret

    async def create_order(self, job: Job, amount: int) -> str:
        raise NotImplementedError("Live payments are not configured")

    def verify_webhook_signature(self, payload: bytes, signature: str) -> bool:
        expected = hmac.digest(self.secret.encode(), payload, "sha256").hex()
        return bool(self.secret) and hmac.compare_digest(expected.encode(), signature.encode())


class FakePaymentProvider(RazorpayPaymentProvider):
    async def create_order(self, job: Job, amount: int) -> str:
        return f"fake_{uuid4().hex}"


class NotificationProvider(Protocol):
    async def send_sms(self, phone: str, template: str, params: dict[str, str]) -> None: ...


class ConsoleNotificationProvider:
    async def send_sms(self, phone: str, template: str, params: dict[str, str]) -> None:
        otp_logger.warning("Development SMS to %s: %s %s", phone, template, params)


class EventProvider(Protocol):
    async def deliver(self, event_id, topic: str, payload: dict) -> None: ...


class ConsoleEventProvider:
    async def deliver(self, event_id, topic: str, payload: dict) -> None:
        logging.getLogger("one_solution.events").info("Delivered %s %s", event_id, topic)
