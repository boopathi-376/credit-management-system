"""Posts double-entry transactions to payments.transactions +
general_ledger.journal_entries — the one place this happens.

Disbursement and payment-recording both need to move money in exactly this
same way; giving that logic one home here is the direct fix for "a credit
band table and a rate card each maintained twice" pattern this project has
hit before. Callers never construct a Transaction/JournalEntry row
themselves.

Idempotent by construction: `txn_reference` is unique in the database, so
posting the same reference twice returns the original transaction instead
of creating a duplicate — safe to retry after a timeout.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy.orm import Session

from app.models.core import Account
from app.models.general_ledger import ChartOfAccount, GlMapping, JournalEntry
from app.models.master import Product
from app.models.payments import Transaction, TransactionType

# Maps a deposit product's code prefix to the GL account it posts against.
# Mirrors the same categorization used when this ledger was first seeded —
# kept here as the one place that mapping lives for application code.
_DEPOSIT_GL_BY_PREFIX = {"TD_": "2300", "CUR": "2200", "SAV": "2100"}


class LedgerRepository:
    def __init__(self, db: Session):
        self.db = db

    def post(
        self,
        *,
        account_id: int,
        transaction_type_code: str,
        channel_code: str,
        amount: float,
        txn_reference: str,
        value_date: dt.date | None = None,
    ) -> Transaction:
        existing = self.db.query(Transaction).filter(Transaction.txn_reference == txn_reference).first()
        if existing is not None:
            return existing

        account = self.db.get(Account, account_id)
        if account is None:
            raise ValueError(f"No account with account_id={account_id}")

        txn_type = self.db.get(TransactionType, transaction_type_code)
        if txn_type is None:
            raise ValueError(f"Unknown transaction_type_code={transaction_type_code!r}")

        mapping = (
            self.db.query(GlMapping)
            .filter(GlMapping.transaction_type_code == transaction_type_code, GlMapping.product_id.is_(None))
            .first()
        )
        if mapping is None:
            raise ValueError(f"No general_ledger.gl_mapping row for {transaction_type_code!r}")

        customer_gl_id = self._customer_facing_gl_account_id(account)
        is_customer_credit = txn_type.direction == "CREDIT"
        other_gl_id = mapping.debit_gl_account_id if is_customer_credit else mapping.credit_gl_account_id

        now = dt.datetime.utcnow()
        value_date = value_date or now.date()

        txn = Transaction(
            txn_reference=txn_reference,
            account_id=account_id,
            transaction_type_code=transaction_type_code,
            channel_code=channel_code,
            amount=amount,
            currency_code=account.currency_code,
            value_date=value_date,
            posted_at=now,
            txn_status="POSTED",
        )
        self.db.add(txn)
        self.db.flush()

        customer_leg = JournalEntry(
            transaction_id=txn.transaction_id,
            gl_account_id=customer_gl_id,
            account_id=account_id,
            debit_credit="C" if is_customer_credit else "D",
            amount=amount,
            posted_at=now,
        )
        other_leg = JournalEntry(
            transaction_id=txn.transaction_id,
            gl_account_id=other_gl_id,
            account_id=None,
            debit_credit="D" if is_customer_credit else "C",
            amount=amount,
            posted_at=now,
        )
        self.db.add_all([customer_leg, other_leg])
        self.db.flush()
        # core.accounts.ledger_balance updates via the database trigger on
        # journal_entries insert — this service never writes that column.
        return txn

    def _customer_facing_gl_account_id(self, account: Account) -> int:
        product = self.db.get(Product, account.product_id)
        gl_code = next(
            (code for prefix, code in _DEPOSIT_GL_BY_PREFIX.items() if product.product_code.startswith(prefix)),
            "2100",
        )
        gl_account = self.db.query(ChartOfAccount).filter(ChartOfAccount.gl_code == gl_code).first()
        if gl_account is None:
            raise ValueError(f"No chart_of_accounts row for gl_code={gl_code!r}")
        return gl_account.gl_account_id
