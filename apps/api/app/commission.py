from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol


class TechnicianCommission(Protocol):
    @property
    def commission_bps_override(self) -> int | None: ...


@dataclass(frozen=True)
class CommissionRules:
    category_default_bps: int | None
    global_default_bps: int
    new_technician_bps: int | None = None
    new_technician_window_days: int = 30
    new_technician_window_jobs: int = 0
    at: datetime | None = None
    completed_jobs_count: int = 0


def resolve_commission_bps(technician: TechnicianCommission, category: CommissionRules) -> int:
    return resolve_commission_rule(technician, category)[0]


def resolve_commission_rule(technician: TechnicianCommission, category: CommissionRules) -> tuple[int, str]:
    approved_at = getattr(technician, "approved_at", None)
    within_days = (approved_at is not None and category.at is not None
                   and category.new_technician_window_days > 0
                   and category.at < approved_at + timedelta(days=category.new_technician_window_days))
    within_jobs = (category.new_technician_window_jobs > 0
                   and category.completed_jobs_count < category.new_technician_window_jobs)
    introductory = category.new_technician_bps if within_days or within_jobs else None
    for name, value in (
        ("technician_override", technician.commission_bps_override),
        ("new_technician", introductory),
        ("category", category.category_default_bps),
        ("global", category.global_default_bps),
    ):
        if value is not None:
            if type(value) is not int or not 0 <= value <= 10_000:
                raise ValueError("Commission must be an integer between 0 and 10,000 bps")
            return value, name
    raise ValueError("Global commission is required")


def commission_amount(amount_paise: int, bps: int, minimum: int = 0, maximum: int | None = None) -> int:
    if amount_paise == 0:
        return 0
    result = max((amount_paise * bps + 5_000) // 10_000, minimum)
    return min(result, amount_paise, maximum if maximum is not None else amount_paise)
