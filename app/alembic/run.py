"""Run database migrations."""

import asyncio
import os
from uuid import UUID

from alembic import command
from alembic.config import Config
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.entities import Requestor


async def insert_initial_data(connection_string: str, echo: bool = False) -> None:
    """Insert initial data into the database after migrations."""

    migrations_path = os.path.dirname(__file__)
    alembic_cfg = Config(os.path.join(migrations_path, "alembic.ini"))
    connection_string = (
        alembic_cfg.get_main_option("sqlalchemy.url")
        if connection_string == "<default>"
        else connection_string
    )

    engine = create_async_engine(connection_string, echo=echo)
    async_session = sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async with async_session() as session:
        async with session.begin():
            # Seed the default requestor(s). ON CONFLICT DO NOTHING makes this
            # atomic and safe to run from multiple replicas concurrently (a
            # check-then-insert would race and hit a primary-key violation).
            requestors = [
                {
                    "requestor_id": UUID("00000000-0000-0000-0000-000000000000"),
                    "name": "Dummy Requestor",
                    "access_key": "000000",
                    "is_enabled": True,
                },
            ]
            stmt = (
                pg_insert(Requestor)
                .values(requestors)
                .on_conflict_do_nothing(index_elements=["requestor_id"])
            )
            await session.execute(stmt)

    await engine.dispose()


def run_db_migrations(connection_string: str, echo: bool = False) -> None:
    """Run database migrations using Alembic."""

    migrations_path = os.path.dirname(__file__)
    alembic_cfg = Config(os.path.join(migrations_path, "alembic.ini"))
    (
        alembic_cfg.set_main_option("sqlalchemy.url", connection_string)
        if connection_string != "<default>"
        else alembic_cfg.get_main_option("sqlalchemy.url")
    )
    if echo:
        alembic_cfg.set_main_option("sqlalchemy.echo", "true")

    command.upgrade(alembic_cfg, "head")


if __name__ == "__main__":
    run_db_migrations("<default>", echo=True)
    asyncio.run(insert_initial_data("<default>", echo=True))
