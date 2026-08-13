"""ORM models for the `core` schema — read mostly, written only where this
service owns the data (it owns none of `core`; these are read-only from its
perspective, sourced by the core banking platform itself).
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Branch(Base):
    __tablename__ = "branches"
    __table_args__ = {"schema": "core"}

    branch_id: Mapped[int] = mapped_column(primary_key=True)
    branch_code: Mapped[str] = mapped_column(String(10))
    branch_name: Mapped[str] = mapped_column(Text)
    country_code: Mapped[str | None] = mapped_column(String(3))
    city: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str | None] = mapped_column(Text)
    branch_status: Mapped[str] = mapped_column(String(15))


class Employee(Base):
    __tablename__ = "employees"
    __table_args__ = {"schema": "core"}

    employee_id: Mapped[int] = mapped_column(primary_key=True)
    employee_number: Mapped[str] = mapped_column(String(15))
    branch_id: Mapped[int | None] = mapped_column(ForeignKey("core.branches.branch_id"))
    full_name: Mapped[str] = mapped_column(Text)
    designation: Mapped[str | None] = mapped_column(Text)
    department: Mapped[str | None] = mapped_column(String(30))
    employment_status: Mapped[str] = mapped_column(String(15))


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = {"schema": "core"}

    customer_id: Mapped[int] = mapped_column(primary_key=True)
    customer_number: Mapped[str] = mapped_column(String(20))
    customer_type: Mapped[str] = mapped_column(String(15))
    full_legal_name: Mapped[str] = mapped_column(Text)
    date_of_birth: Mapped[dt.date | None] = mapped_column(Date)
    incorporation_date: Mapped[dt.date | None] = mapped_column(Date)
    nationality: Mapped[str | None] = mapped_column(String(3))
    customer_status: Mapped[str] = mapped_column(String(15))
    onboarding_branch_id: Mapped[int | None] = mapped_column(ForeignKey("core.branches.branch_id"))
    onboarded_at: Mapped[dt.datetime] = mapped_column(DateTime)

    incomes: Mapped[list["CustomerIncome"]] = relationship(back_populates="customer")
    employments: Mapped[list["CustomerEmployment"]] = relationship(back_populates="customer")
    kyc_records: Mapped[list["CustomerKyc"]] = relationship(back_populates="customer")
    risk_profiles: Mapped[list["CustomerRiskProfile"]] = relationship(back_populates="customer")
    accounts: Mapped[list["Account"]] = relationship(back_populates="customer")

    def latest_kyc(self) -> "CustomerKyc | None":
        return max(self.kyc_records, key=lambda k: k.kyc_completed_at or dt.datetime.min, default=None)

    def current_employment(self) -> "CustomerEmployment | None":
        return next((e for e in self.employments if e.is_current()), None)

    def latest_risk_profile(self) -> "CustomerRiskProfile | None":
        return max(self.risk_profiles, key=lambda r: r.assigned_at, default=None)

    def verified_monthly_income(self) -> float:
        """Sum of VERIFIED income rows, normalized to a monthly figure.

        Deliberately excludes UNVERIFIED declarations — a credit decision
        must not be based on an unconfirmed number.
        """
        total = 0.0
        for income in self.incomes:
            if income.verification_status != "VERIFIED":
                continue
            amount = float(income.declared_amount)
            total += amount if income.frequency == "MONTHLY" else amount / 12.0
        return total


class CustomerIncome(Base):
    __tablename__ = "customer_income"
    __table_args__ = {"schema": "core"}

    income_id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("core.customers.customer_id"))
    income_type: Mapped[str] = mapped_column(String(20))
    declared_amount: Mapped[float] = mapped_column(Numeric(14, 2, asdecimal=False))
    currency_code: Mapped[str] = mapped_column(String(3))
    frequency: Mapped[str] = mapped_column(String(15))
    declared_at: Mapped[dt.date] = mapped_column(Date)
    verification_status: Mapped[str] = mapped_column(String(15))

    customer: Mapped[Customer] = relationship(back_populates="incomes")


class CustomerEmployment(Base):
    __tablename__ = "customer_employment"
    __table_args__ = {"schema": "core"}

    employment_id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("core.customers.customer_id"))
    employer_name: Mapped[str | None] = mapped_column(Text)
    occupation: Mapped[str | None] = mapped_column(Text)
    employment_type: Mapped[str | None] = mapped_column(String(20))
    employment_start_date: Mapped[dt.date | None] = mapped_column(Date)
    employment_end_date: Mapped[dt.date | None] = mapped_column(Date)

    customer: Mapped[Customer] = relationship(back_populates="employments")

    def tenure_years(self, as_of: dt.date) -> float:
        if self.employment_start_date is None:
            return 0.0
        end = self.employment_end_date or as_of
        return max(0.0, (end - self.employment_start_date).days / 365.25)

    def is_current(self) -> bool:
        return self.employment_end_date is None


class CustomerKyc(Base):
    __tablename__ = "customer_kyc"
    __table_args__ = {"schema": "core"}

    kyc_id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("core.customers.customer_id"))
    kyc_level: Mapped[str] = mapped_column(String(15))
    kyc_status: Mapped[str] = mapped_column(String(15))
    is_pep: Mapped[bool] = mapped_column(Boolean)
    kyc_completed_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
    next_review_due: Mapped[dt.date] = mapped_column(Date)

    customer: Mapped[Customer] = relationship(back_populates="kyc_records")


class CustomerRiskProfile(Base):
    __tablename__ = "customer_risk_profile"
    __table_args__ = {"schema": "core"}

    risk_profile_id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("core.customers.customer_id"))
    risk_category: Mapped[str] = mapped_column(String(10))
    assigned_at: Mapped[dt.datetime] = mapped_column(DateTime)

    customer: Mapped[Customer] = relationship(back_populates="risk_profiles")


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = {"schema": "core"}

    account_id: Mapped[int] = mapped_column(primary_key=True)
    account_number: Mapped[str] = mapped_column(String(20))
    customer_id: Mapped[int] = mapped_column(ForeignKey("core.customers.customer_id"))
    product_id: Mapped[int] = mapped_column(ForeignKey("master.products.product_id"))
    branch_id: Mapped[int | None] = mapped_column(ForeignKey("core.branches.branch_id"))
    currency_code: Mapped[str] = mapped_column(String(3))
    account_status: Mapped[str] = mapped_column(String(15))
    ledger_balance: Mapped[float] = mapped_column(Numeric(18, 2, asdecimal=False))
    available_balance: Mapped[float] = mapped_column(Numeric(18, 2, asdecimal=False))

    customer: Mapped[Customer] = relationship(back_populates="accounts")

    def is_disbursable(self) -> bool:
        """An account can only receive a disbursement if it's open and unfrozen."""
        return self.account_status == "ACTIVE"
