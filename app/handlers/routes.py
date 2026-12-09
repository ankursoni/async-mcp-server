"""Custom FastAPI REST routes."""

import inspect
import secrets

from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse

from app.config import get_config
from app.data_repository import DataRepository
from app.errors import failure_output, failure_status
from app.providers import Provider

config = get_config()


def _require_access_key(authorization: str | None = Header(default=None)) -> None:
    """Enforce the same static bearer key that guards the MCP surface.

    The MCP endpoint is protected by ``AccessKeyAuth`` on the FastMCP app, but
    the REST routes live on the outer FastAPI app and would otherwise be
    unauthenticated. This dependency closes that gap for the data-plane routes.
    """
    expected = config.mcp_server_access_key
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Server access key is not configured",
        )
    scheme, _, token = (authorization or "").partition(" ")
    if (
        scheme.lower() != "bearer"
        or not token
        or not secrets.compare_digest(token, expected)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing access key",
            headers={"WWW-Authenticate": "Bearer"},
        )


def register_routes(
    app: FastAPI, providers: list[Provider], data_repository: DataRepository
) -> None:
    """Register custom HTTP routes to the parent FastAPI app."""

    # 1a. Liveness: cheap, dependency-free — is the process up and serving?
    #     Suitable for the load-balancer / liveness probe.
    @app.get("/health", response_class=JSONResponse)
    async def health_check() -> JSONResponse:
        """Liveness check endpoint."""
        return JSONResponse({"status": "healthy", "service": config.mcp_server_name})

    # 1b. Readiness: verifies the database is reachable — is this instance able
    #     to actually serve requests? Suitable for a readiness/orchestration
    #     probe. Returns 503 when a dependency is down.
    @app.get("/health/ready", response_class=JSONResponse)
    async def readiness_check() -> JSONResponse:
        """Readiness check endpoint (checks DB connectivity)."""
        try:
            await data_repository.ping()
        except Exception as e:  # noqa: BLE001 - report any dependency failure
            return JSONResponse(
                {
                    "status": "not_ready",
                    "service": config.mcp_server_name,
                    "error": str(e),
                },
                status_code=503,
            )
        return JSONResponse({"status": "ready", "service": config.mcp_server_name})

    # 2. Dynamic Provider endpoints
    provider_types = [p.provider_type for p in providers if p.provider_type]

    for provider in providers:
        provider_type = provider.provider_type
        if not provider_type:
            continue

        def make_request_route(p: Provider):
            async def request_endpoint(body) -> JSONResponse:
                try:
                    # body is already parsed and validated by FastAPI using the dynamic annotation!
                    body_dict = (
                        body.model_dump() if hasattr(body, "model_dump") else body
                    )
                    res = await p.request_endpoint(body_dict)
                    return JSONResponse(res)
                except Exception as e:
                    return JSONResponse(
                        failure_output(e), status_code=failure_status(e)
                    )

            # Rewrite signature to use provider's request_model for validation and OpenAPI generation
            sig = inspect.signature(request_endpoint)
            params = list(sig.parameters.values())
            params[0] = params[0].replace(annotation=p.request_model)
            request_endpoint.__signature__ = sig.replace(parameters=params)
            return request_endpoint

        def make_result_route(p: Provider):
            async def result_endpoint(request_id: str) -> JSONResponse:
                try:
                    res = await p.result_endpoint(request_id)
                    return JSONResponse(res)
                except Exception as e:
                    return JSONResponse(
                        failure_output(e), status_code=failure_status(e)
                    )

            return result_endpoint

        app.post(
            f"/{provider_type}/request",
            summary=f"Request endpoint for {provider_type} provider",
            response_class=JSONResponse,
            dependencies=[Depends(_require_access_key)],
        )(make_request_route(provider))

        app.get(
            f"/{provider_type}/result/{{request_id}}",
            summary=f"Result endpoint for {provider_type} provider",
            response_class=JSONResponse,
            dependencies=[Depends(_require_access_key)],
        )(make_result_route(provider))

    # 3. Scoped OpenAPI & Swagger UI docs
    def get_provider_openapi(provider_type: str) -> dict:
        full_schema = app.openapi()
        provider_paths = {}
        for path, path_item in full_schema.get("paths", {}).items():
            if path.startswith(f"/{provider_type}/"):
                provider_paths[path] = path_item
        return {
            "openapi": full_schema.get("openapi", "3.1.0"),
            "info": {
                "title": f"{app.title} - {provider_type.title()} Provider",
                "version": full_schema.get("info", {}).get("version", "0.1.0"),
                "description": f"OpenAPI documentation for the {provider_type} provider.",
            },
            "paths": provider_paths,
            "components": full_schema.get("components", {}),
        }

    @app.get("/openapi/{provider}.json", include_in_schema=False)
    async def provider_openapi_schema(provider: str):
        if provider not in provider_types:
            return JSONResponse(
                {"error": f"Provider {provider} not found"}, status_code=404
            )
        return JSONResponse(get_provider_openapi(provider))

    @app.get("/docs/{provider}", include_in_schema=False)
    @app.get("/docs/{provider}/", include_in_schema=False)
    async def provider_swagger_ui(provider: str):
        if provider not in provider_types:
            return HTMLResponse("Provider not found", status_code=404)
        return get_swagger_ui_html(
            openapi_url=f"/openapi/{provider}.json",
            title=f"{app.title} - {provider.title()} Docs",
            swagger_js_url="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js",
            swagger_css_url="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css",
        )
