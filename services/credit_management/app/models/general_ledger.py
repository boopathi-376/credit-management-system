"""ORM models for the `general_ledger` schema.

This service never writes a journal entry directly with a raw INSERT — it
always goes through PostingService, which resolves the GL mapping and posts
both legs atomically so the ledger can never go out of balance.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import CHAR, DateTime, ForeignKey, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ChartOfAccount(Base):
    __tablename__ = "chart_of_accounts"
    __table_args__ = {"schema": "general_ledger"}

    gl_account_id: Mapped[int] = mapped_column(primary_key=True)
    gl_code: Mapped[str] = mapped_column(String(15))
    gl_name: Mapped[str] = mapped_column(Text)
    account_class: Mapped[str] = mapped_column(String(15))
    normal_balance: Mapped[str] = mapped_column(CHAR(1))


class GlMapping(Base):
    __tablename__ = "gl_mapping"
    __table_args__ = {"schema": "general_ledger"}

    mapping_id: Mapped[int] = mapped_column(primary_key=True)
    transaction_type_code: Mapped[str] = mapped_column(
        String(20), ForeignKey("payments.transaction_types.transaction_type_code")
    )
    product_id: Mapped[int | None] = mapped_column(ForeignKey("master.products.product_id"))
    debit_gl_account_id: Mapped[int] = mapped_column(ForeignKey("general_ledger.chart_of_accounts.gl_account_id"))
    credit_gl_account_id: Mapped[int] = mapped_column(ForeignKey("general_ledger.chart_of_accounts.gl_account_id"))


class JournalEntry(Base):
    __tablename__ = "journal_entries"
    __table_args__ = {"schema": "general_ledger"}

    entry_id: Mapped[int] = mapped_column(primary_key=True)
    transaction_id: Mapped[int] = mapped_column(ForeignKey("payments.transactions.transaction_id"))
    gl_account_id: Mapped[int] = mapped_column(ForeignKey("general_ledger.chart_of_accounts.gl_account_id"))
    account_id: Mapped[int | None] = mapped_column(ForeignKey("core.accounts.account_id"))
    debit_credit: Mapped[str] = mapped_column(CHAR(1))
    amount: Mapped[float] = mapped_column(Numeric(18, 2, asdecimal=False))
    posted_at: Mapped[dt.datetime] = mapped_column(DateTime)
