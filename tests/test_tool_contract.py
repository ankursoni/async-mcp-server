"""Unit tests for the MCP tool's failure contract (no live server needed).

Drives the actual tool registered by ``register_tools`` through a capturing
fake FastMCP + a fake provider, so the ``{request_id, status, output<dict>}``
contract and machine-readable failure codes are exercised end to end.
"""

import json

from fastmcp import Client, FastMCP

from app.enum import FailureCode
from app.errors import RequestNotFoundError
from app.handlers.tools import register_tools


class _FakeMCP:
    def __init__(self):
        self.captured = None

    def tool(self, name=None, description=None):
        def deco(fn):
            self.captured = fn
            return fn

        return deco


class _FakeProvider:
    mcp_tool_name = "fake_tool"
    mcp_tool_description = "desc"

    def __init__(self, request_impl, result_impl):
        self._req = request_impl
        self._res = result_impl

    async def request_endpoint(self, input):
        return await self._req(input)

    async def result_endpoint(self, request_id):
        return await self._res(request_id)


async def _ret(value):
    return value


async def _run(request_impl, result_impl):
    mcp = _FakeMCP()
    register_tools(mcp, _FakeProvider(request_impl, result_impl))
    return await mcp.captured({"text": "x"}, None)


async def test_success_returns_completed_dict():
    r = await _run(
        lambda i: _ret({"request_id": "r1"}),
        lambda rid: _ret({"status": "completed", "output": {"text": "done"}}),
    )
    assert r == {"request_id": "r1", "status": "completed", "output": {"text": "done"}}


async def test_failed_empty_output_gets_a_code():
    # The 17094a9 bug: a terminal 'failed' with empty output must surface a
    # structured, coded failure, not be masked as an invalid response.
    r = await _run(
        lambda i: _ret({"request_id": "r2"}),
        lambda rid: _ret({"status": "failed", "output": {}}),
    )
    assert r["status"] == "failed"
    assert isinstance(r["output"], dict)
    assert r["output"]["code"] == FailureCode.INFERENCE_PROVIDER_ERROR.value
    assert r["output"]["error"]


async def test_failed_detail_is_preserved():
    r = await _run(
        lambda i: _ret({"request_id": "r3"}),
        lambda rid: _ret(
            {"status": "failed", "output": {"error": "boom", "listings": []}}
        ),
    )
    assert r["output"]["error"] == "boom"
    assert r["output"]["listings"] == []
    assert r["output"]["code"] == FailureCode.INFERENCE_PROVIDER_ERROR.value


async def test_exception_maps_to_failure_code():
    async def raise_not_found(rid):
        raise RequestNotFoundError("missing")

    r = await _run(lambda i: _ret({"request_id": "r4"}), raise_not_found)
    assert r["status"] == "failed"
    assert r["output"]["code"] == FailureCode.NOT_FOUND_ERROR.value


async def test_empty_request_id_is_validation_error():
    r = await _run(lambda i: _ret({"request_id": ""}), lambda rid: _ret({}))
    assert r["status"] == "failed"
    assert r["output"]["code"] == FailureCode.VALIDATION_ERROR.value


async def test_submit_failure_passes_fastmcp_output_validation():
    """A failed submit has no request_id; the real FastMCP schema must accept it."""

    async def reject(_input):
        raise ValueError("bad input")

    mcp = FastMCP("contract-test")
    register_tools(mcp, _FakeProvider(reject, _ret))
    async with Client(mcp) as client:
        result = await client.call_tool(
            "fake_tool", {"input": {}}, raise_on_error=False
        )

    assert not result.is_error, result.content[0].text
    body = json.loads(result.content[0].text)
    assert body["request_id"] is None
    assert body["status"] == "failed"
    assert body["output"]["code"] == FailureCode.VALIDATION_ERROR.value
