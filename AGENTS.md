# AGENTS.md

Working rules and coding standards for any agent (or person) working on `async-mcp-server`.

## 1. Goal

**An asynchronous MCP server for long-running agent tasks.** An agent makes one MCP tool
call; the server validates the input, queues the work in PostgreSQL (pgqueuer), runs it in
a background worker and polls for the result with exponential backoff. Each provider adds
one tool.

It is showcased on **ankursoni.agency** as an MCP server; the repo name follows the
portal's `<capability>-mcp-server` convention.

**Where things are:**

| Need                                                                                            | Read                             |
| ----------------------------------------------------------------------------------------------- | -------------------------------- |
| What it does, setup, running, the tool contract                                                 | [README.md](README.md)           |
| Architecture, request lifecycle, providers, concurrency, data model, deployment (with diagrams) | [docs/DESIGN.md](docs/DESIGN.md) |
| How to write code here                                                                          | This file                        |

Update DESIGN.md in the same change as any code that alters the design.

## 2. Diagrams and documentation

- **Mermaid**, rendered by GitHub. Use `flowchart`, `sequenceDiagram`, `stateDiagram-v2`,
  `classDiagram` or `erDiagram`, and quote flowchart labels (`A["Label<br/>second line"]`).
- Colours come from this fixed palette (white text on a filled node, readable in light and
  dark mode). Use slots in order; never invent new hexes:

  ```
  classDef root fill:#52525b,stroke:#a1a1aa,color:#ffffff
  classDef s1 fill:#c64601,stroke:#960f00,color:#ffffff
  classDef s2 fill:#02845a,stroke:#005b34,color:#ffffff
  classDef s3 fill:#1f6fcc,stroke:#00449e,color:#ffffff
  classDef s4 fill:#9e6a00,stroke:#734200,color:#ffffff
  classDef s5 fill:#b34c76,stroke:#85204e,color:#ffffff
  classDef s6 fill:#018301,stroke:#005900,color:#ffffff
  classDef s7 fill:#6a60d0,stroke:#4635a1,color:#ffffff
  classDef s8 fill:#cf3437,stroke:#9d0008,color:#ffffff
  ```

- **Honest status.** The README's Status table marks each feature ✅ built or 🚧 in
  progress. Never describe something as working that isn't.

---

## 3. Core Coding Patterns & Style Guidelines

To keep the repository clean, reliable, and uniform, you **MUST** adhere to the following implementation details:

### 3.1. Entity Definition & Validation

- **SQLAlchemy Base Models**: Define tables using standard SQLAlchemy declarative mappings with `Mapped` and `mapped_column` syntax.
- **Pydantic Validation Schemas**: Define matching Pydantic models (e.g., `RequestModel`, `TaskModel`) with `from_attributes=True` enabled.
- **Rigorous Validation**: Use Pydantic's `@model_validator(mode="after")` to enforce data consistency. For example, ensure `end_time` is strictly after `start_time`, and durations match.
- **Dynamic Field Constraints (Single Source of Truth)**: To prevent duplication and schema inconsistencies, Pydantic validation schemas must dynamically extract string validation bounds directly from the mapped SQLAlchemy column type length attributes (e.g., `max_length=Requestor.name.type.length`), ensuring that changes in database schema limits automatically propagate to API/validation boundaries.
- **Example** (SQLAlchemy model + matching Pydantic schema):

  ```python
  class Requestor(Base):
      __tablename__ = "requestor"
      name: Mapped[str] = mapped_column(Unicode(100))

  class RequestorModel(BaseModel):
      name: Annotated[str, StringConstraints(max_length=Requestor.name.type.length)]
      class Config:
          from_attributes = True
  ```

### 3.2. Asynchronous Database Transactions

- **No Synchronous DB Operations**: Always perform database actions asynchronously using `AsyncSession`.
- **Explicit Transactions**: Always scope modifications inside explicit transaction blocks:
  ```python
  async with self._data_repository.async_session() as session:
      async with session.begin():
          # perform reads/updates
          session.add(entity)
          await session.flush()
          # validate models immediately after flushing
          EntityModel.model_validate(entity)
  ```

### 3.3. Observability & Logging Standards

- **Structured Logging**: Use `structlog` for all logs. Always bind key contextual variables early:

  ```python
  logger = get_logger().bind(request_id=str(request_id))
  logger.info("Processing job started", payload=payload)
  ```

- **New Relic APM Integration**: Support New Relic out-of-the-box by wrapping handlers with `BackgroundTask` and key sections with `FunctionTrace`, recording relevant custom parameters (e.g. `mcp.tool`, `request_id`).

### 3.4. The Unified Tool Pattern (Encapsulating Complexity)

When exposing an MCP tool:

- The client **must not** manually implement polling.
- The handler function registered under `@mcp.tool` must run the `post_request()` phase, extract the `request_id`, and then immediately enter a `poll_result()` phase internally.
- Apply `@RetryWithExponentialBackoff()` to the **poll only** (`result_endpoint`), which is idempotent. **Never retry the submit** (`request_endpoint`): it writes rows and enqueues a job, so retrying a partial failure creates duplicate requests.

### 3.5. Input Governance Gate (Pre-Execution Validation)

- **Validate before you enqueue**: Before a provider enqueues an inference job, all input MUST be validated by a Pydantic schema. Malformed or unauthorized requests must be rejected with a clear error — never silently dropped or allowed to reach the queue.
- **Declarative Authority Rules**: If a provider supports access control (e.g. requestor allowlisting, quota limits), express these rules declaratively in a governance config or policy file — never as hardcoded `if/else` blocks scattered throughout provider source code.
- **Conservative Defaults**: Default to maximum restriction. Callers can be granted wider access via config; don't rely on callers to opt out of permissive defaults.
- **Fail Fast**: Governance rejections must happen at `request_endpoint()` before any database write or queue notification is sent. This keeps the queue clean and prevents orphaned tasks.

### 3.6. Application Start-up (`app/main.py`)

`main()` loads `get_config()` and serves `build_app(config)` under uvicorn. Start-up is split into small functions with no module-level state; keep this order when changing it:

1. **Logging:** `configure_global_logging_level()` (JSON for production/Docker, console for development).
2. **APM:** `start_new_relic(config)` initialises and registers the agent only when `new_relic_enabled=True`.
3. **Schema before serving:** `DataRepository.run_migrations(...)` runs synchronously, then the `DataRepository` is built, so no route accepts connections against an old schema.
4. **Providers:** `create_providers(config, data_repository)` builds one provider per `provider_types` entry through the `create_provider()` factory in [`app/providers/__init__.py`](app/providers/__init__.py).
5. **Workers:** `worker_lifespan(providers, data_repository)` returns `inference_worker_lifespan`, which starts one `provider.run()` task per provider and, on shutdown, cancels them, awaits `asyncio.gather(*tasks, return_exceptions=True)` and closes the repository.
6. **Apps:** `FastMCP` (with `AccessKeyAuth` and the lifespan) gets the tools via `register_handlers`; its HTTP app is mounted at `/` under a FastAPI app that owns the REST routes and runs the MCP lifespan. If New Relic is on, the result is wrapped in its ASGI middleware.

### 3.7. Dependency Syncing & Version Pinning Workflow

- **Deterministic Version Locking (Strict `==` Only)**: To maintain operational reliability and prevent dependency drifts across environments, all runtime libraries must be strictly pinned with exact `==` version comparisons inside both `requirements.txt` and `pyproject.toml` (never using `>=` or `^` operators). Reproducibility is still guaranteed regardless, because `uv.lock` always records a concrete resolved version and container builds use `uv sync --frozen`.
  - _Exception_: `newrelic` (the APM agent) is intentionally left **unpinned** so it can track upstream fixes; `uv.lock` still pins the concrete resolved version for reproducible builds. Build images with `make build`, which runs `uv lock --upgrade-package newrelic` first so each rollout ships the latest agent (commit the refreshed `uv.lock` with the release). With pip, a fresh `pip install -r requirements.txt` gets the latest; an existing environment needs `pip install --upgrade newrelic`.
- **Workflow for Adding a New Python Dependency**:
  When introducing any new python dependency to the codebase, follow this strict sequencing:
  1. **Add and Pin in Requirements First**: Add the package name to `requirements.txt`, then run the `pur` command to instantly resolve and pin it to its latest secure version:
     ```bash
     pur -r requirements.txt
     ```
  2. **Synchronize via UV Later**: Afterward, execute the `uv add` command to synchronize and lock it cleanly into `pyproject.toml` and your virtual environment:
     ```bash
     uv add <package-name>
     ```
  - _Strict Principle_: Never install any unpinned packages. Keeping requirements synchronized using this specific sequencing guarantees that our production docker builds and development stacks remain fully aligned.

### 3.8. No Provider Hardcoding & Decoupled Data Access

- **No Provider Hardcoding**: Never hardcode API keys, service base URLs, or specific LLM model IDs in provider source files. All configuration details must be loaded dynamically from `self.settings` at runtime or passed from the system configuration layer (`get_config()`).
- **Strict Separation of Data Access**: Provider implementations must never write raw SQL queries, manage database transaction scopes directly, or spawn custom database connections inside their main execution bodies (with the exception of wrapping a specialized database driver like pgqueuer's `AsyncpgDriver` in background workers). All business model transactions must sit behind the `DataRepository` interface to preserve vendor abstraction and ease unit testing with mock repositories.

### 3.9. Import Ordering & Placement

- **All imports at the top**: Every import statement in every Python file must appear at the top of the file, immediately after the module docstring. No imports inside functions, methods, conditionals, or any other nested scope.
- **Sorted alphabetically within groups**: Imports must follow the standard three-group order, separated by a blank line:
  1. **Standard library** (e.g. `asyncio`, `json`, `uuid`)
  2. **Third-party packages** (e.g. `asyncpg`, `fastmcp`, `pydantic`, `sqlalchemy`, `structlog`)
  3. **Local application modules** (e.g. `from app.config import ...`)
- **Within each group, sort alphabetically** — both `import X` and `from X import Y` lines.
- **Enforcement**: Use `isort` to auto-sort imports before committing. Run it across the entire codebase:
  ```bash
  isort app/ tests/
  ```
- **Example** (correct import order):

  ```python
  import asyncio
  from uuid import UUID

  import asyncpg
  from structlog import get_logger

  from app.config import get_config
  from app.enum import ProcessStatus
  ```

### 3.10. Pydantic Config & Settings Pattern

All application configuration lives in a single `Config` class in [`app/config.py`](app/config.py), backed by `pydantic-settings` `BaseSettings`. Every rule below is non-negotiable.

- **Single source of truth via `BaseSettings`**: The `Config` class subclasses `pydantic_settings.BaseSettings`. All settings are declared as typed class fields. `pydantic-settings` automatically reads values from environment variables (case-insensitive) matching each field name.
- **Singleton via `@lru_cache`**: Access config exclusively through `get_config()`, which is wrapped with `@lru_cache(maxsize=1)`. Never instantiate `Config()` directly in business logic — always call `get_config()`:

  ```python
  from app.config import get_config

  config = get_config()
  ```

- **Group fields with inline comments**: Organise fields into logical sections (logging, APM, retry, database, MCP server, providers) with a comment header per group. This is the canonical field organisation — follow it when adding new settings:

  ```python
  # logging configuration
  logging_is_debug_mode: bool = True
  logging_is_json_format: bool = False

  # database configuration
  db_connection_string: str
  ```

- **Strict typing**: Every field must have an explicit Python type annotation (`str`, `int`, `bool`, `list[str]`, `dict[str, dict]`, etc.). Never use `Any` for config fields.
- **Sensible defaults for optional settings**: Provide a default for settings that are safe to omit in development (e.g. feature flags, retry tuning). Omit the default for fields that are always required (e.g. `db_connection_string`, `mcp_server_access_key`) so that `pydantic-settings` raises a clear `ValidationError` on startup if they are missing.
- **Tolerate unknown env vars**: `model_config` sets `extra="ignore"` so an unexpected environment variable (common when sharing one env across services) never crashes startup. Optional defaults mean a local `.env` is not required — real environment variables always take precedence over the file.
- **Normalize with `@model_validator(mode="after")`**: Apply cross-field normalization or coercion inside a single `@model_validator(mode="after")` method, **not** via `@field_validator` on individual fields. The existing `lowercase_fields` validator enforces that all string/list/dict values are lowercased (excluding secrets like `mcp_server_access_key`) so that comparisons (`provider_type == "local_process"`) are always case-insensitive:
  ```python
  @model_validator(mode="after")
  def lowercase_fields(self) -> "Config":
      for field_name in self.__class__.model_fields:
          val = getattr(self, field_name)
          setattr(self, field_name, _lowercase_recursive(val))
      return self
  ```
  Use the same approach for any future normalization (e.g., stripping whitespace, canonicalizing URLs).
- **No hardcoded secrets**: Fields like `mcp_server_access_key` and `db_connection_string` must **never** have default values — always injected through the environment.
- **Canonical structure** — see [`app/config.py`](app/config.py) as the reference implementation.

### 3.11. Suburb Reference Data & Resolution (Trade Me localities)

Providers never pass free-text places to an external API. They resolve them first against
reference data in PostgreSQL, so unknown or ambiguous input fails fast as a
`validation_error` before anything is queued.

- **Ingestion** (`pipeline/trademe/ingest_localities.py`, `make ingest`): loads Trade Me's
  public localities catalogue (region > district > suburb; no key, not rate limited),
  flattens it to one row per suburb, de-duplicates on Trade Me's `SuburbId`, and replaces
  the `trademe_suburb` table in one transaction.
- **Index:** a pg_trgm GIN index on `trademe_suburb.name`, declared on the model and in the
  migration so `alembic check` stays clean.
- **Resolution** (`DataRepository.find_trademe_suburbs`): exact, then prefix, then contains
  match (case-insensitive; `%` and `_` in the input are literal), optionally narrowed by
  district or region. Exactly one match is required; several matches raise a
  `validation_error` that gives the total and lists up to 10 candidates ("and N more").
- **Suggestions** (`DataRepository.suggest_trademe_suburbs`): when nothing matches, the
  error offers the closest names by pg_trgm similarity ("Did you mean …?"). Suggestions are
  hints only and are never picked automatically, even when there is just one.
- **Data access:** queries live in `DataRepository`, never in provider code.

---

## 4. Operational Non-Negotiables

These rules are absolute and must be implemented without exception:

| Rule                         | Why / Detail                                                                                                                                                                                                                                                                                             |
| :--------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **No Client Polling**        | The client MCP tool must be unified and handle the submit-and-poll cycle internally via exponential backoff; never require the client to manually track request status.                                                                                                                                  |
| **Lifespan Isolation**       | Worker tasks (`provider.run()`) must be bound to the `inference_worker_lifespan` context manager so they start synchronously and shut down cleanly on server exit.                                                                                                                                       |
| **Clean Shutdown**           | Terminate all active pgqueuer workers on SIGTERM/SIGINT by canceling their tasks and awaiting `asyncio.gather(*tasks, return_exceptions=True)`.                                                                                                                                                          |
| **Zero Hardcoding**          | Keep API credentials, database connections, and model settings strictly dynamic (loaded from environment or settings) to prevent secret leakage.                                                                                                                                                         |
| **Deterministic Locking**    | All packages in `pyproject.toml` and `requirements.txt` must be strictly locked (`==`). Resolve via `pur` and install via `uv`. **Exception: `newrelic` stays unpinned** so each rollout picks up the agent's frequent releases; `uv.lock` still records the version a build used.                       |
| **Entity Post-Validation**   | Always call `RequestModel.model_validate(entity)` immediately after SQLAlchemy sessions are flushed to ensure database constraints match memory schemas. Relationships use `lazy="raise_on_sql"`; entity models extend `EntityModel`, which treats unloaded relationships as `None` instead of querying. |
| **Sorted Top-Level Imports** | All imports must be at the top of every `.py` file, grouped stdlib → third-party → local, and sorted alphabetically within each group. Never import inside functions or methods. Enforce with `isort`.                                                                                                   |

---

## 5. Implementation Guide: Adding a New Provider

To introduce a new inference provider (e.g. a new AI service provider named `replicate` or `anthropic`), follow these step-by-step instructions:

### Step 1: Create the Provider Directory & Class

Create a new directory `app/providers/<provider_name>/` and add `<provider_name>_provider.py`. Your provider class **MUST** subclass `Provider`. The base class already supplies the shared scaffolding — the asyncpg pool + pgqueuer `QueueManager` worker loop (`run()`), the submit/persist/enqueue flow (`_register_request()`), terminal-state bookkeeping (`_apply_terminal_state()`), and the MCP tool-description template (`_tool_description()`). A concrete provider only implements three things: `request_endpoint`, the `handle_job` work hook, and `result_endpoint`:

```python
"""<provider_name> provider."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.entities import Request, Task
from app.enum import ProcessStatus
from app.providers.base import Provider
from app.util import RetryWithExponentialBackoff, now_utc


class ProviderInputModel(BaseModel):
    prompt: str


class MyProvider(Provider):

    def __init__(self, data_repository, **settings):
        # The base __init__ wires up the asyncpg DSN, pool sizes, and the
        # concurrency_limit (worker_count * concurrency) from **settings.
        super().__init__(data_repository, **settings)
        self._provider_type = "my_provider"
        self.request_model = ProviderInputModel
        self.mcp_tool_name = "async_my_tool"
        self.mcp_tool_description = self._tool_description(
            source="https://api.example.com/docs",
            usage="""
        Args:
            input (dict): Example: {"prompt": "<string>"}
""",
        )

    async def request_endpoint(self, input: dict) -> dict:     # never retried: not idempotent
        self.request_model(**input)                              # 1. validate
        request_id = await self._register_request(input, now_utc())  # 2. persist + enqueue
        return {"request_id": request_id}

    async def handle_job(
        self,
        session: AsyncSession,
        request: Request,
        task: Task,
        start_time: datetime,
        logger,
    ) -> None:
        # The base worker loop has already claimed the pending INFERENCE task
        # inside a transaction. Do the work, then persist the terminal state.
        output = {"text": "..."}                                 # ... call external API ...
        self._apply_terminal_state(
            request, task, start_time, ProcessStatus.INFERENCE_COMPLETED, output
        )
        await session.flush()

    @RetryWithExponentialBackoff()
    async def result_endpoint(self, request_id: str) -> dict:
        request = await self._data_repository.load_request(UUID(request_id))
        if not request:
            raise ValueError(f"Request {request_id} not found")
        if request.status != ProcessStatus.INFERENCE_COMPLETED:
            raise RuntimeError("Not finished yet")
        return {"status": "completed", "output": request.response_properties or {}}
```

### Step 2: Register the Provider in the Factory

Navigate to `app/providers/__init__.py`. Import your provider and add a new `case` to `create_provider()`:

```python
# app/providers/__init__.py — add import and match case
from app.providers.my_provider.my_provider import MyProvider

def create_provider(provider_type: str, ...) -> Provider:
    match provider_type:
        case "my_provider":
            provider = MyProvider(data_repository=data_repository, **settings)
            return provider
        case _:
            raise ValueError(f"Unsupported provider type: {provider_type}")
```

### Step 3: Write a Contract Test

Add a test under `tests/test_<provider_name>_provider.py` (see [tests/test_tool_contract.py](tests/test_tool_contract.py) for the tool-contract tests). This test must assert that the newly added provider conforms to the base class contracts, without calling production endpoints (use mock connectors or local fixtures):

```python
import pytest
from app.providers.my_provider.my_provider import MyProvider

@pytest.mark.asyncio
async def test_my_provider_conforms_to_contract():
    provider = MyProvider(data_repository=None, connection_string="postgresql+asyncpg://mock", requestor_id="...")
    for attr in ("request_endpoint", "handle_job", "result_endpoint", "run", "mcp_tool_name"):
        assert hasattr(provider, attr)
```

### Step 4: Configure Environments & Launch

1. Open `.env` and add your new provider type to `provider_types`:
   ```json
   provider_types=["local_process", "replicate"]
   ```
2. Configure settings inside `provider_settings` as needed:
   ```json
   provider_settings={"replicate": {"connection_string": "...", "requestor_id": "..."}}
   ```
3. Boot up the server:
   ```bash
   uv run python -m app.main
   ```
4. Verify using pytest or testing with the MCP client.

---

## 6. Implementation Guide: Adding a New Agent Skill

> **Status: planned, not yet present.** There is currently no `.agents/skills/`
> directory in the repo; the convention below describes how skills would be
> added if/when this workflow is adopted.

Reusable agent procedures (skills) would live in `.agents/skills/`. Each skill is documented as a markdown specification:

### Step 1: Create the Skill Markdown File

Create a new file `.agents/skills/<name>.md`. Include the following minimum sections:

```markdown
# Skill Name: [e.g., Sync Agent Guidelines]

## Purpose

A detailed description of what the skill does and what problems it solves.

## When to Invoke

- **Trigger phrases**: "sync agents", "update guidelines"
- **Context conditions**: When guidelines in peer repositories have been updated.

## Implementation Details

1. Step-by-step description of the execution flow.
2. Setup and cleanup commands.
3. Verification checks.
```

---

## 7. Latency Budgets & Key References

### Latency Budgets (p95)

To maintain responsive MCP tool performance (e.g. inside Cursor or Claude Desktop), the server must adhere to strict end-to-end latency budgets:

| Stage                       | Budget        | Notes / Action on Budget Breach                           |
| --------------------------- | ------------- | --------------------------------------------------------- |
| **Input Validation**        | < 50 ms       | Pydantic model validation; fail fast on malformed input   |
| **DB Write & Enqueue**      | < 200 ms      | PostgreSQL insert + pgqueuer NOTIFY                       |
| **Inference / Worker**      | < 3000 ms     | Provider-specific; stream partial results where possible  |
| **DB Poll & Read**          | < 100 ms      | Exponential backoff poll; max 10 retries                  |
| **End-to-end MCP response** | **< 5000 ms** | **Target: Under 4 seconds for full inference round-trip** |

### Key References

| Asset                             | Location                                                                       |
| --------------------------------- | ------------------------------------------------------------------------------ |
| **System architecture overview**  | [docs/DESIGN.md](docs/DESIGN.md)                                               |
| **Entity & schema definitions**   | [app/entities.py](app/entities.py)                                             |
| **Provider base class**           | [app/providers/base.py](app/providers/base.py)                                 |
| **Provider factory**              | [app/providers/**init**.py](app/providers/__init__.py)                         |
| **Database interaction layer**    | [app/data_repository.py](app/data_repository.py)                               |
| **MCP tool handlers**             | [app/handlers/tools.py](app/handlers/tools.py)                                 |
| **Localities Ingestion Pipeline** | [pipeline/trademe/ingest_localities.py](pipeline/trademe/ingest_localities.py) |
| **Error classification**          | [app/errors.py](app/errors.py)                                                 |
| **Container / local stack**       | [Dockerfile](Dockerfile), [docker-compose.yml](docker-compose.yml)             |

---

## 8. Summary of Best Practices for AI Agents

- **Keep transactions short**: Do not block database transactions while waiting on slow external APIs (e.g., OpenAI or Replicate). Perform API calls outside the transaction context, then execute quick database updates.
- **Keep imports clean**: All imports must be declared at the top of each file — never inside functions, methods, or nested scopes. Group them stdlib → third-party → local, sorted alphabetically within each group. Run `isort app/ tests/` to enforce this before committing.
- **Adhere to the schema**: Check `app/entities.py` whenever you add database columns or query parameters. Run `alembic revision --autogenerate` for any schema changes.
- **Anonymize PII**: Ensure no personal candidate or developer data (emails, passwords, private keys) are hardcoded or leaked in workspace files.
- **Validate first**: When integrating with external systems, run diagnostic search queries or validation checks before attempting any write or update operations.
- **Prettify**: Before finishing your work, format your markdown files using prettier or a markdown formatter:
  ```bash
  npx prettier --write **/*.md
  ```

---

## 9. Repository conventions

- **Licence:** MIT, `Copyright (c) 2026 Ankur Soni` (sole author). Keep the copyright line.
- **Secrets:** nothing secret in git. `dotenv` holds placeholders only; `.env`, `*.tfvars`
  and Terraform state are git-ignored. Scan with gitleaks before publishing.
- **History:** normal commits; short-lived branches merged into `main`. Never force-push
  `main` or rewrite published history.
- **GitHub topics:** describe what the code does today. `ankursoni-agency` (the portal
  lists repos by it) must stay. Add a topic only in the change that ships what it names.
