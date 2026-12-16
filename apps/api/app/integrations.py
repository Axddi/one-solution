import logging
from typing import Any, Protocol
from uuid import UUID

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
    async def create_order(self, job_id: UUID, amount_paise: int, idempotency_key: str) -> str: ...

    async def refund(self, payment_id: str, amount_paise: int, idempotency_key: str) -> None: ...
