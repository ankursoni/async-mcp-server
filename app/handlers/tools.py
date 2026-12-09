"""MCP tool handlers."""

from contextlib import nullcontext

import newrelic.agent
from fastmcp import Context, FastMCP
from structlog import get_logger

from app.config import get_config
from app.enum import FailureCode
from app.errors import failure_output
from app.providers import Provider

config = get_config()


def register_tools(mcp: FastMCP, provider: Provider) -> None:
    """Register tools to the MCP server."""

    # request_id is None when the submit itself fails (e.g. invalid input), so
    # the declared output schema must allow it or FastMCP rejects the failure.
    async def mcp_tool(input: dict, ctx: Context) -> dict[str, str | dict | None]:
        """Call API service with retry logic."""
        logger = get_logger()
        logger.info("Starting call API service with retry tool", input=input)
        request_id: str | None = None

        # Use real New Relic context managers only when enabled; otherwise no-ops.
        # The `with` statements forward exceptions to __exit__ so APM records
        # failures correctly, and guard against __enter__ raising.
        transaction = (
            newrelic.agent.BackgroundTask(
                newrelic.agent.application(),
                name=provider.mcp_tool_name,
                group="MCP",
            )
            if config.new_relic_enabled
            else nullcontext()
        )

        def function_trace(name: str):
            return (
                newrelic.agent.FunctionTrace(name=name, group="MCP")
                if config.new_relic_enabled
                else nullcontext()
            )

        try:
            with transaction:
                if config.new_relic_enabled:
                    newrelic.agent.add_custom_attribute(
                        "mcp.tool", provider.mcp_tool_name
                    )

                # Start processing and get a request ID
                async def post_request() -> dict[str, str]:
                    request_resp = await provider.request_endpoint(input)
                    if (
                        not request_resp
                        or str.strip(request_resp.get("request_id", "")) == ""
                    ):
                        raise ValueError(
                            "Invalid response from request endpoint", request_resp
                        )
                    return request_resp.get("request_id")

                with function_trace("post_request"):
                    request_id = await post_request()
                logger.info("Request ID", request_id=request_id)
                if config.new_relic_enabled:
                    newrelic.agent.add_custom_attribute("request_id", request_id)

                # Poll for result using the request ID
                async def poll_result(request_id: str) -> dict[str, str | dict]:
                    result_resp = await provider.result_endpoint(request_id)
                    status = (
                        (result_resp.get("status", "") if result_resp else "")
                        .strip()
                        .lower()
                    )
                    output = result_resp.get("output", {}) if result_resp else {}

                    # No status at all -> the response is unusable.
                    if status == "":
                        raise ValueError(
                            "Invalid response from result endpoint", result_resp
                        )

                    # Not terminal yet -> let result_endpoint's retry keep polling.
                    if status not in ["completed", "failed"]:
                        raise RuntimeError(
                            f"Processing not completed yet, current status: {status}"
                        )

                    # Normalise output to a dict so the contract is uniform.
                    if not isinstance(output, dict):
                        output = {"result": output} if output else {}

                    # Terminal failure: surface a structured, machine-readable
                    # failure with a code instead of masking an empty result as
                    # "invalid" (which would hide the real cause and, worse, look
                    # like a transient error the caller should retry).
                    if status == "failed":
                        output.setdefault(
                            "code", FailureCode.INFERENCE_PROVIDER_ERROR.value
                        )
                        if not output.get("error"):
                            output["error"] = (
                                "Backend reported the request as failed "
                                "without a result."
                            )

                    return {
                        "request_id": request_id,
                        "status": status,
                        "output": output,
                    }

                with function_trace("poll_result"):
                    result = await poll_result(request_id)
                if config.new_relic_enabled:
                    newrelic.agent.add_custom_attribute(
                        "result.status", result.get("status")
                    )
                return result

        except Exception as e:
            logger.error("Error in call API service with retry tool", error=str(e))
            if config.new_relic_enabled:
                newrelic.agent.notice_error()
            # Always return a dict `output` carrying a machine-readable `code`,
            # so callers get a uniform contract and can distinguish permanent
            # failures (validation/not-found) from transient ones (timeout).
            return {
                "request_id": request_id,
                "status": "failed",
                "output": failure_output(e),
            }

    mcp_tool.__name__ = provider.mcp_tool_name
    mcp.tool(
        name=provider.mcp_tool_name,
        description=provider.mcp_tool_description,
    )(mcp_tool)
