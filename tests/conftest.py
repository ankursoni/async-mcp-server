"""Shared pytest configuration for a hermetic default test run.

Several app modules read configuration at import time via ``get_config()``, so
the required settings must exist in the environment *before* any app module is
imported. We seed harmless placeholder values here (this file is imported by
pytest before collection). Constructing the config opens no connections, so the
unit suite stays fully hermetic — no live database, server, or network.

Real environment variables always take precedence (``setdefault``), so this
never overrides a value provided for system tests.
"""

import os

os.environ.setdefault(
    "db_connection_string",
    "postgresql+asyncpg://test_user:test_pass@localhost:5432/test_db",
)
os.environ.setdefault("mcp_server_access_key", "test-access-key")
os.environ.setdefault("provider_types", '["local_process"]')
os.environ.setdefault("new_relic_enabled", "False")
