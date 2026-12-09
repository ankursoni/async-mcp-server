"""Trade Me localities ingestion pipeline.

Loads Trade Me's property localities catalogue (region > district > suburb) into
the ``trademe_suburb`` table, which the ``trademe_rentals`` provider uses to turn
a free-text suburb into the Trade Me suburb id its rental search needs.

The catalogue is a public method: no authentication and no rate limit. Run it
once before using the provider, and again whenever Trade Me changes localities:

    python -m dotenv run -- python -m pipeline.trademe.ingest_localities
"""

import asyncio

import httpx
from structlog import get_logger

from app.config import get_config
from app.data_repository import DataRepository
from app.util import configure_global_logging_level

config = get_config()


def flatten_localities(localities: list[dict]) -> list[dict]:
    """Flatten the region > district > suburb tree into one row per suburb.

    Rows are de-duplicated on Trade Me's ``SuburbId`` (first occurrence wins)
    and incomplete entries (no id or name) are skipped.
    """
    rows: dict[int, dict] = {}
    for region in localities or []:
        for district in region.get("Districts") or []:
            for suburb in district.get("Suburbs") or []:
                suburb_id = suburb.get("SuburbId")
                name = (suburb.get("Name") or "").strip()
                if not suburb_id or not name or suburb_id in rows:
                    continue
                rows[suburb_id] = {
                    "suburb_id": suburb_id,
                    "name": name,
                    "district_id": district.get("DistrictId"),
                    "district": (district.get("Name") or "").strip(),
                    "region_id": region.get("LocalityId"),
                    "region": (region.get("Name") or "").strip(),
                }
    return list(rows.values())


async def fetch_localities(base_url: str, timeout_seconds: float = 30) -> list[dict]:
    """Fetch the localities catalogue (public; no OAuth needed)."""
    async with httpx.AsyncClient(timeout=timeout_seconds) as client:
        response = await client.get(f"{base_url.rstrip('/')}/Localities.json")
        response.raise_for_status()
        return response.json()


async def main(base_url: str | None = None) -> int:
    """Fetch, flatten and store all Trade Me suburbs. Returns the row count."""
    logger = get_logger()
    base_url = base_url or config.trademe_api_base_url
    logger.info("Fetching Trade Me localities", base_url=base_url)
    rows = flatten_localities(await fetch_localities(base_url))
    repository = DataRepository(config.db_connection_string)
    try:
        count = await repository.replace_trademe_suburbs(rows)
    finally:
        await repository.close()
    logger.info("Stored Trade Me suburbs", count=count)
    return count


if __name__ == "__main__":
    configure_global_logging_level(
        config.logging_is_debug_mode, config.logging_is_json_format
    )
    asyncio.run(main())
