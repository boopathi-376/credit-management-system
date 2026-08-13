"""ORM models. Import order matters: a module referencing another schema's
table via ForeignKey needs that table registered in Base.metadata first, so
core/master load before payments/general_ledger/lending.
"""
from app.models.core import (
    Account,
    Branch,
    Customer,
    CustomerEmployment,
    CustomerIncome,
    CustomerKyc,
    CustomerRiskProfile,
    Employee,
)
from app.models.master import Product
from app.models.payments import Transaction, TransactionType
from app.models.general_ledger import ChartOfAccount, GlMapping, JournalEntry
from app.models.lending import (
    ApplicationReview,
    Collateral,
    Loan,
    LoanApplication,
    LoanGuarantor,
    LoanOffer,
    LoanPayment,
    RepaymentScheduleEntry,
)
from app.models.audit import AuditLog

__all__ = [
    "Account",
    "Branch",
    "Customer",
    "CustomerEmployment",
    "CustomerIncome",
    "CustomerKyc",
    "CustomerRiskProfile",
    "Employee",
    "Product",
    "Transaction",
    "TransactionType",
    "ChartOfAccount",
    "GlMapping",
    "JournalEntry",
    "LoanApplication",
    "ApplicationReview",
    "LoanOffer",
    "Loan",
    "LoanGuarantor",
    "Collateral",
    "RepaymentScheduleEntry",
    "LoanPayment",
    "AuditLog",
]
