"""Unit tests for configuration resolution and secret handling."""

import pytest
from pydantic import ValidationError

from app.config import Config


def _cfg(**overrides) -> Config:
    base = dict(
        db_connection_string="postgresql+asyncpg://MyUser:MyPass@DBHost:5432/MyDB",
        mcp_server_access_key="AbC-123",
        provider_types=["local_process"],
        trademe_consumer_secret="TmSECRET",
    )
    base.update(overrides)
    return Config(**base)


def test_sensitive_fields_are_not_lowercased():
    c = _cfg()
    # Lowercasing the DSN would corrupt uppercase credentials/host.
    assert (
        c.db_connection_string == "postgresql+asyncpg://MyUser:MyPass@DBHost:5432/MyDB"
    )
    assert c.mcp_server_access_key == "AbC-123"
    assert c.trademe_consumer_secret == "TmSECRET"


def test_non_sensitive_fields_are_lowercased():
    c = _cfg(mcp_server_name="MyServer")
    assert c.mcp_server_name == "myserver"


def test_safe_db_connection_string_masks_password():
    safe = _cfg().safe_db_connection_string
    assert "MyPass" not in safe
    assert "MyUser" in safe and "DBHost" in safe and "MyDB" in safe


def test_redacted_dump_masks_all_secrets():
    dump = _cfg().redacted_dump()
    assert "MyPass" not in str(dump)
    assert dump["mcp_server_access_key"] == "***redacted***"
    assert dump["trademe_consumer_secret"] == "***redacted***"


def test_provider_setting_lookup_and_fallback():
    c = _cfg(provider_settings={"local_process": {"sleep": 5}})
    assert c.provider_setting("local_process", "sleep") == 5
    assert c.provider_setting("local_process", "missing", 99) == 99
    assert c.settings_for("unknown_provider") == {}


def test_valid_provider_settings_pass_and_extra_keys_are_kept():
    settings = {
        "trademe_rentals": {
            "worker_count": 2,
            "pool_min_size": 1,
            "pool_max_size": 5,
            "page_size": 100,  # provider-specific: not validated
            "anything_else": "kept as is",
        }
    }
    c = _cfg(provider_settings=settings)
    assert c.provider_setting("trademe_rentals", "page_size") == 100
    assert c.provider_setting("trademe_rentals", "anything_else") == "kept as is"


@pytest.mark.parametrize(
    "bad, expected",
    [
        ({"pool_max_size": 2}, "local_process.pool_max_size"),
        ({"pool_max_size": "abc"}, "local_process.pool_max_size"),
        ({"worker_count": 0}, "local_process.worker_count"),
        ({"concurrency": -1}, "local_process.concurrency"),
        ({"pool_min_size": 5, "pool_max_size": 3}, "must not exceed"),
    ],
)
def test_bad_common_provider_settings_fail_naming_provider_and_field(bad, expected):
    with pytest.raises(ValidationError, match=expected):
        _cfg(provider_settings={"local_process": bad})
