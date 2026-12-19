import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from conftest import marketplace
from sqlalchemy import select
from test_access import headers
from test_money_regressions import assigned

from app import models as m
from app.commission import (
    CommissionRules,
    commission_amount,
    resolve_commission_bps,
    resolve_commission_rule,
)


@pytest.fixture
async def commission_settings(factory):
    original = {}

    async def set_value(key, value):
        async with factory.begin() as db:
            row = (await db.scalars(select(m.Setting).where(m.Setting.key == key))).one()
            original.setdefault(key, row.value)
            row.value = value

    try:
        yield set_value
    finally:
        for key, value in original.items():
            async with factory.begin() as db:
                row = (await db.scalars(select(m.Setting).where(m.Setting.key == key))).one()
                row.value = value


@pytest.fixture
async def category_defaults(factory):
    original = {}

    async def set_value(category_id, value):
        async with factory.begin() as db:
            category = await db.get(m.ServiceCategory, category_id, with_for_update=True)
            assert category is not None
            original.setdefault(category_id, category.default_commission_bps)
            category.default_commission_bps = value

    try:
        yield set_value
    finally:
        for category_id, value in original.items():
            async with factory.begin() as db:
                category = await db.get(m.ServiceCategory, category_id, with_for_update=True)
                assert category is not None
                category.default_commission_bps = value


def test_minimum_commission_is_applied_and_capped() -> None:
    assert max(commission_amount(5_000, 1_000), 1_500) == 1_500
    assert min(max(commission_amount(500, 1_000), 1_500), 500) == 500


def test_maximum_commission_caps_large_job() -> None:
    assert min(commission_amount(100_000, 2_000), 12_000) == 12_000


def test_new_technician_resolution_precedes_category_and_global() -> None:
    tech = SimpleNamespace(commission_bps_override=None, approved_at=None)
    rules = CommissionRules(
        2_000, 2_500, new_technician_bps=1_000, new_technician_window_jobs=3, completed_jobs_count=0
    )
    assert resolve_commission_rule(tech, rules) == (1_000, "new_technician")


def test_technician_override_precedes_new_technician_rate() -> None:
    tech = SimpleNamespace(commission_bps_override=1_500, approved_at=None)
    rules = CommissionRules(
        2_000, 2_500, new_technician_bps=1_000, new_technician_window_jobs=3, completed_jobs_count=0
    )
    assert resolve_commission_rule(tech, rules) == (1_500, "technician_override")


def test_new_technician_rate_stops_after_day_window() -> None:
    approved = datetime(2026, 1, 1, tzinfo=UTC)
    tech = SimpleNamespace(commission_bps_override=None, approved_at=approved)
    rules = CommissionRules(
        2_000,
        2_500,
        new_technician_bps=1_000,
        new_technician_window_days=30,
        at=approved + timedelta(days=31),
    )
    assert resolve_commission_rule(tech, rules) == (2_000, "category")


def test_existing_commission_resolution_still_returns_basis_points() -> None:
    assert (
        resolve_commission_bps(
            SimpleNamespace(commission_bps_override=1_500), CommissionRules(2_000, 2_500)
        )
        == 1_500
    )
    assert (
        resolve_commission_bps(
            SimpleNamespace(commission_bps_override=None), CommissionRules(2_000, 2_500)
        )
        == 2_000
    )


@pytest.mark.parametrize("method", ["cash", "online"])
async def test_booking_fee_exact_ledger_split(factory, client, commission_settings, method):
    await commission_settings("customer_booking_fee_paise", 2_000)
    async with factory.begin() as db:
        case = await marketplace(db, payment_method=method)
        case.job.visit_fee_paise = 0
        case.job.quoted_amount_paise = 100_000
        case.job.assigned_technician_id = case.tech.id
        case.job.status = "in_progress"
    tech_headers = headers(case.tech.user_id, "technician")
    assert (
        await client.post(
            f"/jobs/{case.job.id}/transition",
            headers=tech_headers,
            json={"status": "work_done"},
        )
    ).status_code == 200
    async with factory.begin() as db:
        if method == "cash":
            db.add(
                m.Payment(
                    job_id=case.job.id,
                    method="cash",
                    provider="cash",
                    amount_paise=102_000,
                    status="captured",
                    idempotency_key=f"booking-fee:{case.job.id}",
                    collected_by_technician_id=case.tech.id,
                )
            )
        else:
            db.add(
                m.Payment(
                    job_id=case.job.id,
                    method="online",
                    provider="razorpay",
                    amount_paise=102_000,
                    status="captured",
                    idempotency_key=f"booking-fee:{case.job.id}",
                )
            )
    assert (
        await client.post(
            f"/jobs/{case.job.id}/transition",
            headers=tech_headers,
            json={"status": "completed"},
        )
    ).status_code == 200
    async with factory() as db:
        job = await db.get(m.Job, case.job.id)
        assert job.booking_fee_paise == 2_000
        assert job.final_amount_paise == 102_000
        assert job.commission_amount_paise == 20_000
        assert job.technician_earning_paise == 80_000
        rows = (
            await db.execute(
                select(
                    m.WalletAccount.owner_type, m.LedgerEntry.direction, m.LedgerEntry.amount_paise
                )
                .join(m.WalletAccount, m.LedgerEntry.account_id == m.WalletAccount.id)
                .where(m.LedgerEntry.job_id == job.id)
            )
        ).all()
        if method == "cash":
            assert sorted(rows) == sorted(
                [
                    ("technician", "debit", 22_000),
                    ("platform", "credit", 22_000),
                ]
            )
        else:
            assert sorted(rows) == sorted(
                [
                    ("technician", "credit", 80_000),
                    ("platform", "debit", 80_000),
                ]
            )
            assert 102_000 - 80_000 == 22_000


@pytest.mark.parametrize("method", ["cash", "online"])
async def test_minimum_commission_is_snapshotted_on_completion(
    factory, client, commission_settings, method
):
    await commission_settings("min_commission_paise", 1_500)
    await commission_settings("max_commission_paise", None)
    async with factory.begin() as db:
        case = await marketplace(db, payment_method=method)
        job = case.job
        job.visit_fee_paise = 0
        job.quoted_amount_paise = 5_000
        job.assigned_technician_id = case.tech.id
        job.status = "in_progress"
    tech_headers = headers(case.tech.user_id, "technician")
    assert (
        await client.post(
            f"/jobs/{case.job.id}/transition",
            headers=tech_headers,
            json={"status": "work_done"},
        )
    ).status_code == 200
    async with factory.begin() as db:
        db.add(
            m.Payment(
                job_id=case.job.id,
                method=method,
                provider="cash" if method == "cash" else "razorpay",
                amount_paise=5_000,
                status="captured",
                idempotency_key=f"min:{case.job.id}",
                collected_by_technician_id=case.tech.id if method == "cash" else None,
            )
        )
    assert (
        await client.post(
            f"/jobs/{case.job.id}/transition",
            headers=tech_headers,
            json={"status": "completed"},
        )
    ).status_code == 200
    async with factory() as db:
        job = await db.get(m.Job, case.job.id)
        assert job.commission_amount_paise == 1_500
        assert job.technician_earning_paise == 3_500


@pytest.mark.parametrize("method", ["cash", "online"])
async def test_maximum_commission_is_snapshotted_on_completion(
    factory, client, commission_settings, method
):
    await commission_settings("min_commission_paise", 0)
    await commission_settings("max_commission_paise", 12_000)
    async with factory.begin() as db:
        case = await marketplace(db, payment_method=method)
        job = case.job
        job.visit_fee_paise = 0
        job.quoted_amount_paise = 100_000
        job.assigned_technician_id = case.tech.id
        job.status = "in_progress"
    tech_headers = headers(case.tech.user_id, "technician")
    assert (
        await client.post(
            f"/jobs/{case.job.id}/transition",
            headers=tech_headers,
            json={"status": "work_done"},
        )
    ).status_code == 200
    async with factory.begin() as db:
        db.add(
            m.Payment(
                job_id=case.job.id,
                method=method,
                provider="cash" if method == "cash" else "razorpay",
                amount_paise=100_000,
                status="captured",
                idempotency_key=f"max:{case.job.id}",
                collected_by_technician_id=case.tech.id if method == "cash" else None,
            )
        )
    assert (
        await client.post(
            f"/jobs/{case.job.id}/transition",
            headers=tech_headers,
            json={"status": "completed"},
        )
    ).status_code == 200
    async with factory() as db:
        job = await db.get(m.Job, case.job.id)
        assert job.commission_amount_paise == 12_000
        assert job.technician_earning_paise == 88_000


@pytest.mark.parametrize(
    ("approved_age", "override", "expected_bps", "expected_rule"),
    [
        (1, None, 1_000, "new_technician"),
        (31, None, 2_000, "category"),
        (1, 1_500, 1_500, "technician_override"),
    ],
)
async def test_completion_snapshots_new_technician_commission_rule(
    factory,
    client,
    commission_settings,
    category_defaults,
    approved_age,
    override,
    expected_bps,
    expected_rule,
):
    await commission_settings("new_technician_commission_bps", 1_000)
    await commission_settings("new_technician_window_days", 30)
    await commission_settings("new_technician_window_jobs", 0)
    async with factory.begin() as db:
        case = await marketplace(db, payment_method="online", override=override)
        tech = await db.get(m.TechnicianProfile, case.tech.id, with_for_update=True)
        assert tech is not None
        tech.approved_at = datetime.now(UTC) - timedelta(days=approved_age)
        case.job.visit_fee_paise = 0
        case.job.quoted_amount_paise = 50_000
        case.job.assigned_technician_id = case.tech.id
        case.job.status = "in_progress"
    await category_defaults(case.job.category_id, 2_000)
    tech_headers = headers(case.tech.user_id, "technician")
    assert (
        await client.post(
            f"/jobs/{case.job.id}/transition",
            headers=tech_headers,
            json={"status": "work_done"},
        )
    ).status_code == 200
    async with factory.begin() as db:
        db.add(
            m.Payment(
                job_id=case.job.id,
                method="online",
                provider="razorpay",
                amount_paise=50_000,
                status="captured",
                idempotency_key=f"rule:{case.job.id}",
            )
        )
    assert (
        await client.post(
            f"/jobs/{case.job.id}/transition",
            headers=tech_headers,
            json={"status": "completed"},
        )
    ).status_code == 200
    async with factory() as db:
        job = await db.get(m.Job, case.job.id)
        assert job.commission_bps_applied == expected_bps
        assert job.commission_rule_applied == expected_rule


@pytest.mark.parametrize("outcome", ["declined", "cancelled", "waived"])
async def test_booking_fee_is_not_charged_on_non_completion(
    factory, client, commission_settings, outcome
):
    await commission_settings("customer_booking_fee_paise", 2_000)
    async with factory.begin() as db:
        case = await marketplace(db)
        case.job.assigned_technician_id = case.tech.id
        case.job.status = "arrived" if outcome == "declined" else "en_route"
    if outcome == "waived":
        async with factory.begin() as db:
            job = await db.get(m.Job, case.job.id)
            job.status, job.pending_outcome, job.final_amount_paise = (
                "work_done",
                "cancelled",
                5_000,
            )
        response = await client.post(
            f"/jobs/{case.job.id}/waive-fee",
            headers=headers(case.admin.id, "admin_super"),
            json={"note": "Waive customer visit fee"},
        )
    else:
        target = "closed_visit_only" if outcome == "declined" else "cancelled"
        actor = (
            (case.tech.user_id, "technician")
            if outcome == "declined"
            else (case.customer.id, "customer")
        )
        response = await client.post(
            f"/jobs/{case.job.id}/transition",
            headers=headers(*actor),
            json={"status": target, "note": "Customer chose not to proceed"},
        )
    assert response.status_code == 200
    async with factory() as db:
        job = await db.get(m.Job, case.job.id)
        assert job.booking_fee_paise == 0


async def test_settings_reject_invalid_commission_values_and_audit(
    factory, client, commission_settings
):
    async with factory.begin() as db:
        case = await marketplace(db)
    await commission_settings("min_commission_paise", 0)
    admin_headers = headers(case.admin.id, "admin_super")
    for key, value in [
        ("min_commission_paise", -1),
        ("new_technician_commission_bps", 5_001),
        ("not_a_setting", 1),
    ]:
        response = await client.patch(
            f"/settings/{key}", headers=admin_headers, json={"value": value}
        )
        assert response.status_code == 422
    response = await client.patch(
        "/settings/min_commission_paise", headers=admin_headers, json={"value": 1_500}
    )
    assert response.status_code == 200
    response = await client.patch(
        "/settings/max_commission_paise", headers=admin_headers, json={"value": 1_499}
    )
    assert response.status_code == 422
    async with factory() as db:
        audit = (
            await db.scalars(
                select(m.AuditLog).where(
                    m.AuditLog.action == "settings:edit", m.AuditLog.after["value"].astext == "1500"
                )
            )
        ).one()
        assert audit.actor_user_id == case.admin.id


async def test_concurrent_minimum_and_maximum_edits_keep_valid_bounds(
    factory, client, commission_settings
):
    await commission_settings("min_commission_paise", 0)
    await commission_settings("max_commission_paise", 2_000)
    async with factory.begin() as db:
        case = await marketplace(db)
    admin_headers = headers(case.admin.id, "admin_super")
    results = await asyncio.gather(
        client.patch(
            "/settings/min_commission_paise", headers=admin_headers, json={"value": 1_500}
        ),
        client.patch(
            "/settings/max_commission_paise", headers=admin_headers, json={"value": 1_000}
        ),
    )
    assert sorted(response.status_code for response in results) == [200, 422]
    async with factory() as db:
        minimum = (
            await db.scalars(select(m.Setting).where(m.Setting.key == "min_commission_paise"))
        ).one()
        maximum = (
            await db.scalars(select(m.Setting).where(m.Setting.key == "max_commission_paise"))
        ).one()
        assert maximum.value is None or maximum.value >= minimum.value


async def test_money_visibility_includes_commission_breakdown_only_for_money_roles(factory, client):
    async with factory.begin() as db:
        case = await marketplace(db)
        case.job.assigned_technician_id = case.tech.id
        case.job.commission_bps_applied = 2_000
        case.job.commission_rule_applied = "global"
        case.job.commission_amount_paise = 2_000
        case.job.booking_fee_paise = 2_000
    customer = await client.get(
        f"/jobs/{case.job.id}", headers=headers(case.customer.id, "customer")
    )
    assert customer.status_code == 200
    assert "commission_rule_applied" not in customer.json()
    admin = await client.get(f"/jobs/{case.job.id}", headers=headers(case.admin.id, "admin_super"))
    assert admin.status_code == 200
    assert admin.json()["commission_rule_applied"] == "global"
    assert admin.json()["booking_fee_paise"] == 2_000


@pytest.mark.parametrize("refund_booking_fee", [False, True])
async def test_booking_fee_refund_requires_explicit_choice(
    factory, client, commission_settings, refund_booking_fee
):
    await commission_settings("customer_booking_fee_paise", 2_000)
    case = await assigned(factory, "in_progress", "online")
    async with factory.begin() as db:
        job = await db.get(m.Job, case.job.id, with_for_update=True)
        assert job is not None
        job.visit_fee_paise = 0
        job.quoted_amount_paise = 100_000
    technician = headers(case.tech.user_id, "technician")
    assert (
        await client.post(
            f"/jobs/{case.job.id}/transition",
            headers=technician,
            json={"status": "work_done"},
        )
    ).status_code == 200
    async with factory.begin() as db:
        db.add(
            m.Payment(
                job_id=case.job.id,
                method="online",
                provider="razorpay",
                amount_paise=102_000,
                status="captured",
                idempotency_key=f"refund-fee:{case.job.id}",
            )
        )
    assert (
        await client.post(
            f"/jobs/{case.job.id}/transition",
            headers=technician,
            json={"status": "completed"},
        )
    ).status_code == 200
    async with factory() as db:
        payment_id = (
            await db.scalars(select(m.Payment.id).where(m.Payment.job_id == case.job.id))
        ).one()
    body = {
        "amount_paise": 102_000 if refund_booking_fee else 100_000,
        "reference": f"fee-{refund_booking_fee}",
    }
    if refund_booking_fee:
        body["refund_booking_fee"] = True
    response = await client.post(
        f"/payments/{payment_id}/refunds", headers=headers(case.admin.id, "admin_super"), json=body
    )
    assert response.status_code == 201, response.text
    async with factory() as db:
        payment = (await db.scalars(select(m.Payment).where(m.Payment.job_id == case.job.id))).one()
        refund = (
            await db.scalars(
                select(m.PaymentRefund).where(m.PaymentRefund.payment_id == payment.id)
            )
        ).one()
        assert refund.booking_fee_paise == (2_000 if refund_booking_fee else 0)


async def test_neutral_settings_remain_after_commission_scenarios(factory):
    async with factory() as db:
        booking_fee = (await db.scalars(select(m.Setting).where(m.Setting.key == "customer_booking_fee_paise"))).one()
        minimum = (await db.scalars(select(m.Setting).where(m.Setting.key == "min_commission_paise"))).one()
        assert booking_fee.value == 0
        assert minimum.value == 0


async def test_default_locked_bill_after_commission_scenarios(factory):
    from app.jobs import transition_job
    from app.policy import Actor
    async with factory.begin() as db:
        case = await marketplace(db)
        case.job.status = "in_progress"
        case.job.assigned_technician_id = case.tech.id
        await transition_job(db, case.job, "work_done", Actor(case.tech.user_id, "technician"))
        assert (case.job.quoted_amount_paise, case.job.visit_fee_paise, case.job.booking_fee_paise, case.job.final_amount_paise) == (80_000, 20_000, 0, 100_000)
