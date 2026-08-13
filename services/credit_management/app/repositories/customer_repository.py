"""Read access to core.customers for the credit management service.

This service does not own customer data — it's created and maintained by
the core banking platform itself — so this repository is deliberately
read-only. No create/update methods exist here on purpose.
"""
from __future__ import annotations

from app.models.core import Customer
from app.repositories.base import BaseRepository


class CustomerRepository(BaseRepository[Customer]):
    model = Customer

    def get_by_customer_number(self, customer_number: str) -> Customer | None:
        # Normalized to the canonical CUS-0000001 casing before the exact
        # match: a customer typing (or a chat model faithfully relaying)
        # "cus-0000200" would otherwise get a false "no such customer" for
        # an ID that genuinely exists, purely on case — observed live,
        # not hypothetical. Normalizing the query value keeps this an
        # indexed equality lookup rather than switching to ILIKE/upper().
        normalized = customer_number.strip().upper()
        return self.db.query(Customer).filter(Customer.customer_number == normalized).first()
