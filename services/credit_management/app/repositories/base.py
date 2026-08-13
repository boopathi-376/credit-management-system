"""Generic CRUD primitives shared by every repository.

Repositories never call `db.commit()` — only `add()`/`flush()`. The
transaction boundary belongs to whoever called the repository (a service
method), so several repositories can participate in one atomic unit of
work. See app.database.session_scope / app.database.get_db for where that
commit actually happens.
"""
from __future__ import annotations

from typing import Generic, TypeVar

from sqlalchemy.orm import Session

ModelT = TypeVar("ModelT")


class BaseRepository(Generic[ModelT]):
    model: type[ModelT]

    def __init__(self, db: Session):
        self.db = db

    def get_by_id(self, pk: int) -> ModelT | None:
        return self.db.get(self.model, pk)

    def add(self, entity: ModelT) -> ModelT:
        """Stages the entity and flushes so its generated PK is available
        to the caller immediately — does not commit.
        """
        self.db.add(entity)
        self.db.flush()
        return entity
