"""Data repository for interacting with the database."""

import asyncio
import json
from abc import ABC
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import asyncpg
from pgqueuer.db import AsyncpgDriver, AsyncpgPoolDriver
from pgqueuer.queries import Queries
from pydantic import ValidationError
from sqlalchemy import delete, func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload
from structlog import get_logger

from app.alembic.run import insert_initial_data, run_db_migrations
from app.config import get_config
from app.entities import (
    Request,
    RequestModel,
    Requestor,
    Task,
    TaskModel,
    TradeMeSuburb,
    TradeMeSuburbModel,
)
from app.enum import ProcessStatus, TaskType

config = get_config()


def _escape_like(value: str) -> str:
    """Make LIKE wildcards in user input literal (escape character: backslash)."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(frozen=True)
class SuburbLookup:
    """Suburbs matching a name: up to ``limit`` rows and how many matched in all."""

    matches: list[TradeMeSuburb]
    total: int


class DataRepository(ABC):
    """Abstract base class for data repository."""

    @classmethod
    def run_migrations(cls, connection_string: str, echo: bool = False) -> None:
        """Run database migrations."""
        run_db_migrations(connection_string, echo)
        asyncio.run(insert_initial_data(connection_string, echo=echo))

        # Install pgqueuer database schema
        async def install_pgqueuer():

            asyncpg_dsn = connection_string.replace(
                "postgresql+asyncpg://", "postgresql://"
            )
            conn = await asyncpg.connect(asyncpg_dsn)
            try:
                queries = Queries(AsyncpgDriver(conn))
                # Fresh database: install. Existing one: converge it to the
                # installed pgqueuer version (idempotent), since workers refuse
                # to start on an out-of-date schema.
                if await queries.has_table("pgqueuer"):
                    await queries.upgrade()
                else:
                    await queries.install()
            finally:
                await conn.close()

        asyncio.run(install_pgqueuer())

    engine: AsyncEngine = None
    async_session: async_sessionmaker = None

    # pgqueuer speaks raw asyncpg (not SQLAlchemy), so it needs its own DSN
    # (``postgresql://`` rather than ``postgresql+asyncpg://``) and its own
    # connection pool.
    _pgq_pool_min_size: int = 1
    _pgq_pool_max_size: int = 10

    def __init__(self, connection_string: str, echo: bool = False):
        """Initialize the data repository with a database connection string."""
        self.connection_string = connection_string
        self.asyncpg_dsn = connection_string.replace(
            "postgresql+asyncpg://", "postgresql://"
        )
        self.engine = create_async_engine(
            connection_string,
            echo=echo,
            pool_pre_ping=True,
        )
        self.async_session = async_sessionmaker(
            self.engine,
            expire_on_commit=False,
            autoflush=False,
        )
        # Lazily-created, process-wide pgqueuer connection pool. Reused across
        # every enqueue so the request hot path does not open and tear down a
        # fresh TCP+auth connection to Postgres on each submit.
        self._pgq_pool: asyncpg.Pool | None = None
        self._pgq_pool_lock = asyncio.Lock()

    async def _get_pgq_pool(self) -> asyncpg.Pool:
        """Return the shared pgqueuer pool, creating it once on first use."""
        if self._pgq_pool is None:
            async with self._pgq_pool_lock:
                if self._pgq_pool is None:
                    self._pgq_pool = await asyncpg.create_pool(
                        self.asyncpg_dsn,
                        min_size=self._pgq_pool_min_size,
                        max_size=self._pgq_pool_max_size,
                    )
        return self._pgq_pool

    async def close(self) -> None:
        """Release pooled resources. Safe to call on shutdown."""
        if self._pgq_pool is not None:
            await self._pgq_pool.close()
            self._pgq_pool = None
        if self.engine is not None:
            await self.engine.dispose()

    async def ping(self) -> None:
        """Lightweight DB connectivity check for readiness probes.

        Raises if the database is unreachable so callers can report NOT ready.
        """
        async with self.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    async def load_requestor(self, requestor_id: UUID) -> Requestor:
        """Load the requestor based on the requestor ID."""
        logger = get_logger().bind(requestor_id=str(requestor_id))
        logger.info("Starting load requestor from database")
        async with self.async_session() as session:
            result = await session.get(Requestor, str(requestor_id))
            if result:
                logger.info("Completed load requestor from database")
                return result
            else:
                logger.warning("Requestor not found")
                return None

    async def save_request(self, request: Request, task: Task = None) -> None:
        """Save a request and its associated tasks to the database."""
        logger = get_logger().bind(
            request=(
                {
                    k: str(v)
                    for k, v in request.__dict__.items()
                    if k not in Request.get_exclude_fields_for_logging()
                }
            ),
            task=(
                (
                    {
                        k: str(v)
                        for k, v in task.__dict__.items()
                        if k not in Task.get_exclude_fields_for_logging()
                    }
                )
                if task
                else None
            ),
        )
        logger.info("Starting save request and task to the database")
        async with self.async_session() as session:
            try:
                async with session.begin():
                    request = await session.merge(request)

                    if task:
                        if not task.task_id:
                            request.tasks.append(task)
                        else:
                            session.add(task)

                    await session.flush()

                    # Validate after flush if you need to check DB-generated IDs
                    RequestModel.model_validate(request)
                    if request.tasks:
                        for t in request.tasks:
                            TaskModel.model_validate(t)

                    logger.info("Completed save request and task to the database")
            except ValidationError as err:
                logger.error(
                    f"Validation error: {err}",
                    stack_info=config.logging_is_debug_mode,
                    exc_info=config.logging_is_debug_mode,
                )
                # session.begin() already rolls back on exception exit; no manual rollback needed
                raise err
            except Exception as err:
                logger.error(
                    f"Unexpected error: {err}",
                    stack_info=config.logging_is_debug_mode,
                    exc_info=config.logging_is_debug_mode,
                )
                raise err

    async def load_request(self, request_id: UUID) -> Request:
        """Load a request from the database by request ID."""
        logger = get_logger().bind(request_id=str(request_id))
        logger.info("Starting load request from database")
        async with self.async_session() as session:
            result = await session.get(Request, str(request_id))
            if result:
                logger.info("Completed load request from database")
                return result
            else:
                logger.warning("Request not found")
                return None

    async def enqueue(self, entrypoint: str, payload: dict) -> None:
        """Enqueue a job via pgqueuer using the shared connection pool."""
        logger = get_logger().bind(entrypoint=entrypoint, payload=payload)
        logger.info("Starting enqueue")
        pool = await self._get_pgq_pool()
        queries = Queries(AsyncpgPoolDriver(pool))
        await queries.enqueue(entrypoint, payload=json.dumps(payload).encode())
        logger.info("Completed enqueue")

    async def create_task(
        self,
        request: Request,
        task_type: TaskType,
        status: ProcessStatus,
        start_time: datetime,
        end_time: datetime,
        task_process_duration_seconds: float = None,
        error: str = None,
    ) -> Task:
        """Create a new task for a given request."""
        logger = get_logger().bind(
            request=(
                (
                    {
                        k: str(v)
                        for k, v in request.__dict__.items()
                        if k not in Request.get_exclude_fields_for_logging()
                    }
                )
                if request
                else None
            ),
            task_type=task_type,
            status=status,
            start_time=start_time,
            end_time=end_time,
            error=error,
        )
        logger.info("Starting create task for a given request")
        if request.status == ProcessStatus.NOT_STARTED:
            request.status = ProcessStatus.STARTED
            request.start_time = start_time

        total_duration_seconds = (end_time - start_time).total_seconds()
        task_process_duration_seconds = (
            total_duration_seconds
            if task_process_duration_seconds is None
            else task_process_duration_seconds
        )
        task = Task(
            request_id=request.request_id,
            task_type=task_type,
            status=status,
            start_time=start_time,
            end_time=end_time,
            task_process_duration_seconds=task_process_duration_seconds,
            total_duration_seconds=total_duration_seconds,
        )
        if task_type == TaskType.INFERENCE:
            request.inference_process_duration_seconds = task_process_duration_seconds
            request.status = status
        if status != ProcessStatus.STARTED:
            request.status = status
            request.end_time = end_time
            request.total_duration_seconds = (
                end_time - request.start_time
            ).total_seconds()

        request.tasks.append(task)
        logger.info("Completed create task for a given request")
        return task

    async def reset_failed_request(
        self, provider_type: str, request_properties: dict
    ) -> UUID | None:
        """Reset a failed request with identical input so its job can resume.

        Looks for a request of ``provider_type`` whose ``request_properties``
        equal the given dict exactly (JSONB equality, done in the database) and
        whose INFERENCE task failed. If found, the request and its inference task
        go back to NOT_STARTED, the stored ``error`` is dropped (progress such as
        a page checkpoint is kept) and the change is committed, so the caller can
        re-enqueue it. Returns the request id, or ``None`` when there is nothing
        to resume.
        """
        logger = get_logger().bind(provider_type=provider_type)
        async with self.async_session() as session:
            async with session.begin():
                result = await session.execute(
                    select(Request)
                    .options(selectinload(Request.tasks))
                    .join(Task)
                    .where(
                        Request.provider_type == provider_type,
                        Request.request_properties == request_properties,
                        Task.task_type == TaskType.INFERENCE,
                        Task.status == ProcessStatus.INFERENCE_FAILED,
                    )
                    .limit(1)
                )
                failed = result.scalars().first()
                if not failed:
                    return None
                failed.status = ProcessStatus.NOT_STARTED
                for task in failed.tasks:
                    if task.task_type == TaskType.INFERENCE:
                        task.status = ProcessStatus.NOT_STARTED
                        task.start_time = None
                        task.end_time = None
                progress = dict(failed.response_properties or {})
                progress.pop("error", None)
                failed.response_properties = progress
            logger.info(
                "Reset failed request for resume", request_id=str(failed.request_id)
            )
            return failed.request_id

    @staticmethod
    def _suburb_area_filters(district: str | None, region: str | None) -> list:
        """Optional case-insensitive 'contains' filters on district and region."""
        filters = []
        if district and district.strip():
            pattern = f"%{_escape_like(district.strip())}%"
            filters.append(TradeMeSuburb.district.ilike(pattern, escape="\\"))
        if region and region.strip():
            pattern = f"%{_escape_like(region.strip())}%"
            filters.append(TradeMeSuburb.region.ilike(pattern, escape="\\"))
        return filters

    async def find_trademe_suburbs(
        self,
        name: str,
        district: str | None = None,
        region: str | None = None,
        limit: int = 10,
    ) -> "SuburbLookup":
        """Resolve a free-text suburb name against the Trade Me suburb table.

        Tries an exact, then prefix, then contains match (case-insensitive,
        backed by the pg_trgm GIN index) and returns the first tier with any
        hits, narrowed by optional ``district`` / ``region`` text (contains,
        case-insensitive). ``%`` and ``_`` in the input are literal characters.
        Returns at most ``limit`` rows plus the tier's total, so callers can
        tell when the list was cut short.
        """
        name = _escape_like(name.strip())
        area = self._suburb_area_filters(district, region)
        async with self.async_session() as session:
            for pattern in (name, f"{name}%", f"%{name}%"):
                conditions = [TradeMeSuburb.name.ilike(pattern, escape="\\"), *area]
                total = await session.scalar(
                    select(func.count()).select_from(TradeMeSuburb).where(*conditions)
                )
                if total:
                    rows = await session.scalars(
                        select(TradeMeSuburb)
                        .where(*conditions)
                        .order_by(
                            TradeMeSuburb.name,
                            TradeMeSuburb.region,
                            TradeMeSuburb.district,
                        )
                        .limit(limit)
                    )
                    return SuburbLookup(matches=list(rows), total=total)
        return SuburbLookup(matches=[], total=0)

    async def suggest_trademe_suburbs(
        self,
        name: str,
        district: str | None = None,
        region: str | None = None,
        limit: int = 5,
    ) -> list[TradeMeSuburb]:
        """Closest suburb names by trigram similarity, for "did you mean" hints.

        Uses pg_trgm's ``%`` operator (similarity above the server's
        ``pg_trgm.similarity_threshold``, 0.3 by default) on the GIN index.
        Suggestions only: never used to pick a suburb automatically.
        """
        name = name.strip()
        similarity = func.similarity(TradeMeSuburb.name, name)
        async with self.async_session() as session:
            rows = await session.scalars(
                select(TradeMeSuburb)
                .where(
                    TradeMeSuburb.name.op("%")(name),
                    *self._suburb_area_filters(district, region),
                )
                .order_by(similarity.desc(), TradeMeSuburb.name, TradeMeSuburb.region)
                .limit(limit)
            )
            return list(rows)

    async def replace_trademe_suburbs(
        self, rows: list[dict], chunk_size: int = 1000
    ) -> int:
        """Replace the whole Trade Me suburb table in one transaction."""
        for row in rows:
            TradeMeSuburbModel.model_validate(row)
        async with self.async_session() as session:
            async with session.begin():
                await session.execute(delete(TradeMeSuburb))
                for start in range(0, len(rows), chunk_size):
                    await session.execute(
                        insert(TradeMeSuburb), rows[start : start + chunk_size]
                    )
        return len(rows)
