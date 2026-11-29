"""Where the data is kept. The rest of the backend only knows the Storage interface (base.py)."""
from __future__ import annotations

from ..config import Config
from .base import Storage
from .json_file import JsonFileStorage

__all__ = ["Storage", "JsonFileStorage", "create_storage"]


def create_storage(config: Config) -> Storage:
    """The storage chosen by the STORAGE setting. To add PostgreSQL later, implement Storage in a new
    module (for example storage/postgres.py), import it here and return it for STORAGE=postgres,
    using config.database_url."""
    if config.storage == "json":
        return JsonFileStorage(config.data_file)
    if config.storage in ("postgres", "postgresql"):
        raise RuntimeError(
            "STORAGE=postgres is not implemented yet. Implement booking.storage.base.Storage for PostgreSQL "
            "(a draft of the tables is in booking/storage/postgres_schema.sql) and register it in "
            "booking/storage/__init__.py. Until then use STORAGE=json."
        )
    raise RuntimeError(f"Unknown STORAGE '{config.storage}'. Use json.")
