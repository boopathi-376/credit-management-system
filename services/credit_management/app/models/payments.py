"""ORM models for the `payments` schema."""
from __future__ import annotations

import datetime as dt

from sqlalchemy import CHAR, Date, DateTime, ForeignKey, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class TransactionType(Base):
    __tablename__ = "transaction_types"
    __table_args__ = {"schema": "payments"}

    transaction_type_code: Mapped[str] = mapped_column(String(20), primary_key=True)
    direction: Mapped[str | None] = mapped_column(String(10))


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = {"schema": "payments"}

    transaction_id: Mapped[int] = mapped_column(primary_key=True)
    txn_reference: Mapped[str] = mapped_column(String(30))
    account_id: Mapped[int] = mapped_column(ForeignKey("core.accounts.account_id"))
    transaction_type_code: Mapped[str] = mapped_column(
        String(20), ForeignKey("payments.transaction_types.transaction_type_code")
    )
    # payments.channels isn't mapped in this service (no relationship needed
    # here); the FK constraint already lives in the database itself.
    channel_code: Mapped[str] = mapped_column(String(15))
    amount: Mapped[float] = mapped_column(Numeric(18, 2, asdecimal=False))
    currency_code: Mapped[str] = mapped_column(CHAR(3))
    value_date: Mapped[dt.date] = mapped_column(Date)
    posted_at: Mapped[dt.datetime] = mapped_column(DateTime)
    txn_status: Mapped[str] = mapped_column(String(15))
