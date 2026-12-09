"""Entry point: ``python -m app.main``.

Start-up has two phases:

1. ``build_app`` does the synchronous work that must finish before any
   connection is accepted (logging, APM, migrations, providers) and returns
   the ASGI app: FastAPI for REST, with the FastMCP app mounted at ``/mcp``.
2. ``inference_worker_lifespan`` then owns the background pgqueuer workers,
   one per provider, for as long as the server runs.
"""

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator, Callable

import newrelic.agent
import uvicorn
from fastapi import FastAPI
from fastmcp import FastMCP
from starlette.types import ASGIApp
from structlog import get_logger

from app.auth import AccessKeyAuth
from app.config import Config, get_config
from app.data_repository import DataRepository
from app.handlers import register_handlers
from app.handlers.routes import register_routes
from app.providers import Provider, create_provider
from app.util import configure_global_logging_level

Lifespan = Callable[[FastMCP], AsyncIterator[dict]]


def start_new_relic(config: Config) -> newrelic.api.application.Application | None:
    """Initialise and register the New Relic agent, if enabled."""
    if not config.new_relic_enabled:
        return None
    settings = newrelic.agent.global_settings()
    settings.enabled = True
    settings.license_key = config.new_relic_license_key
    settings.app_name = config.new_relic_app_name
    newrelic.agent.initialize()
    application = newrelic.agent.register_application(
        name=config.new_relic_app_name, timeout=10.0
    )
    get_logger().info("Started New Relic agent", app_name=config.new_relic_app_name)
    return application


def create_providers(config: Config, data_repository: DataRepository) -> list[Provider]:
    """One provider per entry in ``provider_types``, with its own settings."""
    return [
        create_provider(
            provider_type,
            data_repository=data_repository,
            **config.settings_for(provider_type),
        )
        for provider_type in config.provider_types
    ]


def worker_lifespan(
    providers: list[Provider], data_repository: DataRepository
) -> Lifespan:
    """Bind the providers' workers to the MCP server's lifespan."""

    @asynccontextmanager
    async def inference_worker_lifespan(server: FastMCP) -> AsyncIterator[dict]:
        # One worker task per provider: each provider's QueueManager already
        # enforces its concurrency limit, so more tasks would only multiply it.
        logger = get_logger().bind(
            provider_types=[provider.provider_type for provider in providers]
        )
        tasks = [asyncio.create_task(provider.run()) for provider in providers]
        logger.info("Started workers", num_tasks=len(tasks))
        try:
            yield {}
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await data_repository.close()
            logger.info("Stopped workers and closed data repository")

    return inference_worker_lifespan


def build_app(config: Config) -> ASGIApp:
    """Run the synchronous start-up and return the app to serve."""
    configure_global_logging_level(
        config.logging_is_debug_mode, config.logging_is_json_format
    )
    logger = get_logger()
    logger.debug("Loaded config", config=config.redacted_dump())
    new_relic_app = start_new_relic(config)

    # Schema first: nothing may accept connections against an old schema.
    logger.info(
        "Running migrations", db_connection_string=config.safe_db_connection_string
    )
    DataRepository.run_migrations(config.db_connection_string)
    data_repository = DataRepository(config.db_connection_string)

    providers = create_providers(config, data_repository)
    logger.info("Created providers", provider_types=config.provider_types)

    mcp = FastMCP(
        config.mcp_server_name,
        auth=AccessKeyAuth(config.mcp_server_access_key),
        lifespan=worker_lifespan(providers, data_repository),
    )
    register_handlers(mcp, providers)
    mcp_app = mcp.http_app(transport="http", path="/mcp")

    # FastAPI hosts the REST routes and OpenAPI docs; it runs the MCP app's
    # lifespan, so the workers start and stop with the server.
    app = FastAPI(title=config.mcp_server_name, lifespan=mcp_app.lifespan)
    register_routes(app, providers, data_repository)
    app.mount("/", mcp_app)

    if new_relic_app is not None:
        return newrelic.agent.ASGIApplicationWrapper(app, application=new_relic_app)
    return app


def main() -> None:
    config = get_config()
    uvicorn.run(
        build_app(config),
        host="0.0.0.0",
        port=config.mcp_server_port,
        lifespan="on",
    )


if __name__ == "__main__":
    main()
