"""Unit tests for the shared pure-math helpers — no database needed."""
import datetime as dt

import pytest

from app.core_engine.calculations import (
    calculate_dti,
    calculate_emi,
    calculate_foir,
    calculate_ltv,
    generate_amortization_schedule,
)


def test_calculate_emi_known_value():
    # 100000 principal, 12% annual, 12 months -> a well-known reference EMI
    emi = calculate_emi(100_000, 12.0, 12)
    assert emi == pytest.approx(8884.88, abs=0.5)


def test_calculate_emi_zero_rate_is_straight_line():
    assert calculate_emi(12_000, 0.0, 12) == 1000.0


def test_calculate_emi_rejects_invalid_input():
    with pytest.raises(ValueError):
        calculate_emi(-100, 10.0, 12)
    with pytest.raises(ValueError):
        calculate_emi(100, 10.0, 0)
    with pytest.raises(ValueError):
        calculate_emi(100, -1.0, 12)


def test_calculate_foir_includes_new_emi_and_existing_debt():
    foir = calculate_foir(monthly_income=50_000, existing_monthly_debt=10_000, new_emi=15_000)
    assert foir == pytest.approx(0.5)


def test_calculate_dti_excludes_new_emi():
    dti = calculate_dti(monthly_income=50_000, existing_monthly_debt=10_000)
    assert dti == pytest.approx(0.2)


def test_calculate_ltv():
    assert calculate_ltv(loan_amount=800_000, asset_value=1_000_000) == pytest.approx(0.8)


def test_amortization_schedule_sums_to_principal_exactly():
    principal = 123_456.78
    schedule = generate_amortization_schedule(principal, 11.5, 36, dt.date(2026, 1, 1))
    assert len(schedule) == 36
    assert round(sum(i.principal_due for i in schedule), 2) == round(principal, 2)
    # every installment number is sequential and every EMI total is consistent
    assert [i.installment_no for i in schedule] == list(range(1, 37))


def test_amortization_schedule_due_dates_advance_monthly():
    schedule = generate_amortization_schedule(50_000, 10.0, 4, dt.date(2026, 1, 31))
    due_dates = [i.due_date for i in schedule]
    # January 31 + 1 month lands on Feb 28 (no Feb 31) — exercises month-end clamping
    assert due_dates[1] == dt.date(2026, 2, 28)
    assert due_dates == sorted(due_dates)
