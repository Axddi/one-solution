from types import SimpleNamespace

import pytest

from app.commission import CommissionRules, commission_amount, resolve_commission_bps


@pytest.mark.parametrize(
    ("override", "category", "expected"),
    [(1500, 2000, 1500), (None, 2000, 2000), (None, None, 2500), (0, 2000, 0)],
)
def test_commission_precedence(override: int | None, category: int | None, expected: int) -> None:
    technician = SimpleNamespace(commission_bps_override=override)
    assert resolve_commission_bps(technician, CommissionRules(category, 2500)) == expected
    assert commission_amount(100_000, expected) == expected * 10


def test_round_half_up_and_invalid_setting() -> None:
    assert commission_amount(5, 1000) == 1
    with pytest.raises(ValueError):
        resolve_commission_bps(
            SimpleNamespace(commission_bps_override=None), CommissionRules(None, 10001)
        )
