"""Provider abstract base class.

Holds the request/queue scaffolding shared by every provider. Concrete
providers only declare what varies between them (`_provider_type`,
`request_model`, the MCP tool name/description) and implement two hooks:

- :meth:`handle_job` — the actual inference work for a claimed job.
- :meth:`result_endpoint` — how a completed request is read back.

The standard submit flow (validate → persist → enqueue), the pgqueuer worker
loop, and terminal-state bookkeeping all live here.
"""

import json
from abc import ABC, abstractmethod
from datetime import datetime
from uuid import UUID, uuid4

import asyncpg
from pgqueuer import QueueManager
from pgqueuer.db import AsyncpgPoolDriver
from pgqueuer.models import Job
from pgqueuer.queries import Queries
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload
from structlog import get_logger

from app.config import ProviderSettings, get_config
from app.data_repository import DataRepository
from app.entities import Request, Task
from app.enum import ProcessStatus, TaskType
from app.util import now_utc

config = get_config()

# Placeholder requestor used until per-caller identity is wired in.
DUMMY_REQUESTOR_ID = UUID("00000000-0000-0000-0000-000000000000")


class Provider(ABC):
    """Abstract base class for providers."""

    def __init__(self, data_repository: DataRepository, **settings):
        self._data_repository = data_repository
        self.settings = dict(settings)
        self._provider_type: str | None = None
        self.request_model: type | None = None
        self.mcp_tool_name: str | None = None
        self.mcp_tool_description: str | None = None

        # Shared queue/pool configuration. A single QueueManager handles all
        # workers for this provider, so the global concurrency limit is
        # worker_count * per-worker concurrency.
        self.asyncpg_dsn = (
            self.settings.get("connection_string", config.db_connection_string)
        ).replace("postgresql+asyncpg://", "postgresql://")
        common = ProviderSettings.model_validate(self.settings)
        self.pool_min_size = common.pool_min_size
        self.pool_max_size = common.pool_max_size
        self.worker_count = common.worker_count
        self.concurrency = common.concurrency
        self.concurrency_limit = self.worker_count * self.concurrency

    @property
    def provider_type(self) -> str | None:
        """Type of this provider."""
        return self._provider_type

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------
    def _tool_description(self, *, source: str, usage: str) -> str:
        """Compose the standard MCP tool description.

        The workflow summary and resilience/polling preamble are identical for
        every provider; only ``source`` and the provider-specific ``usage``
        block (the Args/Returns examples) vary.
        """
        return f"""
        Executes an asynchronous process, polls for its completion, and retrieves the final result.

        This tool streamlines a two-step workflow:
        1. Submits the input payload and obtains a tracking request ID.
        2. Actively polls using the request ID until the task succeeds or fails.

        Metadata:
        - The source configured to be called from this tool is - {source}

        Resilience & Polling Configuration:
        - Employs automatic retry logic with exponential backoff to handle transient issues.
        - Maximum Turnaround Time: {self.settings.get("retry_max_total_duration_seconds", config.retry_max_total_duration_seconds)} seconds (includes a brief grace period).
        - Maximum Polling Attempts: {self.settings.get("retry_max_attempts", config.retry_max_attempts)}.
        - Maximum Delay Between Retries: {self.settings.get("retry_max_delay_seconds", config.retry_max_delay_seconds)} seconds.
""" + usage

    async def _register_request(
        self,
        input: dict,
        start_time: datetime,
        request_id: UUID | None = None,
    ) -> str:
        """Persist a new request (VALIDATE done, INFERENCE pending) and enqueue it.

        Returns the request id as a string.
        """
        request_id = request_id or uuid4()
        request = Request(
            request_id=request_id,
            requestor_id=DUMMY_REQUESTOR_ID,
            request_properties=input,
            status=ProcessStatus.NOT_STARTED,
            provider_type=self.provider_type,
            tasks=[],
        )

        end_time = now_utc()
        await self._data_repository.create_task(
            request,
            TaskType.VALIDATE,
            ProcessStatus.VALIDATION_COMPLETED,
            start_time,
            end_time,
        )
        request.tasks.append(
            Task(task_type=TaskType.INFERENCE, status=ProcessStatus.NOT_STARTED)
        )
        await self._data_repository.save_request(request)
        await self._data_repository.enqueue(
            self._provider_type, {"request_id": str(request_id)}
        )
        return str(request_id)

    def _apply_terminal_state(
        self,
        request: Request,
        task: Task,
        start_time: datetime,
        status: ProcessStatus,
        response_properties: dict,
    ) -> None:
        """Set the terminal status, timings, duration, and output on task + request."""
        end_time = now_utc()
        task.status = status
        task.start_time = start_time
        task.end_time = end_time
        request.response_properties = response_properties
        request.status = status
        request.end_time = end_time
        if request.start_time:
            request.total_duration_seconds = (
                end_time - request.start_time
            ).total_seconds()

    # ------------------------------------------------------------------
    # Worker loop (shared)
    # ------------------------------------------------------------------
    async def run(self) -> None:
        """Run the background pgqueuer worker for this provider."""
        logger = get_logger().bind(entrypoint=self._provider_type)

        pool = await asyncpg.create_pool(
            self.asyncpg_dsn,
            min_size=self.pool_min_size,
            max_size=self.pool_max_size,
        )
        qm = QueueManager(Queries(AsyncpgPoolDriver(pool)))

        @qm.entrypoint(self._provider_type, concurrency_limit=self.concurrency_limit)
        async def handle(job: Job) -> None:
            data = json.loads(job.payload)
            request_id = UUID(data["request_id"])
            task_logger = get_logger().bind(request_id=str(request_id))

            start_time = now_utc()
            async with self._data_repository.async_session() as session:
                async with session.begin():
                    result = await session.execute(
                        select(Task)
                        .options(joinedload(Task.request))
                        .join(Request)
                        .where(
                            Task.request_id == request_id,
                            Task.task_type == TaskType.INFERENCE,
                            Task.status == ProcessStatus.NOT_STARTED,
                            Request.provider_type == self.provider_type,
                        )
                        .limit(1)
                    )
                    task = result.scalar_one_or_none()
                    if not task:
                        task_logger.warning("No pending inference task found")
                        return
                    await self.handle_job(
                        session, task.request, task, start_time, task_logger
                    )

        logger.info(
            "Worker started",
            concurrency_limit=self.concurrency_limit,
            pool_min_size=self.pool_min_size,
            pool_max_size=self.pool_max_size,
        )
        try:
            await qm.run()
        except Exception:
            # Runs as a background task, so log here or the failure is silent.
            logger.exception("Worker failed")
            raise
        finally:
            await pool.close()
            logger.info("Worker stopped")

    # ------------------------------------------------------------------
    # Hooks implemented by concrete providers
    # ------------------------------------------------------------------
    @abstractmethod
    async def request_endpoint(self, input: dict) -> dict:
        """Validate the input, persist a request, enqueue it, return request_id."""
        raise NotImplementedError

    @abstractmethod
    async def handle_job(
        self,
        session: AsyncSession,
        request: Request,
        task: Task,
        start_time: datetime,
        logger,
    ) -> None:
        """Perform the inference work for a claimed job and persist its result."""
        raise NotImplementedError

    @abstractmethod
    async def result_endpoint(self, request_id: str) -> dict:
        """Return the current result/status for a request."""
        raise NotImplementedError
