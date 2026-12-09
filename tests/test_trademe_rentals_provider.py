"""Tests for the Trade Me rentals provider and localities pipeline.

The unit tests are hermetic: Trade Me is replaced by an ``httpx.MockTransport``
and the repository by a small fake. The ``system`` tests call the Trade Me
sandbox through a live server and need real credentials in ``.env``.
"""

import json
from types import SimpleNamespace

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.auth import BearerAuth
from pydantic import ValidationError

from app.config import get_config
from app.data_repository import DataRepository, SuburbLookup
from app.enum import ProcessStatus
from app.providers.trademe import trademe_rentals_provider as module
from app.providers.trademe.trademe_rentals_provider import (
    TradeMeRentalsInputModel,
    TradeMeRentalsProvider,
    _authorization_header,
    _website_base_url,
    build_search_params,
    map_listing,
)
from pipeline.trademe.ingest_localities import flatten_localities
from pipeline.trademe.ingest_localities import main as ingest_localities_main

TE_ARO = SimpleNamespace(
    suburb_id=1486, name="Te Aro", district="Wellington", region="Wellington"
)


# ----------------------------------------------------------------------------
# Fixtures and fakes
# ----------------------------------------------------------------------------
class _FakeRepository:
    def __init__(self, matches=None, resumable_id=None, total=None, suggestions=()):
        self.matches = matches if matches is not None else [TE_ARO]
        self.total = total if total is not None else len(self.matches)
        self.suggestions = list(suggestions)
        self.resumable_id = resumable_id
        self.enqueued = []

    async def find_trademe_suburbs(self, name, district=None, region=None):
        return SuburbLookup(matches=self.matches, total=self.total)

    async def suggest_trademe_suburbs(self, name, district=None, region=None):
        return self.suggestions

    async def reset_failed_request(self, provider_type, properties):
        return self.resumable_id

    async def enqueue(self, entrypoint, payload):
        self.enqueued.append((entrypoint, payload))


class _FakeSession:
    async def flush(self):
        return None


@pytest.fixture
def provider(monkeypatch):
    config = get_config()
    monkeypatch.setattr(config, "trademe_consumer_key", "KEY")
    monkeypatch.setattr(config, "trademe_consumer_secret", "SECRET")
    monkeypatch.setattr(
        config, "trademe_api_base_url", "https://api.tmsandbox.co.nz/v1"
    )
    # Entity post-validation needs fully populated rows; not what these tests cover.
    monkeypatch.setattr(module.RequestModel, "model_validate", lambda *_: None)
    monkeypatch.setattr(module.TaskModel, "model_validate", lambda *_: None)
    return TradeMeRentalsProvider(
        data_repository=_FakeRepository(), page_size=2, max_pages_per_run=5
    )


def _listing(listing_id, rent=500):
    return {
        "ListingId": listing_id,
        "Title": f"Listing {listing_id}",
        "Address": "1 Test Street",
        "Suburb": "Te Aro",
        "District": "Wellington",
        "Region": "Wellington",
        "RentPerWeek": rent,
        "PriceDisplay": f"${rent} per week",
        "Bedrooms": 2,
        "Bathrooms": 1,
        "TotalParking": 1,
        "PropertyType": "Apartment",
        "AvailableFrom": "17/12/2026",
        "PetsOkay": 3,
        "PictureHref": "https://example.test/photo.jpg",
    }


def _stored_request(max_results=50, progress=None):
    properties = TradeMeRentalsInputModel(
        suburb="Te Aro", max_results=max_results
    ).model_dump() | {
        "suburb": "Te Aro",
        "suburb_id": 1486,
        "district": "Wellington",
        "region": "Wellington",
    }
    request = SimpleNamespace(
        request_properties=properties,
        response_properties=progress,
        status=ProcessStatus.VALIDATION_COMPLETED,
        start_time=None,
    )
    return request, SimpleNamespace(status=ProcessStatus.NOT_STARTED)


class _Logger:
    def info(self, *_, **__):
        pass

    warning = info


def _transport(pages, fail_on_page=None, seen=None):
    """Serve ``pages`` (a list of listing lists) as Trade Me search pages."""
    total = sum(len(p) for p in pages)

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        page = int(request.url.params["page"])
        if page == fail_on_page:
            return httpx.Response(503, json={"ErrorDescription": "unavailable"})
        items = pages[page - 1] if page <= len(pages) else []
        return httpx.Response(
            200,
            json={
                "TotalCount": total,
                "Page": page,
                "PageSize": len(items),
                "List": items,
            },
        )

    return httpx.MockTransport(handler)


# ----------------------------------------------------------------------------
# Input model
# ----------------------------------------------------------------------------
def test_input_defaults_and_property_type_normalisation():
    model = TradeMeRentalsInputModel(
        suburb=" Te Aro ", property_types=["house", "UNIT", "House"]
    )
    assert model.suburb == "Te Aro"
    assert model.property_types == ["House", "Unit"]
    assert (model.min_bedrooms, model.min_bathrooms, model.max_results) == (1, 1, 50)


@pytest.mark.parametrize(
    "bad",
    [
        {"suburb": "Te Aro", "property_types": ["Castle"]},
        {"suburb": "Te Aro", "unknown_field": 1},
        {"suburb": "T"},
        {"suburb": "Te Aro", "max_results": 501},
        {"suburb": "Te Aro", "min_bedrooms": -1},
        {"suburb": "Te Aro", "max_rent_per_week": 0},
    ],
)
def test_input_rejects_invalid_criteria(bad):
    with pytest.raises(ValidationError):
        TradeMeRentalsInputModel(**bad)


# ----------------------------------------------------------------------------
# Pure helpers
# ----------------------------------------------------------------------------
def test_authorization_header_is_application_only_plaintext():
    header = _authorization_header("KEY", "SECRET")
    assert header == (
        'OAuth oauth_consumer_key="KEY", oauth_signature_method="PLAINTEXT", '
        'oauth_signature="SECRET&"'
    )
    assert "oauth_token" not in header


def test_website_base_url_follows_the_api_host():
    assert (
        _website_base_url("https://api.tmsandbox.co.nz/v1")
        == "https://www.tmsandbox.co.nz"
    )
    assert (
        _website_base_url("https://api.trademe.co.nz/v1") == "https://www.trademe.co.nz"
    )


def test_map_listing():
    mapped = map_listing(_listing(42, 650), "https://www.tmsandbox.co.nz")
    assert mapped["listing_id"] == 42
    assert mapped["rent_per_week"] == 650
    assert mapped["parking"] == 1
    assert mapped["pets_ok"] == "negotiable"
    assert mapped["url"] == "https://www.tmsandbox.co.nz/Browse/Listing.aspx?id=42"


def test_build_search_params():
    properties = {
        "suburb_id": 1486,
        "min_bedrooms": 2,
        "min_bathrooms": 1,
        "property_types": ["Apartment", "Unit"],
        "max_rent_per_week": 700,
        "pets_ok": True,
    }
    params = build_search_params(properties, page=3, rows=100)
    assert params == {
        "suburb": 1486,
        "bedrooms_min": 2,
        "bathrooms_min": 1,
        "page": 3,
        "rows": 100,
        "sort_order": "PriceAsc",
        "property_type": "Apartment,Unit",
        "price_max": 700,
        "pets_ok": "true",
    }
    minimal = build_search_params(
        {"suburb_id": 1, "min_bedrooms": 0, "min_bathrooms": 0}, page=1, rows=10
    )
    assert "property_type" not in minimal and "price_max" not in minimal


def test_flatten_localities_dedupes_and_skips_incomplete():
    catalogue = [
        {
            "LocalityId": 15,
            "Name": "Wellington",
            "Districts": [
                {
                    "DistrictId": 47,
                    "Name": "Wellington",
                    "Suburbs": [
                        {"SuburbId": 1486, "Name": "Te Aro"},
                        {"SuburbId": 1486, "Name": "Te Aro duplicate"},
                        {"SuburbId": None, "Name": "No id"},
                        {"SuburbId": 9, "Name": " "},
                    ],
                },
                {"DistrictId": 48, "Name": "Empty", "Suburbs": None},
            ],
        }
    ]
    assert flatten_localities(catalogue) == [
        {
            "suburb_id": 1486,
            "name": "Te Aro",
            "district_id": 47,
            "district": "Wellington",
            "region_id": 15,
            "region": "Wellington",
        }
    ]


# ----------------------------------------------------------------------------
# Provider: construction and submit
# ----------------------------------------------------------------------------
def test_provider_requires_credentials(monkeypatch):
    config = get_config()
    monkeypatch.setattr(config, "trademe_consumer_key", None)
    with pytest.raises(ValueError, match="trademe_consumer_key"):
        TradeMeRentalsProvider(data_repository=_FakeRepository())


async def test_unknown_suburb_is_a_validation_error(provider):
    provider._data_repository = _FakeRepository(matches=[])
    with pytest.raises(ValueError, match="not found"):
        await provider.request_endpoint({"suburb": "Atlantis"})


async def test_ambiguous_suburb_lists_candidates(provider):
    provider._data_repository = _FakeRepository(
        matches=[
            SimpleNamespace(
                suburb_id=2563,
                name="Richmond",
                district="Tasman",
                region="Nelson / Tasman",
            ),
            SimpleNamespace(
                suburb_id=2213,
                name="Richmond",
                district="Christchurch City",
                region="Canterbury",
            ),
        ]
    )
    with pytest.raises(ValueError, match="ambiguous") as error:
        await provider.request_endpoint({"suburb": "Richmond"})
    assert "Christchurch City, Canterbury" in str(error.value)


async def test_unknown_suburb_suggests_similar_names(provider):
    provider._data_repository = _FakeRepository(matches=[], suggestions=[TE_ARO])
    with pytest.raises(ValueError, match="not found") as error:
        await provider.request_endpoint({"suburb": "Te Arro"})
    assert "Did you mean: Te Aro (Wellington, Wellington)?" in str(error.value)


async def test_single_suggestion_is_never_picked_automatically(provider):
    repository = _FakeRepository(matches=[], suggestions=[TE_ARO])
    provider._data_repository = repository
    with pytest.raises(ValueError):
        await provider.request_endpoint({"suburb": "Te Arro"})
    assert repository.enqueued == []


async def test_ambiguous_suburb_says_how_many_were_not_listed(provider):
    provider._data_repository = _FakeRepository(matches=[TE_ARO, TE_ARO], total=12)
    with pytest.raises(ValueError, match=r"ambiguous \(12 matches\)") as error:
        await provider.request_endpoint({"suburb": "City Centre"})
    assert "and 10 more" in str(error.value)


async def test_failed_identical_search_is_resumed_not_duplicated(provider):
    provider._data_repository = _FakeRepository(
        resumable_id="11111111-1111-1111-1111-111111111111"
    )
    result = await provider.request_endpoint({"suburb": "Te Aro"})
    assert result == {"request_id": "11111111-1111-1111-1111-111111111111"}
    assert provider._data_repository.enqueued == [
        ("trademe_rentals", {"request_id": "11111111-1111-1111-1111-111111111111"})
    ]


# ----------------------------------------------------------------------------
# Provider: worker
# ----------------------------------------------------------------------------
async def test_handle_job_pages_until_exhausted_and_signs_requests(provider):
    seen = []
    provider._transport = _transport(
        [[_listing(1), _listing(2)], [_listing(3)]], seen=seen
    )
    request, task = _stored_request()

    await provider.handle_job(
        _FakeSession(), request, task, module.now_utc(), _Logger()
    )

    assert request.status == ProcessStatus.INFERENCE_COMPLETED
    out = request.response_properties
    assert [item["listing_id"] for item in out["listings"]] == [1, 2, 3]
    assert out["total_available"] == 3 and out["truncated"] is False
    assert out["last_fetched_page"] == 2
    assert len(seen) == 2
    assert all(
        r.headers["Authorization"].startswith("OAuth oauth_consumer_key=") for r in seen
    )
    assert seen[0].url.path == "/v1/Search/Property/Rental.json"


async def test_handle_job_stops_at_max_results(provider):
    provider._transport = _transport(
        [[_listing(1), _listing(2)], [_listing(3), _listing(4)]]
    )
    request, task = _stored_request(max_results=2)

    await provider.handle_job(
        _FakeSession(), request, task, module.now_utc(), _Logger()
    )

    out = request.response_properties
    assert out["listings_count"] == 2 and out["truncated"] is True


async def test_handle_job_checkpoints_failure_and_resumes(provider):
    pages = [[_listing(1), _listing(2)], [_listing(3)]]
    provider._transport = _transport(pages, fail_on_page=2)
    request, task = _stored_request()

    await provider.handle_job(
        _FakeSession(), request, task, module.now_utc(), _Logger()
    )

    assert request.status == ProcessStatus.INFERENCE_FAILED
    failed = request.response_properties
    assert failed["last_fetched_page"] == 1 and failed["last_failed_page"] == 2
    assert "503" in failed["error"]

    # Resume: the repository reset keeps progress and drops the error.
    progress = {k: v for k, v in failed.items() if k != "error"}
    resumed_request, resumed_task = _stored_request(progress=progress)
    seen = []
    provider._transport = _transport(pages, seen=seen)

    await provider.handle_job(
        _FakeSession(), resumed_request, resumed_task, module.now_utc(), _Logger()
    )

    assert resumed_request.status == ProcessStatus.INFERENCE_COMPLETED
    assert [
        i["listing_id"] for i in resumed_request.response_properties["listings"]
    ] == [1, 2, 3]
    assert [r.url.params["page"] for r in seen] == ["2"]


async def test_handle_job_reports_rate_limit(provider):
    provider._transport = httpx.MockTransport(lambda r: httpx.Response(429))
    request, task = _stored_request()

    await provider.handle_job(
        _FakeSession(), request, task, module.now_utc(), _Logger()
    )

    assert request.status == ProcessStatus.INFERENCE_FAILED
    assert "rate limit" in request.response_properties["error"]


# ----------------------------------------------------------------------------
# System tests (live server + Trade Me sandbox)
# ----------------------------------------------------------------------------
@pytest.mark.system
async def test_ingest_localities_against_sandbox():
    assert await ingest_localities_main() > 1000


@pytest.mark.system
async def test_trademe_search_through_live_server():
    auth = BearerAuth(token=get_config().mcp_server_access_key)
    async with Client("http://localhost:8000/mcp", auth=auth) as client:
        result = await client.call_tool(
            "async_trademe_rental_search_tool",
            arguments={
                "input": {"suburb": "Te Aro", "min_bedrooms": 1, "max_results": 5}
            },
        )
    body = json.loads(result.content[0].text)
    assert body["status"] == "completed", body
    output = body["output"]
    assert output["suburb"] == "Te Aro"
    assert 0 < output["listings_count"] <= 5
    first = output["listings"][0]
    assert first["suburb"] == "Te Aro" and first["bedrooms"] >= 1
    assert first["url"].startswith(
        "https://www.tmsandbox.co.nz/Browse/Listing.aspx?id="
    )


# ----------------------------------------------------------------------------
# Suburb lookup against the real table (needs the local database + make ingest)
# ----------------------------------------------------------------------------
@pytest.fixture
async def repository():
    repo = DataRepository(get_config().db_connection_string)
    yield repo
    await repo.close()


@pytest.mark.system
async def test_lookup_treats_like_wildcards_literally(repository):
    assert (await repository.find_trademe_suburbs("%%")).total == 0
    assert (await repository.find_trademe_suburbs("Te_Aro")).total == 0
    assert (await repository.find_trademe_suburbs("Te Aro")).total == 1


@pytest.mark.system
async def test_lookup_reports_total_beyond_the_limit(repository):
    lookup = await repository.find_trademe_suburbs("City Centre", limit=10)
    assert len(lookup.matches) == 10
    assert lookup.total > 10


@pytest.mark.system
async def test_suggestions_find_a_misspelt_suburb(repository):
    assert (await repository.find_trademe_suburbs("Te Arro")).total == 0
    names = [s.name for s in await repository.suggest_trademe_suburbs("Te Arro")]
    assert "Te Aro" in names
