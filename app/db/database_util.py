from typing import TypeVar

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session


T = TypeVar("T")


async def async_update_and_commit(db: AsyncSession, obj: T, data: BaseModel) -> T:
    """
    Mets à jour un objet en base et commite la transaction.
    """
    for k, v in data.items():
        setattr(obj, k, v)

    return await async_insert_and_commit(db, obj)


async def async_insert_and_commit(db: AsyncSession, obj: T) -> T:
    """Insère un objet en base et valide la transaction (async)."""
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return obj


async def async_insert_into_db_flush(db: AsyncSession, obj):
    """Insère un objet générique dans la base de données."""

    db.add(obj)
    await db.flush()
    await db.refresh(obj)
    return obj


def insert_into_db_commit(db: Session, obj):
    """Insère un objet générique dans la base de données."""

    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


def insert_into_db_flush(db: Session, obj):
    """Insère un objet générique dans la base de données."""

    db.add(obj)
    db.flush()
    db.refresh(obj)
    return obj
