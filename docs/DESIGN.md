# Design

How `async-mcp-server` is structured and how a request flows through it. For setup and
usage see the [README](../README.md); for working rules and coding standards see
[AGENTS.md](../AGENTS.md).

## 1. Overview

`async-mcp-server` is an asynchronous, database-backed batch-processing server built on the
[Model Context Protocol (MCP)](https://modelcontextprotocol.io/) with `FastMCP`. Rather than
running slow work synchronously and holding the client connection open, it uses a
**submit-then-poll** pattern backed by a PostgreSQL job queue
([pgqueuer](https://github.com/janbjorge/pgqueuer)):

1. A client calls **one** MCP tool with an input payload.
2. The server validates the input, persists a `Request`, enqueues a job and gets a
   `request_id`.
3. A background worker claims the job, does the work, and writes the result back to the
   database.
4. The same tool call polls for the result with exponential backoff and returns the final
   output. The client never implements polling itself.

The same submit and poll surface is also exposed over plain HTTP REST routes (§6).

## 2. System context

```mermaid
flowchart LR
  AG["AI agent<br/>MCP client"]:::root
  HC["HTTP client"]:::root
  subgraph APP["async-mcp-server (FastAPI + FastMCP, :8000)"]
    AUTH["Bearer-token auth<br/>AccessKeyAuth"]:::s4
    T["MCP tool handler<br/>submit + poll"]:::s1
    R["REST routes<br/>request, result, health"]:::s1
    P["Providers<br/>local_process, trademe_rentals"]:::s3
    W["Background workers<br/>one per provider"]:::s5
  end
  DB[("PostgreSQL<br/>requests, tasks, job queue")]:::s2
  EXT["External work<br/>LLM, scraper, API"]:::s7
  NR["New Relic APM"]:::s6
  AG -- MCP --> AUTH
  HC -- REST --> AUTH
  AUTH --> T
  AUTH --> R
  T --> P
  R --> P
  P --> DB
  DB -- LISTEN/NOTIFY --> W
  W --> EXT
  W --> DB
  T -. traces .-> NR
  classDef root fill:#52525b,stroke:#a1a1aa,color:#ffffff
  classDef s1 fill:#c64601,stroke:#960f00,color:#ffffff
  classDef s2 fill:#02845a,stroke:#005b34,color:#ffffff
  classDef s3 fill:#1f6fcc,stroke:#00449e,color:#ffffff
  classDef s4 fill:#9e6a00,stroke:#734200,color:#ffffff
  classDef s5 fill:#b34c76,stroke:#85204e,color:#ffffff
  classDef s6 fill:#018301,stroke:#005900,color:#ffffff
  classDef s7 fill:#6a60d0,stroke:#4635a1,color:#ffffff
```

## 3. Request lifecycle

```mermaid
sequenceDiagram
  autonumber
  actor C as AI agent
  participant T as MCP tool handler
  participant P as Provider
  participant DB as PostgreSQL
  participant W as Worker (Provider.run)
  C->>T: one tool call with input
  T->>P: request_endpoint(input)
  P->>P: validate (Pydantic)
  P->>DB: Request NOT_STARTED, VALIDATE task done, INFERENCE task pending
  P->>DB: enqueue job (pgqueuer)
  P-->>T: request_id
  DB-->>W: NOTIFY, job claimed
  W->>W: handle_job: do the work
  loop poll with exponential backoff
    T->>P: result_endpoint(request_id)
    P->>DB: load Request
    alt not finished
      P-->>T: raise RuntimeError, retry
    else completed or failed
      P-->>T: status + output
    end
  end
  W->>DB: output + INFERENCE_COMPLETED or INFERENCE_FAILED
  T-->>C: request_id, status, output
```

Step by step:

1. The client makes **one** MCP tool call with the input payload.
2. `request_endpoint` validates the input against the provider's Pydantic model, persists a
   `Request` plus a completed `VALIDATE` task and a pending `INFERENCE` task, enqueues a
   pgqueuer job, and returns a `request_id`. All validation happens **before** the enqueue,
   so malformed input never reaches the queue. The submit is **not** retried: it writes
   rows and enqueues a job, so retrying a partial failure would create duplicate requests.
   Retry is reserved for the idempotent poll.
3. The tool then polls `result_endpoint`, which is wrapped in
   `@RetryWithExponentialBackoff`. While the request is unfinished it raises a retryable
   `RuntimeError`, so the decorator keeps polling until a terminal state or the retry
   budget runs out.
4. Meanwhile the provider's `run()` task, started by the FastMCP lifespan, has a pgqueuer
   `QueueManager` claim the job, do the work, write `response_properties`, set the status
   and commit.
5. The next poll sees the terminal state and returns `{ request_id, status, output }`.
   `output` is **always an object**; on failure it carries a machine-readable `code` (§7)
   so callers can tell a permanent failure from a transient one.

### Request status

```mermaid
stateDiagram-v2
  [*] --> VALIDATION_COMPLETED: submitted, validated and queued
  VALIDATION_COMPLETED --> INFERENCE_COMPLETED: worker finished the job
  VALIDATION_COMPLETED --> INFERENCE_FAILED: worker failed
  INFERENCE_FAILED --> NOT_STARTED: identical search resubmitted (resume)
  NOT_STARTED --> INFERENCE_COMPLETED: resumed job finished
  NOT_STARTED --> INFERENCE_FAILED: resumed job failed
  INFERENCE_COMPLETED --> [*]
  INFERENCE_FAILED --> [*]
```

The worker claims a job by its pending `INFERENCE` task, not by the request status.
`ProcessStatus` also defines `STARTED` (transient, while the submit records the
`VALIDATE` task), `VALIDATION_FAILED` and `TIMEOUT`. Validation failures are rejected before anything is
persisted, and a poll that exceeds its budget surfaces as `timeout_error` to the caller
rather than as a stored status.

## 4. Providers

A provider encapsulates one unit of work and exposes one MCP tool. The `Provider` base class
([app/providers/base.py](../app/providers/base.py)) supplies the shared scaffolding so
concrete providers stay small.

```mermaid
classDiagram
  class Provider {
    <<abstract>>
    +mcp_tool_name
    +mcp_tool_description
    +request_model
    +run()
    #_register_request()
    #_apply_terminal_state()
    #_tool_description()
    +request_endpoint(input)*
    +handle_job(session, request, task, start_time, logger)*
    +result_endpoint(request_id)*
  }
  class LocalProcessProvider {
    async_local_process_execution_tool
  }
  class TradeMeRentalsProvider {
    async_trademe_rental_search_tool
  }
  Provider <|-- LocalProcessProvider
  Provider <|-- TradeMeRentalsProvider
  Provider --> DataRepository : all writes
```

| Provided by the base      | What it does                                                                                       |
| ------------------------- | -------------------------------------------------------------------------------------------------- |
| `__init__`                | asyncpg DSN, pool sizes, `concurrency_limit` (= `worker_count * concurrency`)                      |
| `run()`                   | The background pgqueuer `QueueManager` loop that claims a pending INFERENCE task and dispatches it |
| `_register_request()`     | Persist the validated request and pending inference task, then enqueue                             |
| `_apply_terminal_state()` | Terminal status, timing, duration and output bookkeeping                                           |
| `_tool_description()`     | The shared MCP tool-description template (resilience and polling)                                  |

| Hook a provider implements | Runs in           | Responsibility                                                                |
| -------------------------- | ----------------- | ----------------------------------------------------------------------------- |
| `request_endpoint`         | request path      | Validate, then `_register_request` (or custom)                                |
| `handle_job`               | background worker | Do the work for a claimed job; persist the result via `_apply_terminal_state` |
| `result_endpoint`          | request path      | Read state; return the result or signal "not yet"                             |

Each provider also declares a `_provider_type` string, used as the pgqueuer entrypoint and
the `request.provider_type` discriminator.

**Shipped providers:**

- **`local_process`** ([LocalProcessProvider](../app/providers/local/local_process_provider.py)):
  the reference provider. The worker sleeps a configurable interval, then returns
  `{"text": "output for <input text>"}`.
- **`trademe_rentals`** ([TradeMeRentalsProvider](../app/providers/trademe/trademe_rentals_provider.py)):
  New Zealand rental search through the official Trade Me API (rental search method),
  never by scraping. Requests are signed as the application only (OAuth 1.0a, PLAINTEXT
  over HTTPS, no member token). The submit resolves the free-text suburb to one Trade Me
  suburb id against `trademe_suburb` (§9); an unknown or ambiguous name is a
  `validation_error` that lists candidates, so nothing bad is queued. The worker pages
  through results (cheapest first), checkpointing after each page; a failure keeps the
  pages fetched so far and an identical resubmission resumes from the next page. HTTP 429
  (Trade Me's rate limit) is reported as a failure. Runs against the Trade Me sandbox by
  default.

## 5. Concurrency model

```mermaid
flowchart LR
  LS["FastMCP lifespan<br/>inference_worker_lifespan"]:::root
  subgraph PA["Provider A"]
    RA["run() task"]:::s1
    QA["QueueManager<br/>concurrency_limit = workers x concurrency"]:::s3
    PLA["asyncpg pool<br/>pool_min..pool_max"]:::s2
  end
  subgraph PB["Provider B"]
    RB["run() task"]:::s1
    QB["QueueManager"]:::s3
    PLB["asyncpg pool"]:::s2
  end
  LS -- start on boot, cancel on shutdown --> RA
  LS --> RB
  RA --> QA --> PLA
  RB --> QB --> PLB
  classDef root fill:#52525b,stroke:#a1a1aa,color:#ffffff
  classDef s1 fill:#c64601,stroke:#960f00,color:#ffffff
  classDef s2 fill:#02845a,stroke:#005b34,color:#ffffff
  classDef s3 fill:#1f6fcc,stroke:#00449e,color:#ffffff
```

- The lifespan spawns exactly **one** `provider.run()` task per provider on startup, and on
  shutdown cancels them and awaits `asyncio.gather(*tasks, return_exceptions=True)`.
- Each `run()` owns a single pgqueuer `QueueManager` bound to the provider's asyncpg pool.
- `concurrency_limit = worker_count * concurrency` is the one authoritative limit on how
  many jobs a provider runs in parallel. There is deliberately one QueueManager per
  provider, so the limit is never silently multiplied.

Relevant `provider_settings` keys: `worker_count`, `concurrency`, `pool_min_size`,
`pool_max_size`, plus provider-specific keys (e.g. `sleep` for `local_process`). The
shared keys are validated at start-up by `ProviderSettings` in
[app/config.py](../app/config.py) (`pool_max_size` ≥ 3, pgqueuer's minimum);
provider-specific keys pass through unchecked.

## 6. Interface surface

A FastAPI application mounts the FastMCP app at `/`.

- **MCP:** one tool per provider at `/mcp`, registered by
  [register_handlers](../app/handlers/__init__.py). The wrapper in
  [tools.py](../app/handlers/tools.py) runs the full submit-and-poll loop and, when enabled,
  records New Relic `BackgroundTask` / `FunctionTrace` spans.
- **REST:** registered by [register_routes](../app/handlers/routes.py):
  - `GET /health`: liveness (cheap, no dependencies).
  - `GET /health/ready`: readiness (checks the database; 503 when down).
  - Per-provider request and result routes mirroring the MCP submit and poll.
  - `GET /openapi/{provider}.json`: per-provider OpenAPI schema.
- **Auth:** the MCP surface is protected by `AccessKeyAuth`. The REST data-plane routes
  enforce the same bearer token (`mcp_server_access_key`) through a FastAPI dependency.
  Health probes and the OpenAPI docs are intentionally unauthenticated.

## 7. Errors

Failures are classified once ([app/errors.py](../app/errors.py)) and returned the same way
on both surfaces:

| `FailureCode`              | Meaning                           | HTTP         |
| -------------------------- | --------------------------------- | ------------ |
| `validation_error`         | Bad input; permanent, don't retry | 422 (or 400) |
| `not_found_error`          | Unknown `request_id`; permanent   | 404          |
| `timeout_error`            | Poll budget exhausted; transient  | 504          |
| `inference_provider_error` | The work itself failed            | 500          |
| `unknown_error`            | Anything unclassified             | 500          |

## 8. Data model

ORM models and their matching Pydantic schemas live in [app/entities.py](../app/entities.py).

```mermaid
erDiagram
  REQUESTOR ||--o{ REQUEST : submits
  REQUEST ||--|{ TASK : contains
  REQUESTOR {
    uuid requestor_id PK
    string name
    string access_key
    bool is_enabled
  }
  REQUEST {
    uuid request_id PK
    uuid requestor_id FK
    string provider_type
    jsonb request_properties
    jsonb response_properties
    string status
    string failure_code
    timestamp start_time
    timestamp end_time
    decimal total_duration_seconds
  }
  TASK {
    uuid task_id PK
    uuid request_id FK
    string task_type
    string status
    string failure_code
    decimal task_process_duration_seconds
  }
  TRADEME_SUBURB {
    int suburb_id PK
    string name
    int district_id
    string district
    int region_id
    string region
  }
```

- `task_type` is `VALIDATE`, `INFERENCE` or `POST_PROCESS`, each with its own status and
  timing.
- `trademe_suburb` is reference data (§9), not linked to requests.
- All writes go through [DataRepository](../app/data_repository.py) (async SQLAlchemy
  sessions scoped with `session.begin()`). Providers never open raw connections in the
  request path; background workers are the documented exception, wrapping pgqueuer's
  asyncpg driver.

## 9. Suburb reference data

[pipeline/trademe/ingest_localities.py](../pipeline/trademe/ingest_localities.py) loads
Trade Me's public localities catalogue (region > district > suburb; no key, not rate
limited) into `trademe_suburb`, keyed by Trade Me's own `SuburbId` (about 2,000 suburbs).
The provider resolves input with exact, prefix, then contains tiers on a pg_trgm index
(LIKE wildcards in the input are escaped), optionally narrowed by district or region. One
match is required: several give a `validation_error` with the total and up to 10
candidates; none gives a `validation_error` with "did you mean" suggestions ranked by
trigram similarity, which are never picked automatically.

```mermaid
flowchart LR
  CAT["Trade Me localities<br/>catalogue"]:::root
  FL["Flatten to one row<br/>per suburb"]:::s3
  TS["trademe_suburb<br/>keyed by SuburbId"]:::s2
  RS["Resolve: exact, prefix,<br/>contains + district/region"]:::s5
  ONE["One match<br/>suburb id to search"]:::s6
  MANY["None or several<br/>validation_error"]:::s8
  CAT --> FL --> TS --> RS
  RS --> ONE
  RS --> MANY
  classDef root fill:#52525b,stroke:#a1a1aa,color:#ffffff
  classDef s2 fill:#02845a,stroke:#005b34,color:#ffffff
  classDef s3 fill:#1f6fcc,stroke:#00449e,color:#ffffff
  classDef s5 fill:#b34c76,stroke:#85204e,color:#ffffff
  classDef s6 fill:#018301,stroke:#005900,color:#ffffff
  classDef s8 fill:#cf3437,stroke:#9d0008,color:#ffffff
```

## 10. Bootstrap sequence

[app/main.py](../app/main.py) builds the foundations synchronously, then hands the
background lifecycle to an async context manager:

`main()` loads `Config` via `get_config()` and serves `build_app(config)` under uvicorn.
`build_app` runs, in order:

1. Configure structlog.
2. `start_new_relic()`: initialise and register the agent if `new_relic_enabled`.
3. Run Alembic migrations, then construct the `DataRepository`. Schema drift is resolved
   before any route accepts connections.
4. `create_providers()`: one provider per `provider_types` entry via `create_provider()`.
5. Build the `FastMCP` instance with `AccessKeyAuth` and the `inference_worker_lifespan`
   from `worker_lifespan()`, and register the tools.
6. Mount the MCP app under a FastAPI app that adds the REST routes and runs the MCP
   lifespan; wrap it in the New Relic ASGI middleware when enabled.

## 11. Reliability and observability

- **Retry and polling:** `RetryWithExponentialBackoff` ([app/util.py](../app/util.py)),
  built on [tenacity](https://tenacity.readthedocs.io/),
  makes up to `retry_max_attempts` attempts within `retry_max_total_duration_seconds`, with
  delays growing by `retry_exponential_base` from `retry_initial_delay_seconds` up to
  `retry_max_delay_seconds`. `ValueError` (including pydantic validation errors) and
  `TimeoutError` are fatal (no retry); the last attempt re-raises; cancellation is never
  retried.
- **Structured logging:** structlog everywhere; JSON output with `logging_is_json_format`.
- **APM:** New Relic through ASGI middleware plus spans in the tool handler; fully off when
  `new_relic_enabled=False`.

## 12. Deployment

```mermaid
flowchart LR
  TF["Terraform<br/>infra/"]:::root
  subgraph V["Vultr"]
    subgraph NETM["vultr_network module"]
      VPC["VPC per region"]:::s3
      FW["Firewall group + rules"]:::s4
    end
    subgraph CMP["vultr_compute module"]
      VM["Instances per tier<br/>with SSH key"]:::s1
    end
  end
  IMG["Container image<br/>Dockerfile: non-root, uv"]:::s5
  TF --> VPC
  TF --> FW
  TF --> VM
  VM --> VPC
  FW --> VM
  IMG -. deployed onto, outside Terraform .-> VM
  classDef root fill:#52525b,stroke:#a1a1aa,color:#ffffff
  classDef s1 fill:#c64601,stroke:#960f00,color:#ffffff
  classDef s3 fill:#1f6fcc,stroke:#00449e,color:#ffffff
  classDef s4 fill:#9e6a00,stroke:#734200,color:#ffffff
  classDef s5 fill:#b34c76,stroke:#85204e,color:#ffffff
```

Terraform provisions the network (a VPC per region, a firewall group and rules) and the
compute instances. Deploying the container and PostgreSQL onto them is not part of the
Terraform. Locally, `docker-compose.yml` runs PostgreSQL and the app together, with
migrations run on startup. Terraform variable files and state are git-ignored.
