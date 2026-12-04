"""Backend dependencies."""

import os
from pathlib import Path
from threading import Lock
from weakref import WeakKeyDictionary

from sqlalchemy.engine import make_url

from flowyml.storage.sql import SQLMetadataStore
from flowyml.utils.config import get_config

_store = None
_default_keys = WeakKeyDictionary()
_store_lock = Lock()


def get_store() -> SQLMetadataStore:
    """Return the default store for the currently configured workspace."""
    global _store
    configured = os.environ.get("FLOWYML_DATABASE_URL")
    url = make_url(configured) if configured else None
    if (
        url
        and url.get_backend_name() == "sqlite"
        and url.database not in (None, ":memory:")
        and not url.query.get("uri")
    ):
        url = url.set(database=str(Path(url.database).resolve()))
    key = (url, None if url else str(get_config().metadata_db.resolve()))
    with _store_lock:
        if _store is None or _default_keys.get(_store, key) != key:
            _store = SQLMetadataStore(db_url=url) if url else SQLMetadataStore(db_path=key[1])
            _default_keys[_store] = key
        return _store


def iter_metadata_stores():
    from flowyml.storage.run_stores import available_run_stores

    return list(available_run_stores(get_store()))


def find_run_across_stores(run_id: str):
    """Locate a run across configured stores, preserving the public lookup API."""
    from flowyml.storage.run_stores import find_stored_run

    return find_stored_run(run_id, stores=list(iter_metadata_stores()))
