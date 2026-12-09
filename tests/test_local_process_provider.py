import json

import pytest
from fastmcp import Client
from fastmcp.client.auth import BearerAuth

from app.config import get_config

config = get_config()
auth = BearerAuth(token=config.mcp_server_access_key)


@pytest.mark.system
async def test_success():
    # arrange
    async with Client("http://localhost:8000/mcp", auth=auth) as client:

        # act
        result = await client.call_tool(
            "async_local_process_execution_tool",
            arguments={"input": {"text": "Hello, world!"}},
        )

        # assert
        assert result is not None
        assert result.content is not None
        assert len(result.content) > 0
        assert str.strip(result.content[0].text) != ""

        result_json = json.loads(result.content[0].text)
        assert result_json is not None
        assert result_json.get("request_id", None) is not None
        assert result_json.get("status", None) is not None
        assert result_json.get("status") == "completed"
        assert len(result_json.get("output", {})) > 0
        assert result_json.get("output", {}).get("text", None) is not None
        assert result_json.get("output", {}).get("text") == "output for Hello, world!"
