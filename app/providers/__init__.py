"""Providers module — factory and public re-export."""

from app.data_repository import DataRepository
from app.providers.base import Provider
from app.providers.local.local_process_provider import LocalProcessProvider
from app.providers.trademe.trademe_rentals_provider import TradeMeRentalsProvider

__all__ = ["Provider"]


def create_provider(
    provider_type: str, data_repository: DataRepository, **settings
) -> Provider:
    """Instantiate and return a provider by type."""
    match provider_type:
        case "local_process":
            provider = LocalProcessProvider(data_repository=data_repository, **settings)
            return provider
        case "trademe_rentals":
            provider = TradeMeRentalsProvider(
                data_repository=data_repository, **settings
            )
            return provider
        case _:
            raise ValueError(f"Unsupported provider type: {provider_type}")
