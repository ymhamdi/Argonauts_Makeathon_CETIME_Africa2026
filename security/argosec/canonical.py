"""Canonical JSON: the single byte representation that gets hashed.

Rules: keys sorted, no whitespace, UTF-8, floats rounded to FLOAT_DECIMALS,
-0.0 normalised to 0.0, NaN/Infinity forbidden. Ints stay ints.
"""
from __future__ import annotations

import json
import math
from typing import Any

FLOAT_DECIMALS = 6


def _norm(obj: Any) -> Any:
    if isinstance(obj, bool) or obj is None or isinstance(obj, (int, str)):
        return obj
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError("NaN/Infinity cannot be canonicalised")
        r = round(obj, FLOAT_DECIMALS)
        return 0.0 if r == 0 else r
    if isinstance(obj, dict):
        if not all(isinstance(k, str) for k in obj):
            raise TypeError("canonical JSON keys must be strings")
        return {k: _norm(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_norm(v) for v in obj]
    raise TypeError(f"type {type(obj).__name__} is not canonicalisable")


def canonical_json(obj: Any) -> bytes:
    return json.dumps(
        _norm(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def normalise(obj: Any) -> Any:
    """Return obj as it will look after a canonical round-trip."""
    return json.loads(canonical_json(obj))
