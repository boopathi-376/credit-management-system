"""ORM models for the `master` schema — reference/configuration data."""
from __future__ import annotations

from sqlalchemy import Boolean, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Product(Base):
    __tablename__ = "products"
    __table_args__ = {"schema": "master"}

    product_id: Mapped[int] = mapped_column(primary_key=True)
    product_code: Mapped[str] = mapped_column(String(30))
    product_name: Mapped[str] = mapped_column(Text)
    product_category: Mapped[str] = mapped_column(String(20))
    currency_code: Mapped[str | None] = mapped_column(String(3))
    base_interest_rate: Mapped[float | None] = mapped_column(Numeric(6, 4, asdecimal=False))
    is_active: Mapped[bool] = mapped_column(Boolean)
