import asyncio
import enum
from importlib import import_module
import os
import sys
from uuid import UUID

from geoalchemy2 import WKBElement
from sqlalchemy import select
import yaml

from app.db.database import close_postgres_connection, connect_to_postgres, db


def load_model(import_path):
    package, model_name = import_path.rsplit(".", maxsplit=1)
    return getattr(import_module(package), model_name)


def sanitize_value(value):
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, enum.Enum):
        return value.name
    if isinstance(value, WKBElement):
        return str(value)
    return value


async def dump_fixture(session, import_path, filename):
    full_filename = os.path.join(os.path.dirname(__file__), "data", filename)

    model = load_model(import_path)

    query = select(model)
    result = await session.execute(query)
    objs = result.scalars().all()

    output_data = {
        "objects": [
            {
                "model": import_path,
                "data": {
                    field.name: sanitize_value(getattr(obj, field.name))
                    for field in obj.__table__.columns
                },
            }
            for obj in objs
        ]
    }

    with open(full_filename, "w", encoding="utf-8") as f:
        yaml.dump(output_data, f)


if __name__ == "__main__":

    async def run():
        await connect_to_postgres()
        session = db.session_factory()
        try:
            await dump_fixture(session, sys.argv[1], sys.argv[2])
        finally:
            await session.close()
            await close_postgres_connection()

    asyncio.run(run())
