"""Pure-math financial helpers shared by every product plugin.

These are the only calculation formulas that are truly identical across
products (EMI, FOIR, DTI, LTV) — deliberately extracted per the
architecture report's recommendation, so the same formula is never
maintained in four places. Everything product-specific (eligibility
bounds, rate cards, FOIR thresholds) stays in each plugin, where it
belongs.

Every function here is pure: no I/O, no database access, no randomness.
That's what makes stage 04-06 (rules/financial/decision) deterministic
and independently unit-testable.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal


def calculate_emi(principal: float, annual_rate_pct: float, tenure_months: int) -> float:
    """Equal Monthly Installment.

    EMI = P x r x (1+r)^n / ((1+r)^n - 1), where r is the *monthly* rate.
    Falls back to a straight-line split when annual_rate_pct is 0 (the
    standard formula divides by zero at r=0).
    """
    if principal <= 0:
        raise ValueError("principal must be positive")
    if tenure_months <= 0:
        raise ValueError("tenure_months must be positive")
    if annual_rate_pct < 0:
        raise ValueError("annual_rate_pct cannot be negative")

    if annual_rate_pct == 0:
        emi = principal / tenure_months
    else:
        r = annual_rate_pct / 12 / 100
        factor = (1 + r) ** tenure_months
        emi = principal * r * factor / (factor - 1)

    return _round_currency(emi)


def calculate_foir(monthly_income: float, existing_monthly_debt: float, new_emi: float) -> float:
    """Fixed Obligations to Income Ratio, including the loan being applied for.

    FOIR = (existing_monthly_debt + new_emi) / monthly_income

    Returns a ratio in [0, +inf) — 0.45 means 45% of income. Callers
    compare this against a product's own approve/refer/decline bands.
    """
    if monthly_income <= 0:
        raise ValueError("monthly_income must be positive")
    if existing_monthly_debt < 0 or new_emi < 0:
        raise ValueError("debt/EMI amounts cannot be negative")

    return _round_ratio((existing_monthly_debt + new_emi) / monthly_income)


def calculate_dti(monthly_income: float, existing_monthly_debt: float) -> float:
    """Debt-to-Income ratio on *existing* obligations only (excludes the
    loan being applied for) — the input FOIR is layered on top of.
    """
    if monthly_income <= 0:
        raise ValueError("monthly_income must be positive")
    if existing_monthly_debt < 0:
        raise ValueError("existing_monthly_debt cannot be negative")

    return _round_ratio(existing_monthly_debt / monthly_income)


def calculate_ltv(loan_amount: float, asset_value: float) -> float:
    """Loan-to-Value ratio for secured products (home/vehicle loans).

    LTV = loan_amount / asset_value
    """
    if loan_amount <= 0:
        raise ValueError("loan_amount must be positive")
    if asset_value <= 0:
        raise ValueError("asset_value must be positive")

    return _round_ratio(loan_amount / asset_value)


@dataclass(frozen=True)
class ScheduledInstallment:
    installment_no: int
    due_date: dt.date
    principal_due: float
    interest_due: float
    total_due: float


def generate_amortization_schedule(
    principal: float, annual_rate_pct: float, tenure_months: int, first_due_date: dt.date
) -> list[ScheduledInstallment]:
    """The same amortization math for every product — one loan, one
    schedule, generated once at disbursement and never regenerated.

    The final installment absorbs whatever rounding remainder is left so
    the schedule always sums to exactly `principal` in principal_due —
    never a few paise short or over.
    """
    emi = calculate_emi(principal, annual_rate_pct, tenure_months)
    monthly_rate = annual_rate_pct / 12 / 100
    balance = principal
    schedule: list[ScheduledInstallment] = []

    for installment_no in range(1, tenure_months + 1):
        due_date = _add_months(first_due_date, installment_no - 1)
        interest_due = _round_currency(balance * monthly_rate)
        principal_due = _round_currency(emi - interest_due)

        if installment_no == tenure_months:
            # Last installment closes the loan exactly, absorbing rounding drift.
            principal_due = _round_currency(balance)

        balance = _round_currency(balance - principal_due)
        schedule.append(
            ScheduledInstallment(
                installment_no=installment_no,
                due_date=due_date,
                principal_due=principal_due,
                interest_due=interest_due,
                total_due=_round_currency(principal_due + interest_due),
            )
        )

    return schedule


def _add_months(base: dt.date, months: int) -> dt.date:
    total_month_index = base.month - 1 + months
    year = base.year + total_month_index // 12
    month = total_month_index % 12 + 1
    day = min(base.day, _days_in_month(year, month))
    return dt.date(year, month, day)


def _days_in_month(year: int, month: int) -> int:
    if month == 12:
        return (dt.date(year + 1, 1, 1) - dt.date(year, 12, 1)).days
    return (dt.date(year, month + 1, 1) - dt.date(year, month, 1)).days


def _round_currency(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _round_ratio(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))
