"""JSON for API responses and exports containing numerical measurements."""

import json
from math import isfinite
from typing import Any


def finite_json_values(value: Any) -> Any:
    """Prepare a measurement payload for strict JSON encoders such as HTTP clients."""
    if isinstance(value, float) and not isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: finite_json_values(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [finite_json_values(item) for item in value]
    return value


def dumps_metadata(value: Any, *, indent: int | None = None) -> str:
    """Keep normal writes fast and represent non-finite observations as JSON null."""
    options = {
        "ensure_ascii": False,
        "allow_nan": False,
        "indent": indent,
        "separators": None if indent else (",", ":"),
    }
    try:
        return json.dumps(value, **options)
    except ValueError as exc:
        if not str(exc).startswith("Out of range float values"):
            raise
        return json.dumps(finite_json_values(value), **options)
