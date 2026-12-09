from functools import lru_cache
from typing import Any, ClassVar
from urllib.parse import urlsplit, urlunsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict


class ProviderSettings(BaseModel):
    """Queue and pool settings every provider shares.

    Only these fields are validated. Any other key is provider-specific and
    passes through unchecked (``extra="allow"``).
    """

    model_config = ConfigDict(extra="allow")

    worker_count: int = Field(default=1, ge=1)
    concurrency: int = Field(default=1, ge=1)
    pool_min_size: int = Field(default=1, ge=1)
    # pgqueuer's pool driver refuses a pool smaller than 3 connections.
    pool_max_size: int = Field(default=3, ge=3)

    @model_validator(mode="after")
    def pool_min_not_above_max(self) -> "ProviderSettings":
        if self.pool_min_size > self.pool_max_size:
            raise ValueError(
                f"pool_min_size ({self.pool_min_size}) must not exceed "
                f"pool_max_size ({self.pool_max_size})"
            )
        return self


def _lowercase_recursive(val: Any) -> Any:
    if isinstance(val, str):
        return val.lower()
    elif isinstance(val, list):
        return [_lowercase_recursive(item) for item in val]
    elif isinstance(val, dict):
        return {
            _lowercase_recursive(k): _lowercase_recursive(v) for k, v in val.items()
        }
    return val


def _mask_dsn_password(dsn: str) -> str:
    """Return ``dsn`` with any embedded password replaced, safe for logging."""
    try:
        parts = urlsplit(dsn)
    except ValueError:
        return "***redacted***"
    if not parts.password:
        return dsn
    netloc = parts.netloc.replace(f":{parts.password}@", ":***@", 1)
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


class Config(BaseSettings):
    """Configuration for the application."""

    # Fields that hold secrets or credentials. These are (a) never lowercased
    # (case is significant in keys/passwords) and (b) masked before the config
    # is logged. Keep the DB DSN here: lowercasing it would corrupt any
    # uppercase character in the username/password/host and silently break auth.
    SENSITIVE_FIELDS: ClassVar[frozenset[str]] = frozenset(
        {
            "db_connection_string",
            "mcp_server_access_key",
            "new_relic_license_key",
            "trademe_consumer_key",
            "trademe_consumer_secret",
        }
    )

    # Load local development values from a ``.env`` file when present. Real
    # environment variables (e.g. values injected in a container via ``envFrom``)
    # always take precedence over the file, so this is safe in every environment
    # and is simply skipped when ``.env`` is absent. ``extra="ignore"`` keeps an
    # unexpected env var from crashing startup.
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Config holds secrets: keep raw values out of validation errors.
        hide_input_in_errors=True,
    )

    # logging configuration
    logging_is_debug_mode: bool = True
    logging_is_json_format: bool = False

    # new relic configuration
    new_relic_enabled: bool = False
    new_relic_license_key: str = ""
    new_relic_app_name: str = "async-mcp-server"

    # retry configuration
    retry_max_total_duration_seconds: int = 60
    retry_max_attempts: int = 10
    retry_initial_delay_seconds: int = 1
    retry_max_delay_seconds: int = 10
    retry_exponential_base: float = 2.0

    # database configuration
    db_connection_string: str

    # mcp server configuration
    mcp_server_name: str = "async-mcp-server"
    mcp_server_port: int = 8000
    mcp_server_access_key: str

    # provider configuration
    #
    # ``provider_types`` lists the active providers; ``provider_settings`` holds
    # the per-provider settings keyed by provider type. Settings are optional —
    # providers fall back to their own defaults via :meth:`provider_setting`.
    provider_types: list[str]
    provider_settings: dict[str, dict] = {}

    # trade me api configuration (application-only OAuth 1.0a, PLAINTEXT).
    # Defaults to the sandbox; production keys only work against
    # https://api.trademe.co.nz/v1 and need an approved production application.
    trademe_api_base_url: str = "https://api.tmsandbox.co.nz/v1"
    trademe_consumer_key: str | None = None
    trademe_consumer_secret: str | None = None

    @field_validator("provider_settings")
    @classmethod
    def check_common_provider_settings(cls, value: dict[str, dict]) -> dict[str, dict]:
        """Fail at start-up, naming provider and field, on a bad shared setting."""
        problems = []
        for provider_type, settings in value.items():
            try:
                ProviderSettings.model_validate(settings)
            except ValidationError as error:
                for detail in error.errors():
                    field = ".".join(str(part) for part in detail["loc"])
                    where = f"{provider_type}.{field}" if field else provider_type
                    message = detail["msg"].removeprefix("Value error, ")
                    problems.append(f"{where}: {message}")
        if problems:
            raise ValueError("; ".join(problems))
        return value

    def settings_for(self, provider_type: str) -> dict:
        """Return the settings dict for a provider, or an empty dict."""
        return self.provider_settings.get(provider_type, {})

    def provider_setting(self, provider_type: str, key: str, default=None):
        """Return a single per-provider setting with a fallback default."""
        return self.settings_for(provider_type).get(key, default)

    @model_validator(mode="after")
    def lowercase_fields(self) -> "Config":
        for field_name in self.__class__.model_fields:
            if field_name in self.SENSITIVE_FIELDS:
                continue
            val = getattr(self, field_name)
            setattr(self, field_name, _lowercase_recursive(val))
        return self

    @property
    def safe_db_connection_string(self) -> str:
        """DB DSN with the password masked, safe for logging."""
        return _mask_dsn_password(self.db_connection_string)

    def redacted_dump(self) -> dict:
        """``model_dump`` with sensitive values masked, safe for logging."""
        data = self.model_dump()
        for field_name in self.SENSITIVE_FIELDS:
            if field_name == "db_connection_string" and data.get(field_name):
                data[field_name] = self.safe_db_connection_string
            elif data.get(field_name):
                data[field_name] = "***redacted***"
        return data


@lru_cache(maxsize=1)
def get_config() -> Config:
    """Get the application configuration."""

    return Config()
