"""ORM models for the `lending` schema — the tables this service owns."""
from __future__ import annotations

import datetime as dt

from sqlalchemy import JSON, Date, DateTime, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class LoanApplication(Base):
    __tablename__ = "loan_applications"
    __table_args__ = {"schema": "lending"}

    application_id: Mapped[int] = mapped_column(primary_key=True)
    application_number: Mapped[str] = mapped_column(String(20))
    customer_id: Mapped[int] = mapped_column(ForeignKey("core.customers.customer_id"))
    product_id: Mapped[int] = mapped_column(ForeignKey("master.products.product_id"))
    requested_amount: Mapped[float] = mapped_column(Numeric(14, 2, asdecimal=False))
    requested_tenure_months: Mapped[int | None] = mapped_column(Integer)
    application_date: Mapped[dt.datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(30))
    decision_date: Mapped[dt.datetime | None] = mapped_column(DateTime)
    decision_by: Mapped[int | None] = mapped_column(ForeignKey("core.employees.employee_id"))
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    application_payload: Mapped[dict | None] = mapped_column(JSON)
    withdrawn_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
    expires_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime)

    reviews: Mapped[list["ApplicationReview"]] = relationship(back_populates="application")
    offers: Mapped[list["LoanOffer"]] = relationship(back_populates="application")
    loan: Mapped["Loan | None"] = relationship(back_populates="application", uselist=False)

    def active_review(self) -> "ApplicationReview | None":
        return next((r for r in self.reviews if r.status == "PENDING"), None)

    def active_offer(self) -> "LoanOffer | None":
        return next((o for o in self.offers if o.status == "ACTIVE"), None)


class ApplicationReview(Base):
    __tablename__ = "application_reviews"
    __table_args__ = {"schema": "lending"}

    review_id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("lending.loan_applications.application_id"))
    assigned_to: Mapped[int | None] = mapped_column(ForeignKey("core.employees.employee_id"))
    reason: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(15))
    reviewer_comments: Mapped[str | None] = mapped_column(Text)
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("core.employees.employee_id"))
    resolved_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime)

    application: Mapped[LoanApplication] = relationship(back_populates="reviews")


class LoanOffer(Base):
    __tablename__ = "loan_offers"
    __table_args__ = {"schema": "lending"}

    offer_id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("lending.loan_applications.application_id"))
    offered_amount: Mapped[float] = mapped_column(Numeric(14, 2, asdecimal=False))
    interest_rate: Mapped[float] = mapped_column(Numeric(6, 4, asdecimal=False))
    tenure_months: Mapped[int] = mapped_column(Integer)
    emi_amount: Mapped[float] = mapped_column(Numeric(14, 2, asdecimal=False))
    processing_fee: Mapped[float] = mapped_column(Numeric(14, 2, asdecimal=False))
    other_terms: Mapped[dict | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(15))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime)
    accepted_at: Mapped[dt.datetime | None] = mapped_column(DateTime)

    application: Mapped[LoanApplication] = relationship(back_populates="offers")


class Loan(Base):
    __tablename__ = "loans"
    __table_args__ = {"schema": "lending"}

    loan_id: Mapped[int] = mapped_column(primary_key=True)
    loan_account_number: Mapped[str] = mapped_column(String(20))
    application_id: Mapped[int | None] = mapped_column(ForeignKey("lending.loan_applications.application_id"))
    customer_id: Mapped[int] = mapped_column(ForeignKey("core.customers.customer_id"))
    disbursement_account_id: Mapped[int | None] = mapped_column(ForeignKey("core.accounts.account_id"))
    product_id: Mapped[int] = mapped_column(ForeignKey("master.products.product_id"))
    principal_amount: Mapped[float] = mapped_column(Numeric(14, 2, asdecimal=False))
    interest_rate: Mapped[float] = mapped_column(Numeric(6, 4, asdecimal=False))
    tenure_months: Mapped[int] = mapped_column(Integer)
    emi_amount: Mapped[float | None] = mapped_column(Numeric(14, 2, asdecimal=False))
    outstanding_principal: Mapped[float] = mapped_column(Numeric(14, 2, asdecimal=False))
    disbursed_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
    maturity_date: Mapped[dt.date | None] = mapped_column(Date)
    loan_status: Mapped[str] = mapped_column(String(15))
    overdue_days: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime)

    application: Mapped[LoanApplication | None] = relationship(back_populates="loan")
    guarantors: Mapped[list["LoanGuarantor"]] = relationship(back_populates="loan")
    collateral: Mapped[list["Collateral"]] = relationship(back_populates="loan")
    repayment_schedule: Mapped[list["RepaymentScheduleEntry"]] = relationship(
        back_populates="loan", order_by="RepaymentScheduleEntry.installment_no"
    )
    payments: Mapped[list["LoanPayment"]] = relationship(back_populates="loan")


class LoanGuarantor(Base):
    __tablename__ = "loan_guarantors"
    __table_args__ = {"schema": "lending"}

    guarantor_id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("lending.loans.loan_id"))
    guarantor_customer_id: Mapped[int] = mapped_column(ForeignKey("core.customers.customer_id"))
    guarantee_amount: Mapped[float | None] = mapped_column(Numeric(14, 2, asdecimal=False))
    consent_date: Mapped[dt.date | None] = mapped_column(Date)

    loan: Mapped[Loan] = relationship(back_populates="guarantors")


class Collateral(Base):
    __tablename__ = "collateral"
    __table_args__ = {"schema": "lending"}

    collateral_id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("lending.loans.loan_id"))
    collateral_type: Mapped[str | None] = mapped_column(String(20))
    description: Mapped[str | None] = mapped_column(Text)
    declared_value: Mapped[float | None] = mapped_column(Numeric(14, 2, asdecimal=False))
    valuation_date: Mapped[dt.date | None] = mapped_column(Date)

    loan: Mapped[Loan] = relationship(back_populates="collateral")


class RepaymentScheduleEntry(Base):
    __tablename__ = "repayment_schedule"
    __table_args__ = {"schema": "lending"}

    schedule_id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("lending.loans.loan_id"))
    installment_no: Mapped[int] = mapped_column(Integer)
    due_date: Mapped[dt.date] = mapped_column(Date)
    principal_due: Mapped[float | None] = mapped_column(Numeric(14, 2, asdecimal=False))
    interest_due: Mapped[float | None] = mapped_column(Numeric(14, 2, asdecimal=False))
    total_due: Mapped[float | None] = mapped_column(Numeric(14, 2, asdecimal=False))
    status: Mapped[str] = mapped_column(String(15))

    loan: Mapped[Loan] = relationship(back_populates="repayment_schedule")


class LoanPayment(Base):
    __tablename__ = "loan_payments"
    __table_args__ = {"schema": "lending"}

    payment_id: Mapped[int] = mapped_column(primary_key=True)
    loan_id: Mapped[int] = mapped_column(ForeignKey("lending.loans.loan_id"))
    schedule_id: Mapped[int | None] = mapped_column(ForeignKey("lending.repayment_schedule.schedule_id"))
    transaction_id: Mapped[int | None] = mapped_column(ForeignKey("payments.transactions.transaction_id"))
    payment_date: Mapped[dt.datetime] = mapped_column(DateTime)
    amount_paid: Mapped[float] = mapped_column(Numeric(14, 2, asdecimal=False))
    payment_mode: Mapped[str | None] = mapped_column(String(15))

    loan: Mapped[Loan] = relationship(back_populates="payments")
