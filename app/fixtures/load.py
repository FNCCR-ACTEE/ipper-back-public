import asyncio
from importlib import import_module
import os
import sys

import yaml

from app.db.database import close_postgres_connection, connect_to_postgres, db


def load_model(import_path):
    package, model_name = import_path.rsplit(".", maxsplit=1)
    return getattr(import_module(package), model_name)


async def load_fixture(session, filename):
    full_filename = os.path.join(os.path.dirname(__file__), "data", filename)

    with open(full_filename, "r", encoding="utf-8") as f:
        items_to_create = yaml.safe_load(f)

    for item in items_to_create["objects"]:
        model = load_model(item["model"])

        new_obj = model(**item["data"])
        merged_obj = await session.merge(new_obj)

        session.add(merged_obj)

    await session.commit()


if __name__ == "__main__":

    async def run():
        await connect_to_postgres()
        session = db.session_factory()
        try:
            await load_fixture(session, sys.argv[1])
        finally:
            await session.close()
            await close_postgres_connection()

    asyncio.run(run())
