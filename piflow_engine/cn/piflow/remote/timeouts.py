"""Finite timeout defaults shared by remote clients and sub-DAG execution."""

from __future__ import annotations

import math
from typing import Any


DEFAULT_RPC_TIMEOUT_SECONDS = 30.0
DEFAULT_DOWNLOAD_TIMEOUT_SECONDS = 300.0
DEFAULT_SUBDAG_WAIT_TIMEOUT_SECONDS = 3600.0
DEFAULT_POLL_INTERVAL_SECONDS = 1.0


def positive_timeout_seconds(value: Any, *, name: str) -> float:
    try:
        seconds = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be a finite positive number") from exc
    if isinstance(value, bool) or not math.isfinite(seconds) or seconds <= 0:
        raise ValueError(f"{name} must be a finite positive number")
    return seconds
