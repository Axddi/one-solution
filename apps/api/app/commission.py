from dataclasses import dataclass
from typing import Protocol


class TechnicianCommission(Protocol):
    @property
    def commission_bps_override(self) -> int | None: ...


@dataclass(frozen=True)
class CommissionRules:
    category_default_bps: int | None
    global_default_bps: int


def resolve_commission_bps(technician: TechnicianCommission, category: CommissionRules) -> int:
    for value in (
        technician.commission_bps_override,
        category.category_default_bps,
        category.global_default_bps,
    ):
        if value is not None:
            if type(value) is not int or not 0 <= value <= 10_000:
                raise ValueError("Commission must be an integer between 0 and 10,000 bps")
            return value
    raise ValueError("Global commission is required")


def commission_amount(amount_paise: int, bps: int) -> int:
    return (amount_paise * bps + 5_000) // 10_000
