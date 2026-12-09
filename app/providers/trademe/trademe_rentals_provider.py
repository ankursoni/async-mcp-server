"""Trade Me rentals provider.

Searches Trade Me Property rental listings through the official Trade Me API
(rental search method), never by scraping the website. Calls are signed as the
application only (OAuth 1.0a, PLAINTEXT signature over HTTPS, no member token),
which is all a read-only search needs.

A free-text suburb is resolved to a Trade Me suburb id against the
``trademe_suburb`` table (loaded by ``pipeline/trademe/ingest_localities.py``)
before anything is queued, so ambiguous or unknown suburbs fail fast as
validation errors. The worker pages through results, checkpointing after each
page, so an identical search that failed part-way resumes from the next page.
"""

from datetime import datetime
from typing import Annotated
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

from app.config import get_config
from app.entities import Request, RequestModel, Task, TaskModel
from app.enum import ProcessStatus
from app.errors import RequestNotFoundError
from app.providers.base import Provider
from app.util import RetryWithExponentialBackoff, now_utc

config = get_config()

# Values the rental search accepts for ``property_type`` (case-insensitive).
PROPERTY_TYPES = {
    "apartment": "Apartment",
    "house": "House",
    "townhouse": "Townhouse",
    "unit": "Unit",
}

# Trade Me ``PetsOkay`` enumeration.
PETS_OKAY = {0: "not_specified", 1: "no", 2: "yes", 3: "negotiable"}

RENTAL_SEARCH_PATH = "/Search/Property/Rental.json"
MAX_ROWS_PER_PAGE = 500  # Trade Me's cap for authenticated searches


class TradeMeRentalsInputModel(BaseModel):
    """Search criteria accepted by the Trade Me rental search tool."""

    model_config = ConfigDict(extra="forbid")

    suburb: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=150)
    ]
    district: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=150)] | None
    ) = None
    region: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=150)] | None
    ) = None
    property_types: list[str] = []
    min_bedrooms: int = Field(default=1, ge=0, le=20)
    min_bathrooms: int = Field(default=1, ge=0, le=20)
    max_rent_per_week: int | None = Field(default=None, gt=0)
    pets_ok: bool = False
    max_results: int = Field(default=50, ge=1, le=MAX_ROWS_PER_PAGE)

    @field_validator("property_types")
    @classmethod
    def normalise_property_types(cls, value: list[str]) -> list[str]:
        normalised = []
        for item in value:
            canonical = PROPERTY_TYPES.get(str(item).strip().lower())
            if not canonical:
                raise ValueError(
                    f"Unsupported property type '{item}'. "
                    f"Use any of: {', '.join(PROPERTY_TYPES.values())}"
                )
            if canonical not in normalised:
                normalised.append(canonical)
        return normalised


def _authorization_header(consumer_key: str, consumer_secret: str) -> str:
    """Application-only OAuth 1.0a header with a PLAINTEXT signature."""
    return (
        f'OAuth oauth_consumer_key="{consumer_key}", '
        'oauth_signature_method="PLAINTEXT", '
        f'oauth_signature="{consumer_secret}&"'
    )


def _website_base_url(api_base_url: str) -> str:
    """Map the API host to the website host (api.trademe.co.nz -> www.trademe.co.nz)."""
    parts = urlsplit(api_base_url)
    host = parts.netloc.removeprefix("api.")
    return urlunsplit((parts.scheme or "https", f"www.{host}", "", "", ""))


def map_listing(item: dict, website_base_url: str) -> dict:
    """Reduce a Trade Me rental listing to the fields the tool returns."""
    listing_id = item.get("ListingId")
    return {
        "listing_id": listing_id,
        "title": item.get("Title"),
        "address": item.get("Address"),
        "suburb": item.get("Suburb"),
        "district": item.get("District"),
        "region": item.get("Region"),
        "rent_per_week": item.get("RentPerWeek"),
        "price_display": item.get("PriceDisplay"),
        "bedrooms": item.get("Bedrooms"),
        "bathrooms": item.get("Bathrooms"),
        "parking": item.get("TotalParking"),
        "property_type": item.get("PropertyType"),
        "available_from": item.get("AvailableFrom"),
        "pets_ok": PETS_OKAY.get(item.get("PetsOkay"), "not_specified"),
        "picture_url": item.get("PictureHref"),
        # Redirects to the listing's canonical page.
        "url": f"{website_base_url}/Browse/Listing.aspx?id={listing_id}",
    }


def build_search_params(properties: dict, page: int, rows: int) -> dict:
    """Rental search query parameters for one page of a stored request."""
    params = {
        "suburb": properties["suburb_id"],
        "bedrooms_min": properties["min_bedrooms"],
        "bathrooms_min": properties["min_bathrooms"],
        "page": page,
        "rows": rows,
        "sort_order": "PriceAsc",
    }
    if properties.get("property_types"):
        params["property_type"] = ",".join(properties["property_types"])
    if properties.get("max_rent_per_week"):
        params["price_max"] = properties["max_rent_per_week"]
    if properties.get("pets_ok"):
        params["pets_ok"] = "true"
    return params


class TradeMeRentalsProvider(Provider):
    """Rental search over the official Trade Me API."""

    def __init__(self, data_repository, **settings):
        super().__init__(data_repository, **settings)
        self._provider_type = "trademe_rentals"
        self.request_model = TradeMeRentalsInputModel
        self.mcp_tool_name = "async_trademe_rental_search_tool"

        self.api_base_url = config.trademe_api_base_url.rstrip("/")
        self.website_base_url = _website_base_url(self.api_base_url)
        if not config.trademe_consumer_key or not config.trademe_consumer_secret:
            raise ValueError(
                "trademe_rentals needs trademe_consumer_key and "
                "trademe_consumer_secret in the environment"
            )
        self._authorization = _authorization_header(
            config.trademe_consumer_key, config.trademe_consumer_secret
        )
        self.page_size = min(
            int(self.settings.get("page_size", 100)), MAX_ROWS_PER_PAGE
        )
        self.max_pages_per_run = int(self.settings.get("max_pages_per_run", 5))
        self.request_timeout_seconds = float(
            self.settings.get("request_timeout_seconds", 15)
        )
        # Tests inject an httpx.MockTransport here; None means real network.
        self._transport: httpx.AsyncBaseTransport | None = None

        self.mcp_tool_description = self._tool_description(
            source=f"Trade Me API rental search ({self.api_base_url})",
            usage="""
        Searches Trade Me Property (New Zealand) rental listings through the official
        Trade Me API. Read-only. Results are sorted by rent, lowest first.

        Args:
            input (dict): The search criteria.
                - suburb (str, required): suburb name, e.g. "Te Aro".
                - district (str, optional) / region (str, optional): disambiguate
                  suburbs that share a name, e.g. {"suburb": "Richmond", "region": "Canterbury"}.
                - property_types (list[str], optional): any of Apartment, House, Townhouse, Unit.
                - min_bedrooms (int, default 1; 0 = studio), min_bathrooms (int, default 1).
                - max_rent_per_week (int NZD, optional), pets_ok (bool, default false).
                - max_results (int, 1-500, default 50).
                Example: {"suburb": "Te Aro", "property_types": ["Apartment"], "min_bedrooms": 2, "max_rent_per_week": 700}

        Returns:
            dict: The resolved suburb, total_available, listings_count and listings
            (listing_id, title, address, rent_per_week, bedrooms, bathrooms, parking,
            property_type, available_from, pets_ok, picture_url, url).
            An unknown or ambiguous suburb fails with validation_error and lists candidates.
""",
        )

    # ------------------------------------------------------------------
    # Submit (never retried: it writes rows and enqueues a job)
    # ------------------------------------------------------------------
    async def request_endpoint(self, input: dict) -> dict[str, str]:
        logger = get_logger()
        start_time = now_utc()

        criteria = TradeMeRentalsInputModel(**input)
        properties = criteria.model_dump()
        properties.update(await self._resolve_suburb(criteria))

        request_id = await self._data_repository.reset_failed_request(
            self.provider_type, properties
        )
        if request_id:
            await self._data_repository.enqueue(
                self._provider_type, {"request_id": str(request_id)}
            )
            logger.info("Resuming failed Trade Me search", request_id=str(request_id))
            return {"request_id": str(request_id)}

        request_id = await self._register_request(properties, start_time)
        logger.info("Registered Trade Me search", request_id=request_id)
        return {"request_id": request_id}

    async def _resolve_suburb(self, criteria: TradeMeRentalsInputModel) -> dict:
        """Resolve the free-text suburb to exactly one Trade Me suburb."""

        def describe(suburbs) -> str:
            return "; ".join(f"{s.name} ({s.district}, {s.region})" for s in suburbs)

        lookup = await self._data_repository.find_trademe_suburbs(
            criteria.suburb, criteria.district, criteria.region
        )
        if not lookup.matches:
            # Similar names are offered as hints only, never picked for the user.
            suggestions = await self._data_repository.suggest_trademe_suburbs(
                criteria.suburb, criteria.district, criteria.region
            )
            hint = (
                f"Did you mean: {describe(suggestions)}?"
                if suggestions
                else "Check the spelling, or load localities with "
                "pipeline/trademe/ingest_localities.py."
            )
            raise ValueError(
                f"Suburb '{criteria.suburb}' not found in Trade Me localities. {hint}"
            )
        if lookup.total > 1:
            candidates = describe(lookup.matches)
            hidden = lookup.total - len(lookup.matches)
            if hidden > 0:
                candidates += f"; and {hidden} more"
            raise ValueError(
                f"Suburb '{criteria.suburb}' is ambiguous "
                f"({lookup.total} matches). Add a district or region. "
                f"Candidates: {candidates}"
            )
        matches = lookup.matches
        match = matches[0]
        return {
            "suburb": match.name,
            "suburb_id": match.suburb_id,
            "district": match.district,
            "region": match.region,
        }

    # ------------------------------------------------------------------
    # Worker
    # ------------------------------------------------------------------
    async def handle_job(
        self,
        session: AsyncSession,
        request: Request,
        task: Task,
        start_time: datetime,
        logger,
    ) -> None:
        properties = request.request_properties or {}
        progress = dict(request.response_properties or {})
        listings: list[dict] = list(progress.get("listings", []))
        last_page = int(progress.get("last_fetched_page", 0))
        # Keep the page size of the first run so resumed pages line up.
        page_size = int(
            progress.get("page_size", min(self.page_size, properties["max_results"]))
        )
        max_results = int(properties["max_results"])
        total_available = progress.get("total_available")

        logger.info(
            "Running Trade Me rental search",
            suburb_id=properties.get("suburb_id"),
            resume_from_page=last_page + 1,
            listings_so_far=len(listings),
        )

        def output(**extra) -> dict:
            return {
                "suburb": properties.get("suburb"),
                "district": properties.get("district"),
                "region": properties.get("region"),
                "source": self.api_base_url,
                "as_at": now_utc().isoformat(),
                "total_available": total_available,
                "listings_count": len(listings),
                "listings": listings,
                "page_size": page_size,
                "last_fetched_page": last_page,
                **extra,
            }

        try:
            async with httpx.AsyncClient(
                base_url=self.api_base_url,
                headers={"Authorization": self._authorization},
                timeout=self.request_timeout_seconds,
                transport=self._transport,
            ) as client:
                for _ in range(self.max_pages_per_run):
                    if len(listings) >= max_results:
                        break
                    page = last_page + 1
                    response = await client.get(
                        RENTAL_SEARCH_PATH,
                        params=build_search_params(properties, page, page_size),
                    )
                    if response.status_code == 429:
                        raise RuntimeError("Trade Me API rate limit reached (HTTP 429)")
                    response.raise_for_status()
                    data = response.json()

                    items = data.get("List") or []
                    total_available = data.get("TotalCount", total_available)
                    listings.extend(
                        map_listing(i, self.website_base_url) for i in items
                    )
                    last_page = page
                    logger.info("Fetched page", page=page, found=len(items))

                    if not items or page * page_size >= int(total_available or 0):
                        break
        except Exception as error:  # noqa: BLE001 - checkpoint any failure
            logger.warning(
                "Trade Me search failed", page=last_page + 1, error=str(error)
            )
            self._apply_terminal_state(
                request,
                task,
                start_time,
                ProcessStatus.INFERENCE_FAILED,
                output(error=str(error), last_failed_page=last_page + 1),
            )
            await session.flush()
            RequestModel.model_validate(request)
            TaskModel.model_validate(task)
            return

        listings = listings[:max_results]
        self._apply_terminal_state(
            request,
            task,
            start_time,
            ProcessStatus.INFERENCE_COMPLETED,
            output(truncated=int(total_available or 0) > len(listings)),
        )
        await session.flush()
        RequestModel.model_validate(request)
        TaskModel.model_validate(task)
        logger.info("Completed Trade Me rental search", listings=len(listings))

    # ------------------------------------------------------------------
    # Poll (idempotent, so retried with backoff)
    # ------------------------------------------------------------------
    @RetryWithExponentialBackoff()
    async def result_endpoint(self, request_id: str) -> dict[str, str | dict]:
        request = await self._data_repository.load_request(UUID(request_id))
        if not request or request.provider_type != self.provider_type:
            raise RequestNotFoundError(
                f"Request ID {request_id} not found for provider {self.provider_type}"
            )
        if request.status == ProcessStatus.INFERENCE_COMPLETED:
            return {"status": "completed", "output": request.response_properties or {}}
        if request.status == ProcessStatus.INFERENCE_FAILED:
            return {"status": "failed", "output": request.response_properties or {}}
        raise RuntimeError(f"Processing not completed yet, status: {request.status}")
