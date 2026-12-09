# async-mcp-server

**An asynchronous MCP server for long-running agent tasks.**

AI agents often need work that takes longer than a tool call should block for: model
inference, scraping, batch jobs. `async-mcp-server` lets an agent make **one** MCP tool
call while the server queues the work in PostgreSQL, runs it in a background worker, and
polls for the result with exponential backoff. The agent never implements polling itself.

## How it works

```mermaid
flowchart LR
  subgraph ACTORS["Actors"]
    AG["AI agents<br/>MCP tool call"]:::root
    RC["Services<br/>REST submit + poll"]:::root
  end

  subgraph SRV["async-mcp-server · FastAPI"]
    AUTH["Bearer-token auth"]:::s4
    TOOLS["MCP tools + REST routes<br/>one tool per provider"]:::s1
    POLL["Poll loop<br/>exponential backoff"]:::s1
    WK["Background worker<br/>claims jobs"]:::s3
  end

  subgraph PROV["Providers"]
    LP["local_process<br/>reference"]:::s6
    TM["trademe_rentals<br/>Trade Me API"]:::s6
  end

  PG[("PostgreSQL<br/>requests + pgqueuer queue<br/>pg_trgm suburbs")]:::s2
  TMAPI["Trade Me API<br/>OAuth 1.0a"]:::root
  NR["New Relic APM<br/>+ structlog"]:::s5

  AG --> AUTH
  RC --> AUTH
  AUTH --> TOOLS
  TOOLS -- "store request + enqueue" --> PG
  TOOLS --> POLL
  POLL -- "read status" --> PG
  PG -- "claim job" --> WK
  WK --> LP
  WK --> TM
  TM --> TMAPI
  WK -- "terminal state" --> PG
  TOOLS -. "traces" .-> NR

  classDef root fill:#52525b,stroke:#a1a1aa,color:#ffffff
  classDef s1 fill:#c64601,stroke:#960f00,color:#ffffff
  classDef s2 fill:#02845a,stroke:#005b34,color:#ffffff
  classDef s3 fill:#1f6fcc,stroke:#00449e,color:#ffffff
  classDef s4 fill:#9e6a00,stroke:#734200,color:#ffffff
  classDef s5 fill:#b34c76,stroke:#85204e,color:#ffffff
  classDef s6 fill:#018301,stroke:#005900,color:#ffffff
```

1. The agent calls a tool (one per provider) with its input.
2. The server validates the input, stores a `Request`, enqueues a job on a PostgreSQL
   queue ([pgqueuer](https://github.com/janbjorge/pgqueuer)) and gets a `request_id`.
3. A background worker claims the job and does the work.
4. The tool call polls until the request completes or fails, then returns
   `{ request_id, status, output }`. Failures carry a machine-readable code.

The same submit and poll surface is available over REST. Design, with diagrams:
[docs/DESIGN.md](docs/DESIGN.md).

## Status

| Feature                                                                                                         |                       Status                        |
| --------------------------------------------------------------------------------------------------------------- | :-------------------------------------------------: |
| Submit-then-poll MCP tool over a PostgreSQL job queue                                                           |                         ✅                          |
| Typed tool contract with machine-readable failure codes (MCP and REST)                                          |                         ✅                          |
| Bearer-token auth on MCP and REST data-plane routes                                                             |                         ✅                          |
| Unit tests, contract tests and system tests against a live server                                               |                         ✅                          |
| Structured logging; New Relic APM on tool calls                                                                 |                         ✅                          |
| Docker image and Docker Compose local stack                                                                     |                         ✅                          |
| Terraform for Vultr network and compute                                                                         |                         ✅                          |
| `local_process` reference provider                                                                              |                         ✅                          |
| `trademe_rentals` provider: NZ rental search via the official Trade Me API, suburb resolution, resumable paging | ✅ against the Trade Me **sandbox** (test listings) |

## Project structure

```
app/
├── providers/              # One provider per tool: base class, factory, implementations
│   ├── base.py             # Provider abstract base class
│   ├── __init__.py         # create_provider() factory
│   ├── local/              # LocalProcessProvider (reference)
│   └── trademe/            # TradeMeRentalsProvider (Trade Me API)
├── handlers/               # MCP tool and REST route registration
├── alembic/                # Database migrations
├── auth.py                 # Bearer-token verification
├── config.py               # Settings (pydantic-settings)
├── data_repository.py      # Async SQLAlchemy + pgqueuer layer
├── entities.py             # ORM models + Pydantic schemas
├── enum.py                 # ProcessStatus, TaskType, FailureCode, SourceType
├── errors.py               # Failure classification (codes and HTTP statuses)
├── main.py                 # Entry point (build_app + uvicorn)
└── util.py                 # Logging, retry utilities
pipeline/trademe/           # ETL: load Trade Me localities (trademe_suburb table)
scripts/                    # Local PostgreSQL bootstrap
infra/                      # Terraform (Vultr)
docs/DESIGN.md              # Architecture and diagrams
Dockerfile                  # Container image (non-root, uv)
docker-compose.yml          # Local stack: PostgreSQL + app
```

## Prerequisites

- Python 3.14+
- [uv](https://github.com/astral-sh/uv) (recommended) or pip
- Docker + Docker Compose (for the containerised local stack)

## Quickstart (Docker Compose)

The fastest way to run the full stack (Postgres + the app, migrations run on
startup):

```bash
make build          # refresh newrelic in uv.lock, then docker compose build
docker compose up
```

The MCP endpoint is then at `http://localhost:8000/mcp` and the REST surface at
`http://localhost:8000` (`/health` liveness, `/health/ready` readiness).

## Setup (local, without containers)

> **Quickstart:** `make setup` installs dependencies,
> copies `dotenv` → `.env`, and configures + migrates the database in one step.
> Then `make run` (foreground) or `make start`/`make stop` (background). Run
> `make help` to list all targets. The manual steps below are the equivalent
> long form.

### 1. Database

```bash
bash scripts/configure_postgres_db.sh
```

This bootstraps a local PostgreSQL role/database (`async_mcp_server_db` /
`async_mcp_server_user`) using the `psql` on your PATH — it expects a PostgreSQL
server to already be running locally (it does not start one).

### 2. Environment

```bash
cp dotenv .env
```

Edit `.env` and fill in the redacted values:

| Variable                                          | Description                                                                                                                                                                                                                                                                                                            |
| ------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `mcp_server_access_key`                           | Bearer token clients must send                                                                                                                                                                                                                                                                                         |
| `db_connection_string`                            | PostgreSQL asyncpg DSN                                                                                                                                                                                                                                                                                                 |
| `new_relic_license_key`                           | New Relic APM key (set `new_relic_enabled=False` to skip)                                                                                                                                                                                                                                                              |
| `provider_types`                                  | JSON list of active providers, e.g. `["local_process", "trademe_rentals"]`                                                                                                                                                                                                                                             |
| `provider_settings`                               | Per-provider settings, e.g. `{"local_process": {"worker_count": 1, "concurrency": 1, "sleep": 5}}`. Shared keys are checked at start-up: `worker_count` ≥ 1, `concurrency` ≥ 1, `pool_min_size` ≥ 1, `pool_max_size` ≥ 3 (pgqueuer's minimum) and not below `pool_min_size`. Provider-specific keys are not validated. |
| `trademe_api_base_url`                            | Trade Me API base URL; defaults to the sandbox `https://api.tmsandbox.co.nz/v1`                                                                                                                                                                                                                                        |
| `trademe_consumer_key`, `trademe_consumer_secret` | Trade Me application credentials (sandbox keys work only against the sandbox)                                                                                                                                                                                                                                          |

Retry / polling defaults:

| Variable                           | Default | Description                       |
| ---------------------------------- | ------- | --------------------------------- |
| `retry_max_total_duration_seconds` | `60`    | Max wall-clock time for a request |
| `retry_max_attempts`               | `10`    | Max polling attempts              |
| `retry_initial_delay_seconds`      | `1`     | First retry delay                 |
| `retry_max_delay_seconds`          | `10`    | Cap on exponential backoff        |
| `retry_exponential_base`           | `2.0`   | Backoff multiplier                |

### 3. Install dependencies

```bash
uv sync
```

or

```bash
pip install -r requirements.txt
```

Every dependency is pinned except `newrelic`, which is left unpinned so new
agent releases ship quickly. To pick up the latest one:

- **uv:** `uv lock --upgrade-package newrelic && uv sync` (`make build` does this
  before building the Docker image, which installs from `uv.lock`; without a
  local uv it runs uv from its official Docker image).
- **pip:** a fresh install already gets the latest; in an existing environment
  run `pip install --upgrade newrelic`.

### 4. Run

```bash
uv run python -m app.main
```

The MCP server starts on `http://0.0.0.0:8000/mcp`.

## Adding a Provider

The `Provider` base class supplies the shared scaffolding (the pgqueuer worker
loop `run()`, `_register_request()`, `_apply_terminal_state()`, and the
`_tool_description()` template). A concrete provider implements three hooks:

```python
class Provider(ABC):
    async def request_endpoint(self, input: dict) -> dict: ...  # validate + _register_request
    async def handle_job(self, session, request, task, start_time, logger) -> None: ...  # do the work
    async def result_endpoint(self, request_id: str) -> dict: ...  # read result/status
```

1. Create `app/providers/<name>/<name>_provider.py` with a class extending `Provider`
2. Add a `case "<name>":` branch in `create_provider()` in `app/providers/__init__.py`
3. Add `"<name>"` to `provider_types` (and a `provider_settings` entry) in `.env`

## Trade Me rental search

`trademe_rentals` exposes `async_trademe_rental_search_tool`. It calls the official
[Trade Me API](https://developer.trademe.co.nz/api-reference/search-methods/rental-search),
signed as the application only (OAuth 1.0a, PLAINTEXT), and never scrapes the website.

1. Register an application in the [Trade Me sandbox](https://developer.trademe.co.nz/api-overview/sandbox-environment)
   and put its key and secret in `.env`.
2. Load localities once: `make ingest`
   (public catalogue, no key needed).
3. Add `"trademe_rentals"` to `provider_types` (with a `provider_settings` entry; see `dotenv`).

**Input:**

```json
{
  "suburb": "Te Aro",
  "property_types": ["Apartment"],
  "min_bedrooms": 2,
  "max_rent_per_week": 700,
  "max_results": 20
}
```

`district` / `region` disambiguate suburbs that share a name (there are three Richmonds); an
unknown or ambiguous suburb fails with `validation_error` and lists the candidates. Results
come back cheapest first with rent, bedrooms, bathrooms, parking, property type,
availability, pets and a link to the listing. Sandbox listings are test data.

## MCP Tool

Each provider exposes one MCP tool (e.g. `trademe_rentals` exposes `async_trademe_rental_search_tool`). For the `local_process` provider:

**Tool:** `async_local_process_execution_tool`

**Input:**

```json
{ "text": "<string>" }
```

**Success response:**

```json
{
  "request_id": "<guid>",
  "status": "completed",
  "output": { "text": "<string>" }
}
```

**Error response:**

`output` is always an object; on failure it carries a machine-readable `code`
(see `app/enum.py :: FailureCode`) so callers can distinguish permanent failures
(`validation_error`, `not_found_error`) from transient ones (`timeout_error`).

```json
{
  "request_id": "<guid>",
  "status": "failed",
  "output": { "error": "<message>", "code": "<failure_code>" }
}
```

The tool handles the full submit-and-poll loop internally using exponential backoff.

## Development

```bash
pip install -r requirements-dev.txt

make coverage      # unit tests with coverage (no server needed; excludes system tests)
make test-system   # system integration tests — start the server first (make start)
make test          # all tests (system tests require a running server)
make format        # isort + black + prettier
```

Tests marked `@pytest.mark.system` hit a live server on `:8000`. Use
`make coverage` for the server-free unit suite; `make test` runs everything and
will fail unless the server is running.

## Observability

- Structured logging via [structlog](https://www.structlog.org/) — toggle JSON format with `logging_is_json_format=True`
- New Relic APM via ASGI middleware — disable with `new_relic_enabled=False`

## Infrastructure

Terraform configuration for Vultr cloud is in `infra/`. See `infra/variables.tf` for required inputs.

## Documentation

| Document                         | For                                                                             |
| -------------------------------- | ------------------------------------------------------------------------------- |
| [docs/DESIGN.md](docs/DESIGN.md) | Architecture, request lifecycle, providers, concurrency, data model, deployment |
| [AGENTS.md](AGENTS.md)           | Working rules and coding standards for contributors and coding agents           |

## About

Built by Ankur Soni and showcased at [ankursoni.agency](https://ankursoni.agency).

## License

[MIT](LICENSE). Copyright (c) 2026 Ankur Soni.
