"""Read access to master.products — reference/configuration data this
service consumes but does not own.
"""
from __future__ import annotations

from app.models.master import Product
from app.repositories.base import BaseRepository


class ProductRepository(BaseRepository[Product]):
    model = Product

    def get_by_code(self, product_code: str) -> Product | None:
        return self.db.query(Product).filter(Product.product_code == product_code, Product.is_active).first()
