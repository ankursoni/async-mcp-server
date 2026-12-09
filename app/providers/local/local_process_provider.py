"""Local process provider."""

import asyncio
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

from app.entities import Request, Task
from app.enum import ProcessStatus
from app.errors import RequestNotFoundError
from app.providers.base import Provider
from app.util import RetryWithExponentialBackoff, now_utc


class RequestModel(BaseModel):
    text: str


class LocalProcessProvider(Provider):

    def __init__(self, data_repository, **settings):
        super().__init__(data_repository, **settings)
        self._provider_type = "local_process"
        self.request_model = RequestModel
        self.mcp_tool_name = "async_local_process_execution_tool"
        self.mcp_tool_description = self._tool_description(
            source="/docs",
            usage="""
        Args:
            input (dict): The data payload for the API service.
                          Example: {"text": "<string>"}

        Returns:
            dict: The processing outcome or an error message.
                  Success Example: {"request_id": "<guid>", "status": "completed", "output": {"text": "<string>"}}
                  Error Example: {"request_id": "<guid>", "status": "failed", "output": {"error": "<message>", "code": "<failure_code>"}}
""",
        )

    # No retry here: the submit writes a request row and enqueues a job, so it is
    # not idempotent — retrying a partial failure would create duplicate requests
    # / double-enqueue. Retry lives on result_endpoint (an idempotent poll).
    async def request_endpoint(self, input: dict) -> dict[str, str]:
        logger = get_logger()
        start_time = now_utc()

        logger.info("Validating input against RequestModel schema", input=input)
        self.request_model(**input)

        request_id = await self._register_request(input, start_time)
        logger.info("Completed request endpoint", request_id=request_id)
        return {"request_id": request_id}

    async def handle_job(
        self,
        session: AsyncSession,
        request: Request,
        task: Task,
        start_time: datetime,
        logger,
    ) -> None:
        sleep_seconds = int(self.settings.get("sleep", 1))
        logger.info(
            "Sleeping as part of processing inference task",
            sleep_seconds=sleep_seconds,
        )
        await asyncio.sleep(sleep_seconds)

        output = {"text": f"output for {request.request_properties.get('text', '')}"}
        self._apply_terminal_state(
            request, task, start_time, ProcessStatus.INFERENCE_COMPLETED, output
        )
        await session.flush()
        logger.info("Marked inference task as completed", task_id=str(task.task_id))

    @RetryWithExponentialBackoff()
    async def result_endpoint(self, request_id: str) -> dict[str, str | dict]:
        logger = get_logger().bind(request_id=request_id)

        logger.info("Starting result endpoint")
        request = await self._data_repository.load_request(UUID(request_id))
        if not request:
            logger.error("Request ID not found")
            raise RequestNotFoundError(f"Request ID {request_id} not found")

        if request.provider_type != self.provider_type:
            logger.error(
                "Request ID belongs to a different provider type",
                request_provider_type=request.provider_type,
                expected_provider_type=self.provider_type,
            )
            raise RequestNotFoundError(
                f"Request ID {request_id} does not belong to provider {self.provider_type}"
            )

        if request.status == ProcessStatus.INFERENCE_COMPLETED:
            output = request.response_properties or {}
            logger.info("Completed result endpoint", status="completed")
            return {"status": "completed", "output": output}

        # The background worker has not finished processing yet; the retry
        # decorator will poll again until the request reaches a terminal state.
        logger.info("Inference not completed yet", status=str(request.status))
        raise RuntimeError(f"Processing not completed yet, status: {request.status}")
